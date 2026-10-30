from contextvars import ContextVar
from dataclasses import dataclass

from docspace.config import settings
from docspace.db import session_scope
from docspace.models import Department, User, UserDepartment
from docspace.security import hash_api_key


@dataclass
class UserContext:
    user_id: int
    tenant_id: int | None
    username: str
    role: str  # vendor | admin | dept_admin | user
    # None 表示不限部门（vendor）；admin 为租户全部部门；
    # dept_admin/user 为所属部门 + 共享区
    allowed_department_ids: list[int] | None


current_user: ContextVar[UserContext | None] = ContextVar("current_user", default=None)


def resolve_api_key(api_key: str) -> UserContext | None:
    key_hash = hash_api_key(api_key)
    with session_scope() as session:
        user = session.query(User).filter(User.api_key_hash == key_hash).first()
        if user is None:
            return None
        # D7（M9）：停用或逻辑删除统一断 MCP 通道（修复停用不断 key 漏洞）
        if user.status != "active" or user.is_deleted:
            return None
        # 厂商不提供 MCP：受限代管模式（vendor_full_access=false，默认）下，
        # 厂商 key 一律失效——避免厂商 key 绕过「只能看目录、不能看内容」的限制。
        # 全权模式（vendor_full_access=true）下保留厂商跨租户 MCP（现状兼容）。
        if user.role == "vendor" and not settings.vendor_full_access:
            return None
        if user.role == "vendor":
            dept_ids: list[int] | None = None
        elif user.role == "admin":
            dept_ids = [
                d.id
                for d in session.query(Department).filter(Department.tenant_id == user.tenant_id)
            ]
        else:  # dept_admin / user：UserDepartment 指定部门 + 共享区（D4 同规则）
            dept_ids = [
                ud.department_id
                for ud in session.query(UserDepartment).filter(UserDepartment.user_id == user.id)
            ]
            shared = [
                d.id
                for d in session.query(Department).filter(
                    Department.tenant_id == user.tenant_id, Department.is_shared.is_(True)
                )
            ]
            dept_ids = sorted(set(dept_ids) | set(shared))
            if user.role == "dept_admin":
                qd = (
                    session.query(Department)
                    .filter(
                        Department.tenant_id == user.tenant_id,
                        Department.is_qualification.is_(True),
                    )
                    .first()
                )
                if qd is not None:
                    dept_ids.append(qd.id)
        return UserContext(
            user_id=user.id,
            tenant_id=user.tenant_id,
            username=user.username,
            role=user.role,
            allowed_department_ids=dept_ids,
        )


def can_access(user: UserContext, tenant_id: int, department_id: int) -> bool:
    if user.role == "vendor":
        return True
    if user.tenant_id != tenant_id:
        return False
    return user.allowed_department_ids is None or department_id in user.allowed_department_ids


class AuthMiddleware:
    """ASGI 中间件：校验 Authorization: Bearer <key>，失败返回 401，
    成功把 UserContext 写入 current_user ContextVar。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # 管理后台 API（/api/admin/*）走独立 JWT 认证，不校验 MCP API key
        if scope.get("path", "").startswith("/api/"):
            await self.app(scope, receive, send)
            return
        # 资源访问通道（M10 D1）：/assets/ 前缀显式放行——token 自带鉴权
        # （HMAC 时效 + 路径绑定，见 services.verify_asset_token），不走 Bearer/JWT。
        # 放行面只限 /assets/ 前缀，防止中间件绕过面扩大。
        if scope.get("path", "").startswith("/assets/"):
            await self.app(scope, receive, send)
            return
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])
        }
        auth = headers.get("authorization", "")
        token = auth[7:] if auth.lower().startswith("bearer ") else None
        user = resolve_api_key(token) if token else None
        if user is None:
            body = b"unauthorized"
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"text/plain"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        reset = current_user.set(user)
        try:
            await self.app(scope, receive, send)
        finally:
            current_user.reset(reset)
