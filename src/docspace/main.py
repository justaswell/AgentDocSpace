import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, Response

from docspace.admin import router as admin_router
from docspace.audit import AuditMiddleware
from docspace.auth import AuthMiddleware
from docspace.db import session_scope
from docspace.mcp_server import mcp


def create_app() -> FastAPI:
    """构建应用实例（工厂）。

    mcp 1.29 的 StreamableHTTPSessionManager 每实例只能 run() 一次
    （streamable_http_app() 每次调用新建 manager）——工厂形态让测试可创建
    独立实例（多个测试模块各自进 lifespan 不冲突）；生产 uvicorn 只用模块级
    单例 app，lifespan 仅执行一次，行为不变。
    """
    from docspace.config import settings

    # VW-01: 生产环境强制校验 admin_secret，禁止使用默认密钥
    if settings.env == "production" and settings.admin_secret == "docspace-dev-secret-change-me":
        raise RuntimeError("生产环境必须设置 DOCSPACE_ADMIN_SECRET 环境变量（禁止使用默认密钥）")

    _is_prod = settings.env == "production"

    # 配置资质归集日志输出级别（uvicorn 默认 INFO，此处确保 DEBUG 也能输出）
    logging.getLogger("docspace.qualification").setLevel(logging.DEBUG)
    # MCP streamable-HTTP 子应用（API key 认证外层 + 审计/用量内层：
    # Audit 需在 current_user 未 reset 时读取，故 Auth 包在 Audit 外）
    raw_mcp_app = mcp.streamable_http_app()
    mcp_app = AuthMiddleware(AuditMiddleware(raw_mcp_app))

    @asynccontextmanager
    async def _lifespan(app: FastAPI):
        from docspace.db import get_engine
        from docspace.id_migration import migrate_local_account_setting

        migrate_local_account_setting(get_engine())
        from docspace.credentials import validate_credential_store

        validate_credential_store()
        from docspace.audit import start_usage_flusher

        # M11：启动时从 DB 加载后台保存的配置（DB 优先于环境变量），
        # 使后台保存的 VLM/LLM 配置在重启后仍然生效
        from docspace.settings_store import load_settings_from_db, start_settings_reloader

        load_settings_from_db()
        # 云端修复（2026-09）：归集任务是进程内线程，容器重启/重部署/OOM 后线程消失，
        # 但任务行仍是 running —— 而归集互斥只看该状态，会永久堵死该租户后续归集。
        # 仅回收超过租约时间无心跳的任务，不能误伤其他副本的活跃线程。
        from docspace.qualifications import recover_stale_tasks

        recover_stale_tasks()
        # 两者维护本进程的内存，所有副本都必须运行。
        start_usage_flusher()
        start_settings_reloader()
        if settings.background_jobs:
            # M18: QA 问答对定时清理（每小时 LLM 合并去重，APScheduler daemon）
            from docspace.qa_cleanup import start_qa_cleanup_scheduler

            start_qa_cleanup_scheduler()
        else:
            # 多副本部署时只在其中一个副本开启（见 config.background_jobs 说明）
            logging.getLogger("docspace.qualification").warning(
                "[启动] DOCSPACE_BACKGROUND_JOBS=false：跳过 QA 定时清理"
            )
        # MCP 子应用的 lifespan 需手动合并：其 session manager 依赖 run() 初始化
        async with raw_mcp_app.router.lifespan_context(raw_mcp_app):
            yield

    app = FastAPI(
        lifespan=_lifespan,
        docs_url=None if _is_prod else "/docs",
        redoc_url=None if _is_prod else "/redoc",
        openapi_url=None if _is_prod else "/openapi.json",
    )
    from docspace.registration_admin import router as registration_router

    app.include_router(registration_router)
    app.include_router(admin_router)  # /api/admin/*（注册在前，优先于 mount）
    from docspace.knowledge_base_sync_api import SyncBoundary
    from docspace.knowledge_base_sync_api import router as sync_router

    app.include_router(sync_router)
    app.add_middleware(SyncBoundary)

    # 同步接口的校验失败不回显原始输入中的文档内容或密钥。
    from fastapi.exception_handlers import request_validation_exception_handler
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request, error):
        if (
            request.url.path.startswith("/api/sync/")
            or request.url.path.startswith("/api/admin/users")
            or request.url.path == "/api/admin/password"
        ):
            return JSONResponse(
                status_code=422,
                content={
                    "detail": {
                        "code": "invalid_request",
                        "message": "请求格式不正确，请检查必填字段、类型和长度",
                    }
                },
            )
        return await request_validation_exception_handler(request, error)

    # VW-06: 覆盖 Server 响应头，隐藏 uvicorn 指纹
    @app.middleware("http")
    async def _hide_server_header(request, call_next):
        response = await call_next(request)
        response.headers["Server"] = "docspace"
        return response

    @app.get("/assets/{tenant_id}/{doc_id}/{index}.{ext}")
    def get_asset(
        tenant_id: int,
        doc_id: int,
        index: str,
        ext: str,
        token: str = Query(...),
        expires: str = Query(...),
    ):
        """资源访问通道（M10 D1）：HMAC 签名 URL → 校验 → 对象存储读字节返回。

        token 自带鉴权（时效 + 路径绑定），不走 MCP Bearer 也不走后台 JWT；
        AuthMiddleware 对 /assets/ 前缀显式放行（见 auth.py）。
        """
        from docspace.formats import SERVABLE
        from docspace.models import DocumentAsset
        from docspace.services import verify_asset_token
        from docspace.storage import get_storage

        # index 段可能带前导零（0001），与存储文件名一致
        if not index.isdigit() or "." in ext or "/" in ext or ".." in ext:
            raise HTTPException(status_code=400, detail="资源路径无效")
        # 只直出位图：矢量图（svg 等）可能携带脚本，一旦被直接在浏览器打开
        # 就是同源执行（可读走 localStorage 里的后台 JWT）。资产入库时已统一
        # 转成 PNG，这里再兜一层，挡历史遗留数据与将来误加格式。
        if ext.lower() not in SERVABLE:
            raise HTTPException(status_code=404, detail="该资源格式不支持直接访问")
        path = f"{tenant_id}/{doc_id}/{index}.{ext}"
        if not verify_asset_token(token, path, expires):
            raise HTTPException(status_code=403, detail="链接无效或已过期")
        with session_scope() as session:
            asset = (
                session.query(DocumentAsset)
                .filter(
                    DocumentAsset.tenant_id == tenant_id,
                    DocumentAsset.document_id == doc_id,
                    DocumentAsset.index == int(index),
                    DocumentAsset.format == ext,
                )
                .first()
            )
            if asset is None:
                raise HTTPException(status_code=404, detail="图片资源不存在")
            try:
                data = get_storage().get(tenant_id, f"assets/{doc_id}/{index}.{ext}")
            except Exception:
                raise HTTPException(status_code=404, detail="图片文件缺失")
        return Response(
            content=data, media_type=asset.mime, headers={"X-Content-Type-Options": "nosniff"}
        )

    app.mount("/", mcp_app)  # MCP 子应用收到完整路径 /mcp
    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
