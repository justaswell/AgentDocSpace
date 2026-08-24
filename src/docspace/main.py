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
        raise RuntimeError(
            "生产环境必须设置 DOCSPACE_ADMIN_SECRET 环境变量（禁止使用默认密钥）"
        )

    _is_prod = settings.env == "production"

    # 配置资质归集日志输出级别（uvicorn 默认 INFO，此处确保 DEBUG 也能输出）
    logging.getLogger("docspace.qualification").setLevel(logging.DEBUG)
    # MCP streamable-HTTP 子应用（API key 认证外层 + 审计/用量内层：
    # Audit 需在 current_user 未 reset 时读取，故 Auth 包在 Audit 外）
    raw_mcp_app = mcp.streamable_http_app()
    mcp_app = AuthMiddleware(AuditMiddleware(raw_mcp_app))

    @asynccontextmanager
    async def _lifespan(app: FastAPI):
        from docspace.audit import start_usage_flusher
        # M11：启动时从 DB 加载后台保存的配置（DB 优先于环境变量），
        # 使后台保存的 VLM/LLM 配置在重启后仍然生效
        from docspace.settings_store import load_settings_from_db, start_settings_reloader
        load_settings_from_db()
        # M17: 移除自动归集后台线程——资质归集改为纯手动触发
        start_usage_flusher()  # 用量定时落库后台线程（daemon，30s 粒度）
        start_settings_reloader()  # M15: 配置周期重载（30s，多 worker 同步）
        # M18: QA 问答对定时清理（每小时 LLM 合并去重，APScheduler daemon）
        from docspace.qa_cleanup import start_qa_cleanup_scheduler
        start_qa_cleanup_scheduler()
        # MCP 子应用的 lifespan 需手动合并：其 session manager 依赖 run() 初始化
        async with raw_mcp_app.router.lifespan_context(raw_mcp_app):
            yield

    app = FastAPI(
        lifespan=_lifespan,
        docs_url=None if _is_prod else "/docs",
        redoc_url=None if _is_prod else "/redoc",
        openapi_url=None if _is_prod else "/openapi.json",
    )
    app.include_router(admin_router)   # /api/admin/*（注册在前，优先于 mount）

    # VW-06: 覆盖 Server 响应头，隐藏 uvicorn 指纹
    @app.middleware("http")
    async def _hide_server_header(request, call_next):
        response = await call_next(request)
        response.headers["Server"] = "docspace"
        return response


    @app.get("/assets/{tenant_id}/{doc_id}/{index}.{ext}")
    def get_asset(tenant_id: int, doc_id: int, index: str, ext: str,
                  token: str = Query(...), expires: str = Query(...)):
        """资源访问通道（M10 D1）：HMAC 签名 URL → 校验 → 对象存储读字节返回。

        token 自带鉴权（时效 + 路径绑定），不走 MCP Bearer 也不走后台 JWT；
        AuthMiddleware 对 /assets/ 前缀显式放行（见 auth.py）。
        """
        from docspace.models import Document, DocumentAsset
        from docspace.services import verify_asset_token
        from docspace.storage import get_storage

        # index 段可能带前导零（0001），与存储文件名一致
        if not index.isdigit() or "." in ext or "/" in ext or ".." in ext:
            raise HTTPException(status_code=400, detail="资源路径无效")
        path = f"{tenant_id}/{doc_id}/{index}.{ext}"
        if not verify_asset_token(token, path, expires):
            raise HTTPException(status_code=403, detail="链接无效或已过期")
        with session_scope() as session:
            asset = (session.query(DocumentAsset)
                     .filter(DocumentAsset.tenant_id == tenant_id,
                             DocumentAsset.document_id == doc_id,
                             DocumentAsset.index == int(index),
                             DocumentAsset.format == ext).first())
            if asset is None:
                raise HTTPException(status_code=404, detail="图片资源不存在")
            try:
                data = get_storage().get(tenant_id, f"assets/{doc_id}/{index}.{ext}")
            except Exception:
                raise HTTPException(status_code=404, detail="图片文件缺失")
        return Response(content=data, media_type=asset.mime)

    app.mount("/", mcp_app)            # MCP 子应用收到完整路径 /mcp
    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
