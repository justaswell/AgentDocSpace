"""独立端口的普通用户应用；不启动管理/MCP/归集等后台任务。"""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from docspace.account_api import router
from docspace.account_limits import AccountBodyLimit
from docspace.account_service import AccountError, validate_configuration
from docspace.config import settings


@asynccontextmanager
async def lifespan(app):
    validate_configuration()
    yield


def create_app():
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(AccountBodyLimit)
    app.include_router(router)

    @app.exception_handler(AccountError)
    async def account_error(request, exc):
        return JSONResponse(status_code=exc.status, content={'detail': jsonable_encoder(exc.detail)})

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Pydantic 默认错误包含原始输入，禁止把密码回显到响应。
        return JSONResponse(status_code=422, content={'detail': {'message': '输入格式不正确，请检查必填字段及长度'}})

    @app.exception_handler(RuntimeError)
    async def configuration_error(request, exc):
        return JSONResponse(status_code=503, content={'detail': {'message': '服务配置异常，请联系管理员'}})

    @app.middleware('http')
    async def account_boundary(request: Request, call_next):
        if request.url.path.startswith('/api/account'):
            origin = request.headers.get('origin')
            allowed = settings.account_public_url.rstrip('/')
            unsafe = request.method not in ('GET', 'HEAD', 'OPTIONS')
            if (origin and origin != allowed) or (unsafe and not origin) or request.headers.get('sec-fetch-site') == 'cross-site':
                result = JSONResponse(status_code=403, content={'detail': {'message': '请求来源不允许'}})
            else:
                result = await call_next(request)
            result.headers['Cache-Control'] = 'no-store'
            result.headers['X-Content-Type-Options'] = 'nosniff'
            result.headers['X-Frame-Options'] = 'DENY'
            return result
        return await call_next(request)

    dist = Path(__file__).resolve().parents[2] / 'web' / 'dist-account'
    if (dist / 'assets').is_dir():
        app.mount('/assets', StaticFiles(directory=dist / 'assets'), name='account-assets')

    @app.get('/')
    @app.get('/login')
    @app.get('/register')
    @app.get('/pending')
    @app.get('/mcp-config')
    def page():
        index = dist / 'index.html'
        if not index.is_file():
            raise HTTPException(503, '请先执行 cd web && npm run build:account')
        return FileResponse(index, headers={'Cache-Control': 'no-store', 'X-Frame-Options': 'DENY'})

    return app


app = create_app()
