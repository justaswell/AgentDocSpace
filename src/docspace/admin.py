"""管理后台 API（M4）：登录 + JWT 认证 + 工作台统计 + 各管理端点。"""
import mimetypes
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Response, UploadFile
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


# ---------- 客户管理端点（tenant 从 JWT 获取；vendor 进入实例见 Task 5） ----------

def _tenant_or_403(payload: dict) -> int:
    tenant_id = payload.get("tenant_id")
    if tenant_id is None:
        raise HTTPException(status_code=403, detail="厂商视角需先进入客户实例")
    return tenant_id


@router.get("/docs")
def list_docs_admin(page: int | None = None, page_size: int = 10,
                    keyword: str | None = None, payload: dict = Depends(_auth_header)):
    """文档列表。不传 page 时保持全量平铺返回（兼容旧调用）；
    传 page 时启用分页：{"items": [...], "total", "page", "page_size"}。
    keyword 对 path/original_name 模糊匹配（LIKE，通配符已转义）。"""
    from sqlalchemy import or_

    if page is not None and page < 1:
        raise HTTPException(status_code=400, detail="page 必须 ≥ 1")
    page_size = max(1, min(page_size, 200))

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        q = session.query(Document).filter(Document.tenant_id == tenant_id)
        if keyword:
            kw = (keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_"))
            kw = f"%{kw}%"
            q = q.filter(or_(Document.path.like(kw, escape="\\"),
                             Document.original_name.like(kw, escape="\\")))
        total = q.count()
        if page is not None:
            q = q.order_by(Document.id.desc())  # 分页需稳定排序：新文档在前
            q = q.offset((page - 1) * page_size).limit(page_size)
        docs = q.all()
        dept_name = {d.id: d.name for d in session.query(Department)
                     .filter(Department.tenant_id == tenant_id).all()}
        items = [{"id": d.id, "path": d.path, "dept": dept_name.get(d.department_id, "?"),
                  "original_name": d.original_name,
                  "format": d.format, "size_bytes": d.size_bytes, "status": d.status,
                  "is_exportable": d.is_exportable,
                  "updated_at": d.updated_at.isoformat()} for d in docs]
        if page is None:
            return items
        return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.post("/upload")
async def upload_doc_admin(file: list[UploadFile] = File(...), dept: str = Form(...),
                           path: str | None = Form(None),
                           payload: dict = Depends(_auth_header)):
    """批量上传（file 字段可多个，同批一个部门）。文件名即部门内相对路径，
    文件夹上传时前端以 webkitRelativePath 作文件名（含子目录）。逐文件独立
    事务：单个失败（如重复路径）返回 error 条目，不中断整批。每文件留审计。"""
    from docspace.audit import log
    from docspace.services import ingest_document

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        dep = (session.query(Department)
               .filter(Department.tenant_id == tenant_id, Department.name == dept).first())
        if dep is None:
            raise HTTPException(status_code=404, detail=f"部门不存在: {dept}")
    results = []
    for f in file:
        try:
            data = await f.read()
            p = path or (f.filename or "未命名")
            with session_scope() as session:
                doc = ingest_document(session, tenant_id, dep.id, p, f.filename or p, data)
                log(session, tenant_id, payload.get("user_id"), "upload", "document",
                    doc.id, detail=p,
                    result="ok" if doc.status == "ready" else "failed")
                session.commit()
            results.append({"id": doc.id, "path": p, "status": doc.status})
        except Exception as e:
            results.append({"path": getattr(f, "filename", "?"), "error": str(e)[:200]})
    return results


@router.patch("/docs/{doc_id}")
def patch_doc(doc_id: int, body: dict, payload: dict = Depends(_auth_header)):
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        doc = session.query(Document).filter(
            Document.id == doc_id, Document.tenant_id == tenant_id).first()
        if doc is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        if "is_exportable" in body:
            doc.is_exportable = bool(body["is_exportable"])
        session.commit()
        return {"id": doc.id, "is_exportable": doc.is_exportable}


@router.delete("/docs/{doc_id}")
def delete_doc(doc_id: int, payload: dict = Depends(_auth_header)):
    from docspace.models import DocumentAsset, ReadableView, VisionCache
    from docspace.services import _view_path

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        doc = session.query(Document).filter(
            Document.id == doc_id, Document.tenant_id == tenant_id).first()
        if doc is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        from docspace.storage import get_storage
        storage = get_storage()
        try:
            storage.delete(tenant_id, f"docs/{doc.id}")
        except Exception:
            pass
        _view_path(doc.id).unlink(missing_ok=True)
        # 图片资产跟随原文档生命周期（M8）：删对象存储文件 + 元数据行，避免 FK 报错
        for asset in session.query(DocumentAsset).filter(
                DocumentAsset.document_id == doc.id).all():
            try:
                storage.delete(doc.tenant_id, f"assets/{doc.id}/{asset.index:04d}.{asset.format}")
            except Exception:
                pass
            session.delete(asset)
        session.query(ReadableView).filter(ReadableView.document_id == doc.id).delete()
        session.query(VisionCache).filter(VisionCache.document_id == doc.id).delete()
        session.delete(doc)
        session.commit()
        return {"ok": True}


@router.get("/docs/{doc_id}/download")
def download_doc(doc_id: int, payload: dict = Depends(_auth_header)):
    """下载源文件（管理后台）。不门控 is_exportable：管理员对租户内文档有全权，
    该开关是 agent 侧导出语义，与此无关；每次下载留审计痕迹。"""
    from docspace.audit import log
    from docspace.storage import get_storage

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        doc = session.query(Document).filter(
            Document.id == doc_id, Document.tenant_id == tenant_id).first()
        if doc is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        try:
            data = get_storage().get(tenant_id, f"docs/{doc.id}")
        except Exception:
            raise HTTPException(status_code=404, detail="源文件缺失，请重新上传")
        log(session, tenant_id, payload.get("user_id"), "download", "document",
            doc.id, detail=doc.path, result="ok")
        session.commit()
    media_type = mimetypes.guess_type(doc.original_name)[0] or "application/octet-stream"
    disposition = f"attachment; filename*=UTF-8''{quote(doc.original_name)}"
    return Response(content=data, media_type=media_type,
                    headers={"Content-Disposition": disposition})


@router.post("/departments")
def create_department(body: dict, payload: dict = Depends(_auth_header)):
    tenant_id = _tenant_or_403(payload)
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="部门名不能为空")
    with session_scope() as session:
        if session.query(Department).filter(
                Department.tenant_id == tenant_id, Department.name == name).first():
            raise HTTPException(status_code=409, detail="部门已存在")
        dep = Department(tenant_id=tenant_id, name=name,
                         is_shared=bool(body.get("is_shared", False)))
        session.add(dep)
        session.commit()
        return {"id": dep.id, "name": dep.name}


@router.delete("/departments/{dep_id}")
def delete_department(dep_id: int, payload: dict = Depends(_auth_header)):
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        dep = session.query(Department).filter(
            Department.id == dep_id, Department.tenant_id == tenant_id).first()
        if dep is None:
            raise HTTPException(status_code=404, detail="部门不存在")
        if session.query(Document).filter(Document.department_id == dep_id).count():
            raise HTTPException(status_code=409, detail="部门下还有文档，无法删除")
        session.delete(dep)
        session.commit()
        return {"ok": True}


@router.get("/departments")
def list_departments(payload: dict = Depends(_auth_header)):
    """部门列表（含文档数，管理后台部门管理用）。"""
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        depts = (session.query(Department)
                 .filter(Department.tenant_id == tenant_id)
                 .order_by(Department.id).all())
        rows = []
        for dep in depts:
            cnt = session.query(Document).filter(Document.department_id == dep.id).count()
            rows.append({"id": dep.id, "name": dep.name, "is_shared": dep.is_shared,
                         "doc_count": cnt})
        return rows


@router.get("/users")
def list_users(payload: dict = Depends(_auth_header)):
    tenant_id = _tenant_or_403(payload)
    from docspace.models import UserDepartment

    with session_scope() as session:
        users = session.query(User).filter(User.tenant_id == tenant_id).all()
        rows = []
        for u in users:
            dept_ids = [ud.department_id for ud in session.query(UserDepartment)
                        .filter(UserDepartment.user_id == u.id).all()]
            rows.append({"id": u.id, "username": u.username, "role": u.role,
                         "status": u.status, "has_key": bool(u.api_key_hash),
                         "department_ids": dept_ids})
        return rows


@router.post("/users")
def create_user(body: dict, payload: dict = Depends(_auth_header)):
    from docspace.models import UserDepartment
    from docspace.security import generate_api_key, hash_api_key

    tenant_id = _tenant_or_403(payload)
    username = (body.get("username") or "").strip()
    role = body.get("role", "user")
    if not username:
        raise HTTPException(status_code=400, detail="用户名不能为空")
    with session_scope() as session:
        if session.query(User).filter(User.username == username).first():
            raise HTTPException(status_code=409, detail="用户名已存在")
        key = generate_api_key() if body.get("generate_key") else None
        user = User(tenant_id=tenant_id, username=username, role=role,
                    api_key_hash=hash_api_key(key) if key else None,
                    status="active")
        session.add(user)
        session.flush()
        for did in body.get("department_ids") or []:
            session.add(UserDepartment(user_id=user.id, department_id=did))
        session.commit()
        result = {"user": {"id": user.id, "username": user.username, "role": user.role}}
        if key:
            result["key"] = key  # 明文只显示一次
        return result


@router.post("/users/{uid}/key")
def generate_key(uid: int, payload: dict = Depends(_auth_header)):
    from docspace.security import generate_api_key, hash_api_key

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        user = session.query(User).filter(
            User.id == uid, User.tenant_id == tenant_id).first()
        if user is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        key = generate_api_key()
        user.api_key_hash = hash_api_key(key)
        session.commit()
        return {"key": key, "username": user.username}  # 明文只显示一次


@router.delete("/users/{uid}/key")
def revoke_key(uid: int, payload: dict = Depends(_auth_header)):
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        user = session.query(User).filter(
            User.id == uid, User.tenant_id == tenant_id).first()
        if user is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        user.api_key_hash = None
        session.commit()
        return {"ok": True, "username": user.username}


@router.patch("/users/{uid}")
def patch_user(uid: int, body: dict, payload: dict = Depends(_auth_header)):
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        user = session.query(User).filter(
            User.id == uid, User.tenant_id == tenant_id).first()
        if user is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        if "status" in body:
            user.status = body["status"]
        if "role" in body:
            user.role = body["role"]
        session.commit()
        return {"id": user.id, "status": user.status, "role": user.role}


@router.get("/qa")
def list_qa(payload: dict = Depends(_auth_header)):
    from docspace.models import QaPair

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        rows = session.query(QaPair).filter(QaPair.tenant_id == tenant_id).all()
        return [{"id": q.id, "question": q.question, "answer_summary": q.answer_summary,
                 "snippet": q.snippet, "hit_count": q.hit_count,
                 "created_at": q.created_at.isoformat()} for q in rows]


@router.delete("/qa")
def clear_qa(payload: dict = Depends(_auth_header)):
    from docspace.models import QaPair

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        session.query(QaPair).filter(QaPair.tenant_id == tenant_id).delete()
        session.commit()
        return {"ok": True}


@router.get("/audit")
def list_audit(action: str | None = None, user_id: int | None = None,
               limit: int = 100, payload: dict = Depends(_auth_header)):
    from docspace.models import AuditLog

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        q = session.query(AuditLog).filter(AuditLog.tenant_id == tenant_id)
        if action:
            q = q.filter(AuditLog.action == action)
        if user_id:
            q = q.filter(AuditLog.user_id == user_id)
        rows = q.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit).all()
        return [{"id": r.id, "user_id": r.user_id, "action": r.action,
                 "object_type": r.object_type, "object_id": r.object_id,
                 "detail": r.detail, "result": r.result,
                 "created_at": r.created_at.isoformat()} for r in rows]


@router.get("/usage")
def usage(payload: dict = Depends(_auth_header)):
    from docspace.audit import flush_usage
    from docspace.models import AuditLog, UsageSample

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        flush_usage(session)  # 内存计数落库
        mcp_calls = (session.query(func.coalesce(func.sum(UsageSample.mcp_calls), 0))
                     .filter(UsageSample.tenant_id == tenant_id).scalar()) or 0
        samples = (session.query(UsageSample)
                   .filter(UsageSample.tenant_id == tenant_id)
                   .order_by(UsageSample.sampled_at.asc()).all())
        bandwidth = [{"ts": s.sampled_at.isoformat(), "bytes_in": s.bytes_in,
                      "bytes_out": s.bytes_out, "calls": s.mcp_calls} for s in samples]
        storage_rows = (session.query(Department.name, func.sum(Document.size_bytes))
                        .join(Document, Document.department_id == Department.id)
                        .filter(Department.tenant_id == tenant_id)
                        .group_by(Department.id).all())
        return {"mcp_calls": mcp_calls,
                "bandwidth": bandwidth,
                "storage_by_dept": [{"dept": n, "bytes": b or 0} for n, b in storage_rows]}


@router.get("/settings")
def get_settings(payload: dict = Depends(_auth_header)):
    return {"vision_base_url": settings.vision_base_url,
            "vision_model": settings.vision_model,
            "vision_api_key_set": bool(settings.vision_api_key)}


@router.put("/settings")
def put_settings(body: dict, payload: dict = Depends(_auth_header)):
    if "vision_base_url" in body:
        settings.vision_base_url = body["vision_base_url"]
    if "vision_model" in body:
        settings.vision_model = body["vision_model"]
    if "vision_api_key" in body:
        settings.vision_api_key = body["vision_api_key"]  # 不落盘，进程级
    return {"vision_base_url": settings.vision_base_url,
            "vision_model": settings.vision_model,
            "vision_api_key_set": bool(settings.vision_api_key)}


# ---------- 厂商超级管理员端点（仅 role=vendor） ----------

def _vendor_or_403(payload: dict) -> None:
    if payload.get("role") != "vendor":
        raise HTTPException(status_code=403, detail="仅厂商可访问")


@router.get("/vendor/instances")
def vendor_instances(payload: dict = Depends(_auth_header)):
    _vendor_or_403(payload)
    from docspace.models import AuditLog, UsageSample

    with session_scope() as session:
        tenants = session.query(Tenant).all()
        rows = []
        for t in tenants:
            docs = session.query(Document).filter(Document.tenant_id == t.id).count()
            storage = (session.query(func.coalesce(func.sum(Document.size_bytes), 0))
                       .filter(Document.tenant_id == t.id).scalar()) or 0
            last = (session.query(AuditLog).filter(AuditLog.tenant_id == t.id)
                    .order_by(AuditLog.created_at.desc()).first())
            rows.append({"id": t.id, "name": t.name,
                         "documents": docs, "storage_bytes": storage,
                         "last_activity": last.created_at.isoformat() if last else None})
        return rows


@router.get("/vendor/enter")
def vendor_enter(tenant_id: int, payload: dict = Depends(_auth_header)):
    """厂商进入客户实例：签发该租户视角的 JWT（厂商常驻可见）。"""
    _vendor_or_403(payload)
    with session_scope() as session:
        if session.query(Tenant).filter(Tenant.id == tenant_id).first() is None:
            raise HTTPException(status_code=404, detail="租户不存在")
    token = create_token(-1, tenant_id, "vendor_admin", settings.admin_secret)
    return {"token": token, "tenant_id": tenant_id}


@router.get("/vendor/usage")
def vendor_usage(payload: dict = Depends(_auth_header)):
    from docspace.models import AuditLog, UsageSample

    _vendor_or_403(payload)
    with session_scope() as session:
        tenants = session.query(Tenant).all()
        instances = []
        for t in tenants:
            calls = (session.query(func.coalesce(func.sum(UsageSample.mcp_calls), 0))
                     .filter(UsageSample.tenant_id == t.id).scalar()) or 0
            storage = (session.query(func.coalesce(func.sum(Document.size_bytes), 0))
                       .filter(Document.tenant_id == t.id).scalar()) or 0
            instances.append({"tenant_id": t.id, "name": t.name,
                              "mcp_calls": calls, "storage_bytes": storage})
        return {"instances": instances}
