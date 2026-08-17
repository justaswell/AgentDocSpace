from contextlib import asynccontextmanager

from fastapi import FastAPI

from docspace.admin import router as admin_router
from docspace.audit import AuditMiddleware
from docspace.auth import AuthMiddleware
from docspace.mcp_server import mcp

# MCP streamable-HTTP 子应用（API key 认证外层 + 审计/用量内层：
# Audit 需在 current_user 未 reset 时读取，故 Auth 包在 Audit 外）
_raw_mcp_app = mcp.streamable_http_app()
mcp_app = AuthMiddleware(AuditMiddleware(_raw_mcp_app))


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # MCP 子应用的 lifespan 需手动合并：其 session manager 依赖 run() 初始化
    async with _raw_mcp_app.router.lifespan_context(_raw_mcp_app):
        yield


app = FastAPI(lifespan=_lifespan)
app.include_router(admin_router)   # /api/admin/*（注册在前，优先于 mount）
app.mount("/", mcp_app)            # MCP 子应用收到完整路径 /mcp


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
