"""管理后台 API（M4）：登录 + JWT 认证 + 工作台统计 + 各管理端点。"""
from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import func

from docspace.admin_auth import create_token, decode_token, verify_password
from docspace.config import settings
from docspace.db import session_scope
from docspace.models import Department, Document, Tenant, User

router = APIRouter(prefix="/api/admin")


def _auth_header(authorization: str | None = Header(default=None)) -> dict:
    """JWT 认证依赖：Authorization: Bearer <token>。"""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="未登录")
    token = authorization[7:]
    try:
        return decode_token(token, settings.admin_secret)
    except Exception:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")


@router.post("/login")
def login(body: dict):
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    with session_scope() as session:
        user = session.query(User).filter(User.username == username).first()
        if user is None or not user.password_hash or not verify_password(password, user.password_hash):
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        if user.status != "active":
            raise HTTPException(status_code=403, detail="账号已停用")
        token = create_token(user.id, user.tenant_id, user.role, settings.admin_secret)
        return {"token": token,
                "user": {"id": user.id, "username": user.username,
                         "role": user.role, "tenant_id": user.tenant_id}}


@router.get("/me")
def me(payload: dict = Depends(_auth_header)):
    return payload


@router.get("/dashboard")
def dashboard(payload: dict = Depends(_auth_header)):
    """工作台统计卡：文档总数/部门空间数/使用用户数/存储用量。"""
    tenant_id = payload.get("tenant_id")
    with session_scope() as session:
        if tenant_id is None:  # 厂商视角需指定租户，暂返回全局统计
            docs = session.query(Document).count()
            depts = session.query(Department).count()
            users = session.query(User).count()
            storage = session.query(Document).with_entities(
                func.sum(Document.size_bytes)).scalar() or 0
            return {"documents": docs, "departments": depts, "users": users,
                    "storage_bytes": storage}
        docs = session.query(Document).filter(Document.tenant_id == tenant_id).count()
        depts = session.query(Department).filter(Department.tenant_id == tenant_id).count()
        users = session.query(User).filter(User.tenant_id == tenant_id).count()
        storage = (session.query(func.sum(Document.size_bytes))
                   .filter(Document.tenant_id == tenant_id).scalar()) or 0
        return {"documents": docs, "departments": depts, "users": users,
                "storage_bytes": storage}
