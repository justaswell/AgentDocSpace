"""普通用户注册、审核、会话业务；HTTP 和前端不参与权限决策。"""

import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from sqlalchemy import case, or_, select
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.exc import IntegrityError

from docspace import audit
from docspace.admin_auth import hash_password, password_strength_error, verify_password
from docspace.config import settings
from docspace.credentials import issue_user_key, read_user_key
from docspace.db import session_scope
from docspace.models import (
    AccountRateLimit,
    AccountSession,
    Department,
    RegistrationRequest,
    SelfServiceAccount,
    Tenant,
    User,
    UserDepartment,
)
from docspace.security import hash_api_key


class AccountError(Exception):
    def __init__(self, status: int, message: str, **data):
        self.status = status
        self.detail = {"message": message, **data}


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def validate_configuration():
    from docspace.credentials import validate_credential_store

    validate_credential_store()
    if not settings.account_tenant_id:
        raise RuntimeError("必须配置 DOCSPACE_ACCOUNT_TENANT_ID")
    for name, value in [
        ("ACCOUNT_PUBLIC_URL", settings.account_public_url),
        ("MCP_PUBLIC_URL", settings.mcp_public_url),
    ]:
        url = urlsplit(value)
        if (
            url.scheme not in ("http", "https")
            or not url.netloc
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise RuntimeError(f"DOCSPACE_{name} 必须是完整 HTTP(S) 地址")
        if name == "ACCOUNT_PUBLIC_URL" and url.path not in ("", "/"):
            raise RuntimeError("DOCSPACE_ACCOUNT_PUBLIC_URL 必须是站点根地址")
        if name == "MCP_PUBLIC_URL" and url.path.rstrip("/") != "/mcp":
            raise RuntimeError("DOCSPACE_MCP_PUBLIC_URL 必须以 /mcp 结尾")
    with session_scope() as session:
        if session.get(Tenant, settings.account_tenant_id) is None:
            raise RuntimeError("配置的注册实例不存在")


def normalize_email(value):
    value = value.strip().lower()
    if len(value) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
        raise AccountError(400, "请输入有效邮箱")
    return value


def normalize_phone(value):
    value = re.sub(r"[\s()\-]", "", value.strip())
    # 中国大陆可使用 11 位手机号或 +86；其他国家使用 E.164。
    if value.startswith("+86") and re.fullmatch(r"1[3-9]\d{9}", value[3:]):
        value = value[3:]
    if not re.fullmatch(r"(?:1[3-9]\d{9}|\+[1-9]\d{7,14})", value):
        raise AccountError(400, "请输入有效手机号，国际号码请包含国家区号")
    return value


def identity(value):
    return normalize_email(value) if "@" in value else normalize_phone(value)


def limit(bucket: str, maximum: int, seconds: int):
    """MySQL 原子计数，多个用户进程共享；不依赖内存计数。"""
    stamp = int(time.time()) // seconds * seconds
    key = hash_api_key(bucket)
    with session_scope() as session:
        statement = insert(AccountRateLimit).values(key_hash=key, window_start=stamp, attempts=1)
        statement = statement.on_duplicate_key_update(
            attempts=case(
                (AccountRateLimit.window_start == stamp, AccountRateLimit.attempts + 1), else_=1
            ),
            window_start=stamp,
        )
        session.execute(statement)
        row = session.get(AccountRateLimit, key)
        exceeded = row.attempts > maximum
        session.query(AccountRateLimit).filter(
            AccountRateLimit.window_start < stamp - 86400
        ).delete(synchronize_session=False)
        session.commit()
    if exceeded:
        raise AccountError(429, "操作过于频繁，请稍后重试")


def eligible_department(session, department_id):
    dept = session.scalar(
        select(Department)
        .where(
            Department.id == department_id,
            Department.tenant_id == settings.account_tenant_id,
            Department.is_shared.is_(False),
            Department.is_qualification.is_(False),
        )
        .with_for_update()
    )
    if dept is None:
        raise AccountError(400, "所属部门不可用，请重新选择")
    return dept


def registration_context():
    with session_scope() as session:
        departments = session.scalars(
            select(Department)
            .where(
                Department.tenant_id == settings.account_tenant_id,
                Department.is_shared.is_(False),
                Department.is_qualification.is_(False),
            )
            .order_by(Department.id)
        ).all()
        return {
            "registration_enabled": settings.account_registration_enabled,
            "departments": [{"id": d.id, "name": d.name} for d in departments],
        }


def request_view(session, row):
    dept = session.get(Department, row.department_id)
    return {
        "id": row.id,
        "email": row.email,
        "phone": row.phone,
        "department_id": row.department_id,
        "department_name": dept.name if dept and dept.tenant_id == row.tenant_id else "部门已删除",
        "status": row.status,
        "reason": row.review_reason,
        "created_at": row.created_at.replace(tzinfo=timezone.utc),
        "reviewed_at": row.reviewed_at.replace(tzinfo=timezone.utc) if row.reviewed_at else None,
        "user_id": row.user_id,
    }


def register(email, phone, password, department_id):
    if not settings.account_registration_enabled:
        raise AccountError(403, "暂未开放注册，请联系管理员")
    email, phone = normalize_email(email), normalize_phone(phone)
    error = password_strength_error(password)
    if error:
        raise AccountError(400, "密码" + error)
    password_hash = hash_password(password)
    with session_scope() as session:
        eligible_department(session, department_id)
        row = RegistrationRequest(
            tenant_id=settings.account_tenant_id,
            email=email,
            phone=phone,
            password_hash=password_hash,
            department_id=department_id,
            created_at=now(),
        )
        session.add(row)
        try:
            session.flush()
            result = request_view(session, row)
            session.commit()
            return result
        except IntegrityError:
            session.rollback()
            raise AccountError(
                409, "邮箱或手机号已提交申请，请登录查看状态；如已被拒绝，请联系管理员"
            ) from None


# 不存在账号也做一次相同参数的 Argon2，减少凭据存在性时序差异。
_dummy_hash = hash_password(secrets.token_urlsafe(32))


def authenticate_application(identifier, password):
    try:
        normalized = identity(identifier)
    except AccountError:
        normalized = ""
    with session_scope() as session:
        row = session.scalar(
            select(RegistrationRequest).where(
                RegistrationRequest.tenant_id == settings.account_tenant_id,
                or_(
                    RegistrationRequest.email == normalized, RegistrationRequest.phone == normalized
                ),
            )
        )
        if not verify_password(password, row.password_hash if row else _dummy_hash) or row is None:
            raise AccountError(401, "账号或密码错误")
        return request_view(session, row)


def login(identifier, password):
    application = authenticate_application(identifier, password)
    if application["status"] != "approved":
        raise AccountError(
            403,
            "等待管理员审核" if application["status"] == "pending" else "申请未通过，请联系管理员",
            application=application,
        )
    with session_scope() as session:
        user = session.get(User, application["user_id"])
        account = session.get(SelfServiceAccount, application["user_id"])
        if (
            not user
            or not account
            or user.is_deleted
            or user.status != "active"
            or user.role != "user"
            or user.tenant_id != settings.account_tenant_id
        ):
            raise AccountError(403, "账号不可用，请联系管理员")
        token = secrets.token_urlsafe(48)
        session.query(AccountSession).filter(AccountSession.expires_at < now()).delete(
            synchronize_session=False
        )
        session.add(
            AccountSession(
                token_hash=hash_api_key(token),
                user_id=user.id,
                expires_at=now() + timedelta(hours=12),
            )
        )
        session.commit()
        return token


def session_user(session, token):
    row = session.get(AccountSession, hash_api_key(token)) if token else None
    user = session.get(User, row.user_id) if row and row.expires_at > now() else None
    account = session.get(SelfServiceAccount, user.id) if user else None
    if (
        not user
        or not account
        or user.is_deleted
        or user.status != "active"
        or user.role != "user"
        or user.tenant_id != settings.account_tenant_id
    ):
        raise AccountError(401, "登录已失效，请重新登录")
    return user


def mcp_config(token):
    with session_scope() as session:
        user = session_user(session, token)
        key = read_user_key(session, user)
        if not key:
            raise AccountError(403, "密钥已停用，请联系管理员")
        return {
            "mcpServers": {
                "docspace": {
                    "url": settings.mcp_public_url,
                    "headers": {"Authorization": "Bearer " + key},
                }
            }
        }


def logout(token):
    with session_scope() as session:
        if token:
            session.query(AccountSession).filter(
                AccountSession.token_hash == hash_api_key(token)
            ).delete()
            session.commit()


def list_requests(status, page, page_size):
    with session_scope() as session:
        base = session.query(RegistrationRequest).filter(
            RegistrationRequest.tenant_id == settings.account_tenant_id
        )
        pending = base.filter(RegistrationRequest.status == "pending").count()
        query = base.filter(RegistrationRequest.status == status) if status else base
        return {
            "pending": pending,
            "total": query.count(),
            "items": [
                request_view(session, r)
                for r in query.order_by(RegistrationRequest.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            ],
        }


def review(request_id, actor_id, approved, department_id=None, reason=None):
    with session_scope() as session:
        row = session.scalar(
            select(RegistrationRequest)
            .where(
                RegistrationRequest.id == request_id,
                RegistrationRequest.tenant_id == settings.account_tenant_id,
            )
            .with_for_update()
        )
        if row is None:
            raise AccountError(404, "申请不存在")
        if row.status != "pending":
            raise AccountError(409, "该申请已处理，请刷新列表")
        if approved:
            dept = eligible_department(session, department_id or row.department_id)
            user = User(
                tenant_id=row.tenant_id,
                username="member_" + secrets.token_hex(12),
                role="user",
                password_hash=row.password_hash,
                status="active",
            )
            session.add(user)
            session.flush()
            session.add(UserDepartment(user_id=user.id, department_id=dept.id))
            session.add(
                SelfServiceAccount(
                    user_id=user.id, tenant_id=row.tenant_id, email=row.email, phone=row.phone
                )
            )
            issue_user_key(session, user)
            row.user_id, row.department_id, row.status = user.id, dept.id, "approved"
        else:
            reason = (reason or "").strip()
            if not reason or len(reason) > 500:
                raise AccountError(400, "请填写拒绝原因（不超过 500 字）")
            row.status, row.review_reason = "rejected", reason
        row.reviewed_by, row.reviewed_at = actor_id, now()
        audit.log(
            session,
            row.tenant_id,
            actor_id,
            "registration_approve" if approved else "registration_reject",
            "registration_request",
            row.id,
        )
        session.commit()
        return request_view(session, row)
