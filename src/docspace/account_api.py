"""用户端 HTTP 适配层；不挂载任何管理或 MCP 路由。"""
from urllib.parse import urlsplit

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from docspace import account_service as service
from docspace.config import settings

router = APIRouter(prefix='/api/account')
COOKIE = 'docspace_account_session'
COOKIE_PATH = '/api/account'


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Credentials(Input):
    identifier: str = Field(min_length=1, max_length=254)
    password: SecretStr = Field(min_length=1, max_length=256)


class Registration(Input):
    email: str = Field(min_length=1, max_length=254)
    phone: str = Field(min_length=1, max_length=32)
    password: SecretStr = Field(min_length=10, max_length=256)
    confirm_password: SecretStr = Field(min_length=10, max_length=256)
    department_id: int = Field(gt=0)


def throttle(request, action, identifier=''):
    address = request.client.host if request.client else 'unknown'
    service.limit(f'{action}:ip:{address}', 60 if action != 'register' else 20, 300 if action != 'register' else 3600)
    if identifier:
        try:
            account = service.identity(identifier)
        except service.AccountError:
            account = identifier.strip().lower()
        service.limit(f'{action}:account:{account}', 10, 300)


@router.get('/registration-context')
def context():
    return service.registration_context()


@router.post('/registrations', status_code=201)
def register(body: Registration, request: Request):
    throttle(request, 'register')
    password = body.password.get_secret_value()
    if password != body.confirm_password.get_secret_value():
        raise service.AccountError(400, '两次输入的密码不一致')
    return service.register(body.email, body.phone, password, body.department_id)


@router.post('/registration-status')
def registration_status(body: Credentials, request: Request):
    throttle(request, 'auth', body.identifier)
    return service.authenticate_application(body.identifier, body.password.get_secret_value())


@router.post('/login')
def login(body: Credentials, request: Request, response: Response):
    throttle(request, 'auth', body.identifier)
    token = service.login(body.identifier, body.password.get_secret_value())
    service.logout(request.cookies.get(COOKIE))
    response.set_cookie(COOKIE, token, httponly=True, secure=urlsplit(settings.account_public_url).scheme == 'https',
                        samesite='strict', path=COOKIE_PATH, max_age=12 * 3600)
    return {'ok': True}


@router.get('/mcp-config')
def config(request: Request):
    return service.mcp_config(request.cookies.get(COOKIE))


@router.post('/logout')
def logout(request: Request, response: Response):
    service.logout(request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path=COOKIE_PATH, httponly=True, samesite='strict',
                           secure=urlsplit(settings.account_public_url).scheme == 'https')
    return {'ok': True}
