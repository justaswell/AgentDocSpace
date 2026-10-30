"""管理员个人同步密钥认证；不接受登录 JWT 或 MCP Key。"""

import logging

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi import Path as PathParameter
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from docspace import knowledge_base_sync as service
from docspace.config import settings
from docspace.request_limits import RequestBodyLimit
from docspace.sync_credentials import resolve_sync_key
from docspace.sync_schemas import (
    ClearResult,
    KnowledgeBasesResult,
    UploadDocuments,
    UploadResult,
    ValidationResult,
)

_logger = logging.getLogger("docspace.qualification")
PREFIX = "/api/sync/knowledge-bases"
router = APIRouter(prefix=PREFIX, tags=["知识库同步"])


def require_sync_key(authorization: str | None = Header(default=None)) -> service.SyncScope:
    parts = authorization.split() if authorization else []
    caller = (
        resolve_sync_key(parts[1]) if len(parts) == 2 and parts[0].lower() == "bearer" else None
    )
    if caller is None:
        raise HTTPException(
            401,
            detail={"code": "invalid_sync_key", "message": "同步密钥无效或未提供"},
            headers={"WWW-Authenticate": "Bearer"},
        )
    return caller


class SyncBoundary:
    """解析 JSON 之前验证密钥和限制请求体，避免未认证请求先加载文档内容。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope.get("path", "").startswith("/api/sync/"):
            return await self.app(scope, receive, send)
        authorization = dict(scope.get("headers", [])).get(b"authorization", b"").decode("latin-1")
        try:
            # MySQL 查询在线程池执行，不阻塞 ASGI 事件循环。
            await run_in_threadpool(require_sync_key, authorization)
        except HTTPException as error:
            response = JSONResponse(
                {"detail": error.detail}, status_code=error.status_code, headers=error.headers
            )
            response.headers["Cache-Control"] = "no-store"
            return await response(scope, receive, send)
        except Exception:
            response = JSONResponse(
                {"detail": {"code": "sync_unavailable", "message": "同步鉴权服务暂不可用"}},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )
            return await response(scope, receive, send)
        maximum = (
            4 * ((settings.knowledge_base_sync_max_batch_mb * 1024 * 1024 + 2) // 3)
            + 2 * 1024 * 1024
        )

        async def send_private(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).append((b"cache-control", b"no-store"))
            await send(message)

        await RequestBodyLimit(self.app, maximum=maximum, prefix="/api/sync/")(
            scope, receive, send_private
        )


def execute(
    operation, scope, knowledge_base_id=None, response_type: type[BaseModel] = ClearResult, **kwargs
):
    try:
        result = (
            operation(scope, **kwargs)
            if knowledge_base_id is None
            else operation(scope, knowledge_base_id, **kwargs)
        )
    except PermissionError:
        raise HTTPException(
            404, detail={"code": "knowledge_base_not_found", "message": "知识库不存在或无权访问"}
        ) from None
    except service.SyncConflict as error:
        raise HTTPException(409, detail={"code": "sync_conflict", "message": str(error)}) from None
    except ValueError as error:
        raise HTTPException(
            400, detail={"code": "invalid_documents", "message": str(error)}
        ) from None
    except Exception as error:
        _logger.error(
            "[知识库同步] 请求失败 knowledge_base=%s error_type=%s",
            knowledge_base_id,
            type(error).__name__,
        )
        raise HTTPException(
            503,
            detail={
                "code": "sync_unavailable",
                "message": "同步服务暂不可用，请检查数据库和对象存储后重试",
            },
        ) from None

    # 部分成功也校验响应契约，避免 JSONResponse 绕过 FastAPI response_model。
    try:
        validated = response_type.model_validate(result)
    except Exception:
        _logger.error("[知识库同步] 响应不符合契约 knowledge_base=%s", knowledge_base_id)
        raise HTTPException(503, "同步服务响应异常") from None
    if not validated.ok:
        return JSONResponse(validated.model_dump(mode="json"), status_code=207)
    return validated


@router.get("", response_model=KnowledgeBasesResult, summary="列出有权访问的知识库及目录结构")
def listing(
    scope: service.SyncScope = Depends(require_sync_key),
    operations: service.KnowledgeBaseSyncService = Depends(service.get_knowledge_base_sync_service),
):
    return execute(operations.list_knowledge_bases, scope, response_type=KnowledgeBasesResult)


@router.post(
    "/{knowledge_base_id}/clear", response_model=ClearResult, summary="清空指定知识库的全部文档"
)
def clear(
    knowledge_base_id: int = PathParameter(gt=0),
    scope: service.SyncScope = Depends(require_sync_key),
    operations: service.KnowledgeBaseSyncService = Depends(service.get_knowledge_base_sync_service),
):
    return execute(
        operations.clear_knowledge_base, scope, knowledge_base_id, response_type=ClearResult
    )


@router.post(
    "/{knowledge_base_id}/documents",
    response_model=UploadResult | ValidationResult,
    summary="批量上传指定知识库的原始文档",
)
def upload(
    body: UploadDocuments,
    knowledge_base_id: int = PathParameter(gt=0),
    scope: service.SyncScope = Depends(require_sync_key),
    operations: service.KnowledgeBaseSyncService = Depends(service.get_knowledge_base_sync_service),
):
    return execute(
        operations.upload_knowledge_base_documents,
        scope,
        knowledge_base_id,
        response_type=ValidationResult if body.validate_only else UploadResult,
        documents=body.documents,
        validate_only=body.validate_only,
    )
