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
    """JWT 认证依赖：Authorization: Bearer <token>。

    M9 安全收窄：JWT 是无状态快照，除验签外还查库校验账号仍存在且
    status=active 且未逻辑删除——被删/停用用户的旧 token 在剩余有效期内
    不得继续访问管理后台（D3「任何入口不可见」）。vendor_admin（厂商
    进入实例的特权 token，user_id=-1）不落库，跳过查库。
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="未登录")
    token = authorization[7:]
    try:
        payload = decode_token(token, settings.admin_secret)
    except Exception:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
    if payload.get("role") != "vendor_admin":
        with session_scope() as session:
            u = session.query(User).filter(User.id == payload.get("user_id")).first()
            if u is None or u.is_deleted or u.status != "active":
                raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
    return payload


def _visible_user_or_403(session, payload: dict, uid: int) -> User:
    """取同租户未删除用户；dept_admin 仅限可见部门交集内的非 admin 用户。

    写操作（改/删/发 key）统一门槛：admin/vendor_admin 全量（不能操作自己）；
    dept_admin 不能操作超管、不能操作无部门交集的用户、不能操作自己。
    """
    tenant_id = _tenant_or_403(payload)
    role = payload.get("role")
    user = session.query(User).filter(
        User.id == uid, User.tenant_id == tenant_id,
        User.is_deleted.is_(False)).first()
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if role in ("admin", "vendor_admin"):
        if payload.get("user_id") == uid:
            raise HTTPException(status_code=400, detail="不能操作自己的账号")
        return user
    if payload.get("user_id") == uid:
        raise HTTPException(status_code=400, detail="不能操作自己的账号")
    if user.role == "admin":
        raise HTTPException(status_code=403, detail="无权操作超管账号")
    visible = _visible_dept_ids(session, payload)
    if visible is None:
        return user
    from docspace.models import UserDepartment
    dept_ids = {ud.department_id for ud in session.query(UserDepartment)
                .filter(UserDepartment.user_id == user.id).all()}
    if not (dept_ids & visible):
        raise HTTPException(status_code=403, detail="无权操作该用户")
    return user


@router.post("/login")
def login(body: dict):
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    with session_scope() as session:
        user = session.query(User).filter(User.username == username).first()
        if user is None or not user.password_hash or not verify_password(password, user.password_hash):
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        if user.is_deleted:  # D3：已删账号任何入口不可见
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        if user.status != "active":
            raise HTTPException(status_code=403, detail="账号已停用")
        # D5：仅 超管 / 部门管理员 / 厂商 可登录管理后台，普通用户走 MCP
        if user.role not in ("admin", "dept_admin", "vendor"):
            raise HTTPException(status_code=403, detail="普通用户不可登录管理后台，请使用 API key 走 MCP 服务")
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
            # M9：使用用户数不含逻辑删除账号（已删账号任何入口不可见）
            users = session.query(User).filter(User.is_deleted.is_(False)).count()
            storage = session.query(Document).with_entities(
                func.sum(Document.size_bytes)).scalar() or 0
            return {"documents": docs, "departments": depts, "users": users,
                    "storage_bytes": storage}
        docs = session.query(Document).filter(Document.tenant_id == tenant_id).count()
        depts = session.query(Department).filter(Department.tenant_id == tenant_id).count()
        users = session.query(User).filter(
            User.tenant_id == tenant_id, User.is_deleted.is_(False)).count()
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


def _visible_dept_ids(session, payload: dict) -> set[int] | None:
    """管理后台可见部门 id 集合（M9 D9 全链路收窄）。

    vendor_admin = None（不限，厂商进入实例后全权）；admin = 租户全部部门；
    dept_admin = UserDepartment 指定部门 + 共享区（与 MCP 侧同规则）。
    返回 None 表示不限部门（不叠加过滤条件）。
    """
    role = payload.get("role")
    tenant_id = payload.get("tenant_id")
    if role == "vendor_admin":
        return None
    if role == "admin":
        return {d.id for d in session.query(Department)
                .filter(Department.tenant_id == tenant_id).all()}
    from docspace.models import UserDepartment
    dept_ids = {ud.department_id for ud in session.query(UserDepartment)
                .filter(UserDepartment.user_id == payload.get("user_id")).all()}
    shared = {d.id for d in session.query(Department)
              .filter(Department.tenant_id == tenant_id, Department.is_shared.is_(True)).all()}
    return dept_ids | shared


@router.get("/docs")
def list_docs_admin(page: int | None = None, page_size: int = 10,
                    keyword: str | None = None, dept: str | None = None,
                    payload: dict = Depends(_auth_header)):
    """文档列表。不传 page 时保持全量平铺返回（兼容旧调用）；
    传 page 时启用分页：{"items": [...], "total", "page", "page_size"}。
    keyword 对 path/original_name 模糊匹配（LIKE，通配符已转义）；
    dept 按部门名过滤（须在当前用户可见部门内，否则 403）。"""
    from sqlalchemy import or_

    if page is not None and page < 1:
        raise HTTPException(status_code=400, detail="page 必须 ≥ 1")
    page_size = max(1, min(page_size, 200))

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        q = session.query(Document).filter(Document.tenant_id == tenant_id)
        visible = _visible_dept_ids(session, payload)
        if visible is not None:  # dept_admin 收窄（D9）；admin/vendor_admin 全量
            q = q.filter(Document.department_id.in_(visible))
        if dept:
            dep = (session.query(Department)
                   .filter(Department.tenant_id == tenant_id,
                           Department.name == dept).first())
            if dep is None:
                raise HTTPException(status_code=404, detail=f"部门不存在: {dept}")
            if visible is not None and dep.id not in visible:
                raise HTTPException(status_code=403, detail=f"无权访问该部门: {dept}")
            q = q.filter(Document.department_id == dep.id)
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
        visible = _visible_dept_ids(session, payload)
        dep = (session.query(Department)
               .filter(Department.tenant_id == tenant_id, Department.name == dept).first())
        if dep is None:
            raise HTTPException(status_code=404, detail=f"部门不存在: {dept}")
        if visible is not None and dep.id not in visible:
            raise HTTPException(status_code=403, detail=f"无权上传到该部门: {dept}")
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
        visible = _visible_dept_ids(session, payload)
        if visible is not None and doc.department_id not in visible:
            raise HTTPException(status_code=403, detail="无权操作该部门文档")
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
        visible = _visible_dept_ids(session, payload)
        if visible is not None and doc.department_id not in visible:
            raise HTTPException(status_code=403, detail="无权操作该部门文档")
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
        visible = _visible_dept_ids(session, payload)
        if visible is not None and doc.department_id not in visible:
            raise HTTPException(status_code=403, detail="无权操作该部门文档")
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
    """部门列表（含文档数）。D9：dept_admin 仅返回其可见部门（指定部门 + 共享区），
    admin/vendor_admin 全量——前端部门下拉（Docs 上传/WIKI）联动收窄，前端零改动。"""
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        visible = _visible_dept_ids(session, payload)
        q = session.query(Department).filter(Department.tenant_id == tenant_id)
        if visible is not None:
            q = q.filter(Department.id.in_(visible))
        depts = q.order_by(Department.id).all()
        rows = []
        for dep in depts:
            cnt = session.query(Document).filter(Document.department_id == dep.id).count()
            rows.append({"id": dep.id, "name": dep.name, "is_shared": dep.is_shared,
                         "doc_count": cnt})
        return rows


@router.get("/users")
def list_users(payload: dict = Depends(_auth_header)):
    """用户列表。D3：过滤已删除；D9：仅 dept_admin 视角按可见部门交集收窄
    （admin/vendor_admin 全量——含 D8 新建的无部门关联超管）。"""
    tenant_id = _tenant_or_403(payload)
    from docspace.models import UserDepartment

    with session_scope() as session:
        q = session.query(User).filter(User.tenant_id == tenant_id,
                                       User.is_deleted.is_(False))
        users = q.all()
        visible = None
        if payload.get("role") == "dept_admin":
            visible = _visible_dept_ids(session, payload)
        rows = []
        for u in users:
            dept_ids = [ud.department_id for ud in session.query(UserDepartment)
                        .filter(UserDepartment.user_id == u.id).all()]
            if visible is not None and not (set(dept_ids) & visible):
                continue  # dept_admin：无部门交集的用户不可见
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
    if role not in ("user", "dept_admin", "admin"):
        raise HTTPException(status_code=400, detail=f"不支持的角色: {role}")
    # 仅超管/厂商可创建超管（防 dept_admin 提权）
    if role == "admin" and payload.get("role") not in ("admin", "vendor_admin"):
        raise HTTPException(status_code=403, detail="仅超管可创建超管账号")
    dept_ids = list(body.get("department_ids") or [])
    with session_scope() as session:
        visible = _visible_dept_ids(session, payload)
        if role == "admin":
            # D8：超管恒为全部门，不接收/不存储 UserDepartment
            dept_ids = []
        elif role == "dept_admin":
            if not dept_ids:
                raise HTTPException(status_code=400, detail="部门管理员须至少选择一个部门")
            if visible is not None and not set(dept_ids) <= visible:
                raise HTTPException(status_code=403, detail="含无权管理的部门")
        else:  # user
            if len(dept_ids) != 1:
                raise HTTPException(status_code=400, detail="普通用户须且只能选择一个部门")
            if visible is not None and dept_ids[0] not in visible:
                raise HTTPException(status_code=403, detail="无权指定该部门")
        existing = {d.id for d in session.query(Department)
                    .filter(Department.tenant_id == tenant_id).all()}
        if not set(dept_ids) <= existing:
            raise HTTPException(status_code=400, detail="部门不存在")
        # 共享区自动对所有用户可见（D4/D6），不作为「所属部门」显式指定
        shared_ids = {d.id for d in session.query(Department)
                      .filter(Department.tenant_id == tenant_id,
                              Department.is_shared.is_(True)).all()}
        if set(dept_ids) & shared_ids:
            raise HTTPException(status_code=400, detail="共享区自动对所有用户可见，无需选择")
        if session.query(User).filter(User.username == username).first():
            raise HTTPException(status_code=409, detail="用户名已存在")
        key = generate_api_key() if body.get("generate_key") else None
        user = User(tenant_id=tenant_id, username=username, role=role,
                    api_key_hash=hash_api_key(key) if key else None,
                    status="active")
        session.add(user)
        session.flush()
        for did in dept_ids:
            session.add(UserDepartment(user_id=user.id, department_id=did))
        session.commit()
        result = {"user": {"id": user.id, "username": user.username, "role": user.role}}
        if key:
            result["key"] = key  # 明文只显示一次
        return result


@router.delete("/users/{uid}")
def delete_user(uid: int, payload: dict = Depends(_auth_header)):
    """逻辑删除（D2）：置 is_deleted + 吊销 key + 释放用户名（`{username}__deleted_{id}`，
    唯一约束不占坑，可重建同名）。删除后两通道（后台登录 / MCP key）立即失效。"""
    from docspace.audit import log

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        user = _visible_user_or_403(session, payload, uid)
        old_name = user.username
        user.is_deleted = True
        user.api_key_hash = None
        # 释放原用户名（截断防超 String(128)）
        new_name = f"{old_name}__deleted_{user.id}"
        user.username = new_name[:128]
        log(session, tenant_id, payload.get("user_id"), "user_delete", "user",
            user.id, detail=old_name, result="ok")
        session.commit()
        return {"ok": True, "username": old_name}


@router.post("/users/{uid}/key")
def generate_key(uid: int, payload: dict = Depends(_auth_header)):
    from docspace.security import generate_api_key, hash_api_key

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        user = _visible_user_or_403(session, payload, uid)
        key = generate_api_key()
        user.api_key_hash = hash_api_key(key)
        session.commit()
        return {"key": key, "username": user.username}  # 明文只显示一次


@router.delete("/users/{uid}/key")
def revoke_key(uid: int, payload: dict = Depends(_auth_header)):
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        user = _visible_user_or_403(session, payload, uid)
        user.api_key_hash = None
        session.commit()
        return {"ok": True, "username": user.username}


@router.patch("/users/{uid}")
def patch_user(uid: int, body: dict, payload: dict = Depends(_auth_header)):
    """改状态/角色。dept_admin 仅限可见部门交集内非 admin 用户，且不能改角色
    （防提权）；改角色仅超管/厂商。"""
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        user = _visible_user_or_403(session, payload, uid)
        if "role" in body and body["role"] != user.role \
                and payload.get("role") not in ("admin", "vendor_admin"):
            raise HTTPException(status_code=403, detail="仅超管可调整角色")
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
               page: int | None = None, page_size: int = 15, limit: int = 100,
               payload: dict = Depends(_auth_header)):
    """审计日志。不传 page 时保持旧行为（按 limit 截断返回数组，兼容 Dashboard）；
    传 page 时启用分页：{"items": [...], "total", "page", "page_size"}。"""
    from docspace.models import AuditLog

    if page is not None and page < 1:
        raise HTTPException(status_code=400, detail="page 必须 ≥ 1")
    page_size = max(1, min(page_size, 200))
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        q = session.query(AuditLog).filter(AuditLog.tenant_id == tenant_id)
        if action:
            q = q.filter(AuditLog.action == action)
        if user_id:
            q = q.filter(AuditLog.user_id == user_id)
        q = q.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        if page is not None:
            total = q.count()
            rows = q.offset((page - 1) * page_size).limit(page_size).all()
            items = [{"id": r.id, "user_id": r.user_id, "action": r.action,
                      "object_type": r.object_type, "object_id": r.object_id,
                      "detail": r.detail, "result": r.result,
                      "created_at": r.created_at.isoformat()} for r in rows]
            return {"items": items, "total": total, "page": page, "page_size": page_size}
        rows = q.limit(limit).all()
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
