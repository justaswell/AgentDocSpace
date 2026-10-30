"""管理后台 API（M4）：登录 + JWT 认证 + 工作台统计 + 各管理端点。"""

import json
import logging
import mimetypes
import time
from urllib.parse import quote

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Response,
    UploadFile,
)
from sqlalchemy import func

from docspace.admin_auth import (
    create_token,
    decode_token,
    hash_password,
    password_strength_error,
    verify_password,
)
from docspace.config import settings
from docspace.db import session_scope
from docspace.models import AuditLog, Department, Document, Tenant, User
from docspace.settings_store import save_settings

router = APIRouter(prefix="/api/admin")
_logger = logging.getLogger("docspace.qualification")

# VW-02: 登录频率限制（内存字典，5 分钟窗口内 5 次失败后锁定）
_login_attempts: dict[str, list[float]] = {}
_LOGIN_WINDOW = 300  # 5 分钟窗口
_LOGIN_MAX_FAILURES = 5  # 5 次失败后锁定 5 分钟


async def _read_upload_limited(file: UploadFile) -> bytes:
    """最多读取上限 + 1 字节；拒绝大文件前不把整个临时文件载入内存。"""
    limit = settings.max_upload_mb * 1024 * 1024
    if file.size is not None and file.size > limit:
        raise HTTPException(
            status_code=413, detail=f"文件过大，单文件上限 {settings.max_upload_mb}MB"
        )
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(
            status_code=413, detail=f"文件过大，单文件上限 {settings.max_upload_mb}MB"
        )
    return data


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
    if payload.get("role") not in ("admin", "dept_admin", "vendor", "vendor_admin"):
        raise HTTPException(status_code=403, detail="无权访问管理后台")
    if payload.get("role") != "vendor_admin":
        with session_scope() as session:
            u = session.query(User).filter(User.id == payload.get("user_id")).first()
            if (
                u is None
                or u.is_deleted
                or u.status != "active"
                or u.role != payload.get("role")
                or u.tenant_id != payload.get("tenant_id")
            ):
                raise HTTPException(status_code=401, detail="登录已失效，请重新登录")
    return payload


def _visible_user_or_403(session, payload: dict, uid: int) -> User:
    """取同租户未删除用户；dept_admin 仅限可见部门交集内的非 admin 用户。

    写操作（改/删/发 key）统一门槛：admin/vendor_admin 全量（不能操作自己）；
    dept_admin 不能操作超管、不能操作无部门交集的用户、不能操作自己。
    """
    tenant_id = _tenant_or_403(payload)
    role = payload.get("role")
    user = (
        session.query(User)
        .filter(User.id == uid, User.tenant_id == tenant_id, User.is_deleted.is_(False))
        .with_for_update()
        .first()
    )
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

    dept_ids = {
        ud.department_id
        for ud in session.query(UserDepartment).filter(UserDepartment.user_id == user.id).all()
    }
    if not (dept_ids & visible):
        raise HTTPException(status_code=403, detail="无权操作该用户")
    return user


@router.post("/login")
def login(body: dict):
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    # VW-02: 登录频率限制——5 分钟窗口内 5 次失败后锁定
    now = time.time()
    attempts = [t for t in _login_attempts.get(username, []) if now - t < _LOGIN_WINDOW]
    if len(attempts) >= _LOGIN_MAX_FAILURES:
        raise HTTPException(status_code=429, detail="登录失败次数过多，请 5 分钟后重试")
    with session_scope() as session:
        user = session.query(User).filter(User.username == username).first()
        if (
            user is None
            or not user.password_hash
            or not verify_password(password, user.password_hash)
        ):
            _login_attempts[username] = attempts + [now]
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        if user.is_deleted:  # D3：已删账号任何入口不可见
            _login_attempts[username] = attempts + [now]
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        if user.status != "active":
            raise HTTPException(status_code=403, detail="账号已停用")
        # D5：仅 超管 / 部门管理员 / 厂商 可登录管理后台，普通用户走 MCP
        if user.role not in ("admin", "dept_admin", "vendor"):
            raise HTTPException(
                status_code=403, detail="普通用户不可登录管理后台，请使用 API key 走 MCP 服务"
            )
        # 登录成功，清除失败记录
        _login_attempts.pop(username, None)
        token = create_token(user.id, user.tenant_id, user.role, settings.admin_secret)
        return {
            "token": token,
            "user": {
                "id": user.id,
                "username": user.username,
                "role": user.role,
                "tenant_id": user.tenant_id,
            },
        }


@router.get("/me")
def me(payload: dict = Depends(_auth_header)):
    return payload


@router.post("/password")
def change_password(body: dict, payload: dict = Depends(_auth_header)):
    """自助修改密码（后台登录账号用；普通 user 不可登录后台，天然用不到）。

    弱口令校验：新密码须过 password_strength_error；旧密码校验不过不改。
    改密后旧 JWT 在剩余有效期内仍可用（无 token 版本机制），如担心泄露
    可在改密后重新登录（登录会签发新 token）。
    """
    from docspace.audit import log

    uid = payload.get("user_id")
    if uid is None or uid < 0:  # vendor_admin 派生会话（user_id=-1）无独立账号
        raise HTTPException(status_code=400, detail="该会话无独立账号，不可修改密码")
    old_pw = body.get("old_password") or ""
    new_pw = body.get("new_password") or ""
    with session_scope() as session:
        u = session.query(User).filter(User.id == uid).first()
        if u is None or u.is_deleted:
            raise HTTPException(status_code=401, detail="账号不存在或已删除")
        if not u.password_hash:
            raise HTTPException(status_code=400, detail="该账号未启用密码登录（走 API key）")
        if not verify_password(old_pw, u.password_hash):
            raise HTTPException(status_code=400, detail="当前密码不正确")
        err = password_strength_error(new_pw)
        if err:
            raise HTTPException(status_code=400, detail=f"新密码过弱：{err}")
        u.password_hash = hash_password(new_pw)
        log(
            session,
            u.tenant_id,
            u.id,
            "password_change",
            "user",
            u.id,
            detail=u.username,
            result="ok",
        )
        session.commit()
    return {"ok": True}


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
            storage = (
                session.query(Document).with_entities(func.sum(Document.size_bytes)).scalar() or 0
            )
            audit_total = session.query(AuditLog).count()
            return {
                "documents": docs,
                "departments": depts,
                "users": users,
                "storage_bytes": storage,
                "audit_total": audit_total,
            }
        docs = session.query(Document).filter(Document.tenant_id == tenant_id).count()
        depts = session.query(Department).filter(Department.tenant_id == tenant_id).count()
        users = (
            session.query(User)
            .filter(User.tenant_id == tenant_id, User.is_deleted.is_(False))
            .count()
        )
        storage = (
            session.query(func.sum(Document.size_bytes))
            .filter(Document.tenant_id == tenant_id)
            .scalar()
        ) or 0
        audit_total = session.query(AuditLog).filter(AuditLog.tenant_id == tenant_id).count()
        return {
            "documents": docs,
            "departments": depts,
            "users": users,
            "storage_bytes": storage,
            "audit_total": audit_total,
        }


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
        return {
            d.id for d in session.query(Department).filter(Department.tenant_id == tenant_id).all()
        }
    from docspace.models import UserDepartment

    dept_ids = {
        ud.department_id
        for ud in session.query(UserDepartment)
        .filter(UserDepartment.user_id == payload.get("user_id"))
        .all()
    }
    shared = {
        d.id
        for d in session.query(Department)
        .filter(Department.tenant_id == tenant_id, Department.is_shared.is_(True))
        .all()
    }
    if role == "dept_admin":
        qd = (
            session.query(Department)
            .filter(Department.tenant_id == tenant_id, Department.is_qualification.is_(True))
            .first()
        )
        if qd is not None:
            dept_ids.add(qd.id)
    return dept_ids | shared


@router.get("/docs")
def list_docs_admin(
    page: int | None = None,
    page_size: int = 10,
    keyword: str | None = None,
    dept: str | None = None,
    payload: dict = Depends(_auth_header),
):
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
            dep = (
                session.query(Department)
                .filter(Department.tenant_id == tenant_id, Department.name == dept)
                .first()
            )
            if dep is None:
                raise HTTPException(status_code=404, detail=f"部门不存在: {dept}")
            if visible is not None and dep.id not in visible:
                raise HTTPException(status_code=403, detail=f"无权访问该部门: {dept}")
            q = q.filter(Document.department_id == dep.id)
        if keyword:
            kw = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            kw = f"%{kw}%"
            q = q.filter(
                or_(
                    Document.path.like(kw, escape="\\"),
                    Document.original_name.like(kw, escape="\\"),
                )
            )
        total = q.count()
        if page is not None:
            q = q.order_by(Document.id.desc())  # 分页需稳定排序：新文档在前
            q = q.offset((page - 1) * page_size).limit(page_size)
        docs = q.all()
        dept_name = {
            d.id: d.name
            for d in session.query(Department).filter(Department.tenant_id == tenant_id).all()
        }
        # M10：有资产的文档附首图缩略图 URL（index=1；图片文档=原文件，PDF/OOXML=
        # 首张内嵌图；仅当前页文档查询，无资产不查）
        from docspace.models import DocumentAsset
        from docspace.services import sign_asset_url

        thumb: dict[int, str] = {}
        has_assets: set[int] = set()
        if docs:
            for a in (
                session.query(DocumentAsset)
                .filter(
                    DocumentAsset.document_id.in_([d.id for d in docs]), DocumentAsset.index == 1
                )
                .all()
            ):
                thumb[a.document_id] = sign_asset_url(a)
            # R2：has_assets 供前端「解析」按钮判定（pending 图片文档或含资产）
            has_assets = {
                r[0]
                for r in session.query(DocumentAsset.document_id)
                .filter(DocumentAsset.document_id.in_([d.id for d in docs]))
                .all()
            }
        items = [
            {
                "id": d.id,
                "path": d.path,
                "dept": dept_name.get(d.department_id, "?"),
                "original_name": d.original_name,
                "format": d.format,
                "size_bytes": d.size_bytes,
                "status": d.status,
                "is_exportable": d.is_exportable,
                "thumb_url": thumb.get(d.id),
                "has_assets": d.id in has_assets,
                "updated_at": d.updated_at.isoformat(),
            }
            for d in docs
        ]
        if page is None:
            return items
        return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.post("/upload")
async def upload_doc_admin(
    file: list[UploadFile] = File(...),
    dept: str = Form(...),
    path: str | None = Form(None),
    payload: dict = Depends(_auth_header),
):
    """批量上传（file 字段可多个，同批一个部门）。文件名即部门内相对路径，
    文件夹上传时前端以 webkitRelativePath 作文件名（含子目录）。逐文件独立
    事务：单个失败（如重复路径）返回 error 条目，不中断整批。每文件留审计。

    R3：移除 R2 上传阈值判定——图片文档/内嵌图走本地 RapidOCR（免费秒级）
    全自动就绪；深度解析（VLM）为手动按需链路（POST /docs/transcribe）。
    """
    from docspace.audit import log
    from docspace.services import ingest_document

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        visible = _visible_dept_ids(session, payload)
        dep = (
            session.query(Department)
            .filter(Department.tenant_id == tenant_id, Department.name == dept)
            .first()
        )
        if dep is None:
            raise HTTPException(status_code=404, detail=f"部门不存在: {dept}")
        if visible is not None and dep.id not in visible:
            raise HTTPException(status_code=403, detail=f"无权上传到该部门: {dept}")
    results = []
    for f in file:
        try:
            data = await _read_upload_limited(f)
            p = path or (f.filename or "未命名")
            with session_scope() as session:
                doc = ingest_document(session, tenant_id, dep.id, p, f.filename or p, data)
                log(
                    session,
                    tenant_id,
                    payload.get("user_id"),
                    "upload",
                    "document",
                    doc.id,
                    detail=p,
                    result="ok" if doc.status == "ready" else "failed",
                )
                session.commit()
            results.append({"id": doc.id, "path": p, "status": doc.status})
        except HTTPException as e:
            results.append({"path": getattr(f, "filename", "?"), "error": e.detail})
        except Exception as e:
            # 含 ingest_document 抛出的「不支持的格式」——前端以红色 error 标签展示
            results.append({"path": getattr(f, "filename", "?"), "error": str(e)[:200]})
    return results


@router.patch("/docs/{doc_id}")
def patch_doc(doc_id: int, body: dict, payload: dict = Depends(_auth_header)):
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        doc = (
            session.query(Document)
            .filter(Document.id == doc_id, Document.tenant_id == tenant_id)
            .first()
        )
        if doc is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        visible = _visible_dept_ids(session, payload)
        if visible is not None and doc.department_id not in visible:
            raise HTTPException(status_code=403, detail="无权操作该部门文档")
        if "is_exportable" in body:
            doc.is_exportable = bool(body["is_exportable"])
        session.commit()
        return {"id": doc.id, "is_exportable": doc.is_exportable}


def _delete_doc_full(session, doc: Document) -> None:
    """删除文档全生命周期（R2 批量共用，逻辑与单删一致）：
    对象存储原文件 + 图片资产（对象存储 + 元数据）+ 视图文件 + ReadableView +
    VisionCache + Qualification + 记录行。调用方负责审计与 commit。

    R3 修复：子表（document_assets/readable_views/vision_cache/qualifications）
    用 bulk delete 立即执行——ORM session.delete 的排序对无 relationship 的
    表间顺序不保证，MySQL 下会出现「删 documents 时 assets 残留」的 FK 1451
    （sqlite 不强制 FK 掩盖了该问题，db.py 已为测试强制 PRAGMA foreign_keys=ON）。
    qualifications 表（M8+ 引入）同样有 document_id FK，删除文档时须一并清理。
    """
    from docspace.models import DocumentAsset, Qualification, ReadableView, VisionCache
    from docspace.services import _view_path
    from docspace.storage import get_storage

    storage = get_storage()
    try:
        storage.delete(doc.tenant_id, f"docs/{doc.id}")
    except Exception as e:
        _logger.warning("[删除] doc=%s 原文存储删除失败: %s", doc.id, e)
    _view_path(doc.id).unlink(missing_ok=True)
    # 图片资产跟随原文档生命周期（M8）：删对象存储文件（先收集后批量删元数据）
    for asset in session.query(DocumentAsset).filter(DocumentAsset.document_id == doc.id).all():
        try:
            storage.delete(doc.tenant_id, f"assets/{doc.id}/{asset.index:04d}.{asset.format}")
        except Exception as e:
            _logger.warning("[删除] doc=%s asset=%s 存储删除失败: %s", doc.id, asset.index, e)
    session.query(DocumentAsset).filter(DocumentAsset.document_id == doc.id).delete()
    session.query(ReadableView).filter(ReadableView.document_id == doc.id).delete()
    session.query(VisionCache).filter(VisionCache.document_id == doc.id).delete()
    session.query(Qualification).filter(Qualification.document_id == doc.id).delete()
    # M15: collect_tasks has document_id FK, must clean up before deleting doc
    from docspace.models import CollectTask

    session.query(CollectTask).filter(CollectTask.document_id == doc.id).delete()
    session.delete(doc)


@router.delete("/docs/{doc_id}")
def delete_doc(doc_id: int, payload: dict = Depends(_auth_header)):
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        doc = (
            session.query(Document)
            .filter(Document.id == doc_id, Document.tenant_id == tenant_id)
            .first()
        )
        if doc is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        visible = _visible_dept_ids(session, payload)
        if visible is not None and doc.department_id not in visible:
            raise HTTPException(status_code=403, detail="无权操作该部门文档")
        _delete_doc_full(session, doc)
        session.commit()
        return {"ok": True}


@router.post("/docs/batch-delete")
def batch_delete_docs(body: dict, payload: dict = Depends(_auth_header)):
    """批量删除（R2 改动 11）：逐条复用单删全生命周期 + 审计，单条失败不阻断
    整体，返回 {"deleted", "failed"}。不存在 id 计入 failed；任一越权 → 403
    整批拒绝（与单删同语义，防探测）。"""
    from docspace.audit import log

    tenant_id = _tenant_or_403(payload)
    doc_ids = [int(i) for i in (body.get("doc_ids") or [])]
    if not doc_ids:
        raise HTTPException(status_code=400, detail="doc_ids 不能为空")
    with session_scope() as session:
        visible = _visible_dept_ids(session, payload)
        found: dict[int, Document] = {}
        for did in doc_ids:
            doc = (
                session.query(Document)
                .filter(Document.id == did, Document.tenant_id == tenant_id)
                .first()
            )
            if doc is None:
                continue
            if visible is not None and doc.department_id not in visible:
                raise HTTPException(status_code=403, detail="无权操作该部门文档")
            found[did] = doc
        # 越权校验先于任何删除（整批拒绝语义：403 时一条不删）
        deleted = failed = 0
        for did in doc_ids:
            doc = found.get(did)
            if doc is None:
                failed += 1
                continue
            try:
                _delete_doc_full(session, doc)
                log(
                    session,
                    tenant_id,
                    payload.get("user_id"),
                    "delete",
                    "document",
                    doc.id,
                    detail=doc.path,
                    result="ok",
                )
                session.commit()
                deleted += 1
            except Exception:
                session.rollback()
                failed += 1
        return {"deleted": deleted, "failed": failed}


@router.post("/departments/{dep_id}/docs/clear")
def clear_department_docs(dep_id: int, payload: dict = Depends(_auth_header)):
    """一键清空部门（R2 改动 11）：删除该部门全部文档（全生命周期 + 审计）。
    空部门返回 deleted=0；dept_admin 越权 403（_visible_dept_ids）。"""
    from docspace.audit import log

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        dep = (
            session.query(Department)
            .filter(Department.id == dep_id, Department.tenant_id == tenant_id)
            .first()
        )
        if dep is None:
            raise HTTPException(status_code=404, detail="部门不存在")
        visible = _visible_dept_ids(session, payload)
        if visible is not None and dep_id not in visible:
            raise HTTPException(status_code=403, detail="无权操作该部门")
        docs = session.query(Document).filter(Document.department_id == dep_id).all()
        for doc in docs:
            _delete_doc_full(session, doc)
            log(
                session,
                tenant_id,
                payload.get("user_id"),
                "delete",
                "document",
                doc.id,
                detail=doc.path,
                result="ok",
            )
        session.commit()
        return {"deleted": len(docs)}


def _can_transcribe(session, doc: Document) -> bool:
    """手动解析可转述判定（R2 改动 11）：图片格式文档 pending 未转述恒可；
    内嵌图格式须已登记资产（视为含图）且视图尚无转述段落；其余跳过。

    R3 补丁：视觉 API 未配置时全部跳过（深度解析依赖 VLM 语义层）。"""
    from docspace import formats
    from docspace.services import _IMAGE_FORMATS, _view_path, _vision_configured

    if not _vision_configured():
        return False
    if doc.format in _IMAGE_FORMATS:
        return doc.status != "ready"  # ready 图片文档 = 已转述
    if doc.format not in (formats.PDF | formats.OOXML | formats.LEGACY):
        return False
    from docspace.models import DocumentAsset

    if session.query(DocumentAsset).filter(DocumentAsset.document_id == doc.id).count() == 0:
        return False  # 无资产且无内嵌图 → 跳过（返回提示，不报错）
    vp = _view_path(doc.id)
    if vp.exists() and "转述" in vp.read_text(encoding="utf-8"):
        return False  # 已转述（幂等：只转未转述）
    return True


def _spawn_transcribe(doc_ids: list[int]) -> None:
    """后台线程逐文档转述（R2 改动 11）：每线程独立 session（session_scope）；
    单文档失败置 failed 不阻断其余。测试环境 sqlite 并发写锁 → 测试同步调用
    底层转述函数，不测线程本身。"""
    import threading

    if not doc_ids:
        return

    def _worker():
        from docspace.services import transcribe_document

        with session_scope() as s:
            for did in doc_ids:
                doc = s.query(Document).filter(Document.id == did).first()
                if doc is None:
                    continue
                try:
                    ok = transcribe_document(s, doc)
                except Exception as e:
                    _logger.warning("[转录] doc=%s 失败: %s", did, e, exc_info=True)
                    ok = False
                doc.status = "ready" if ok else "failed"
                s.commit()  # 每文档独立事务，失败不影响已完成

    threading.Thread(target=_worker, daemon=True).start()


@router.post("/docs/transcribe")
def transcribe_docs(body: dict, payload: dict = Depends(_auth_header)):
    """深度解析（R3 语义，R2 改动 11 实现保留）：对指定文档后台线程执行 VLM
    语义层转述（OCR 文字层已随上传全自动，此接口为按需 VLM 深度解析，幂等）。

    可解析：pending 图片文档 + 含资产且视图无 VLM 转述段落的文档；其余跳过
    （返回 skipped 提示，不报错）。提交的文档先置 processing，后台线程
    逐文档转述（OCR 段落保留 + VLM 段落追加）→ ready/failed；前端检测
    processing 行时 3s 轮询列表。
    """
    from docspace.models import Document as DocModel

    tenant_id = _tenant_or_403(payload)
    doc_ids = [int(i) for i in (body.get("doc_ids") or [])]
    if not doc_ids:
        raise HTTPException(status_code=400, detail="doc_ids 不能为空")
    with session_scope() as session:
        visible = _visible_dept_ids(session, payload)
        found = {
            d.id: d
            for d in session.query(DocModel)
            .filter(DocModel.id.in_(doc_ids), DocModel.tenant_id == tenant_id)
            .all()
        }
        # 可见性校验先于任何状态修改（任一越权 → 403，未提交任何变更）
        for did in doc_ids:
            doc = found.get(did)
            if doc is not None and visible is not None and doc.department_id not in visible:
                raise HTTPException(status_code=403, detail="无权操作该部门文档")
        todo: list[int] = []
        skipped: list[int] = []
        for did in doc_ids:
            doc = found.get(did)
            if doc is None:
                continue  # 静默忽略不存在的 id（与批量删除一致）
            if _can_transcribe(session, doc):
                doc.status = "processing"
                todo.append(doc.id)
            else:
                skipped.append(doc.id)
        session.commit()
    if todo:
        _spawn_transcribe(todo)  # 无待转述文档时不启动线程
    from docspace.services import _vision_configured

    note = (
        "视觉 API 未配置，无法执行深度解析"
        if (skipped and not todo and not _vision_configured())
        else None
    )
    return {"processing": todo, "skipped": skipped, "note": note}


@router.get("/docs/{doc_id}/download")
def download_doc(doc_id: int, payload: dict = Depends(_auth_header)):
    """下载源文件（管理后台）。不门控 is_exportable：管理员对租户内文档有全权，
    该开关是 agent 侧导出语义，与此无关；每次下载留审计痕迹。"""
    from docspace.audit import log
    from docspace.storage import get_storage

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        doc = (
            session.query(Document)
            .filter(Document.id == doc_id, Document.tenant_id == tenant_id)
            .first()
        )
        if doc is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        visible = _visible_dept_ids(session, payload)
        if visible is not None and doc.department_id not in visible:
            raise HTTPException(status_code=403, detail="无权操作该部门文档")
        try:
            data = get_storage().get(tenant_id, f"docs/{doc.id}")
        except Exception:
            # Fallback: wiki and other auto-generated docs have no stored source
            # file; reconstruct from ReadableView (view layer text).
            from docspace.services import _view_path, _read_view_lines
            from docspace.models import ReadableView

            views = (
                session.query(ReadableView)
                .filter(ReadableView.document_id == doc.id)
                .order_by(ReadableView.page)
                .all()
            )
            if not views:
                raise HTTPException(status_code=404, detail="源文件缺失，请重新上传")
            vp = _view_path(doc.id)
            if not vp.exists():
                raise HTTPException(status_code=404, detail="源文件缺失，请重新上传")
            parts = []
            for v in views:
                parts.append("\n".join(_read_view_lines(vp, v.line_start, v.line_count)))
            data = "\n".join(parts).encode("utf-8")
        log(
            session,
            tenant_id,
            payload.get("user_id"),
            "download",
            "document",
            doc.id,
            detail=doc.path,
            result="ok",
        )
        session.commit()
    media_type = mimetypes.guess_type(doc.original_name)[0] or "application/octet-stream"
    disposition = f"attachment; filename*=UTF-8''{quote(doc.original_name)}"
    # attachment（浏览器只下载不渲染）+ nosniff：即便上传的是 html/svg，
    # 也不会在本站源上被当成页面执行（矢量文档的原文件仍原样保留可下载）
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": disposition, "X-Content-Type-Options": "nosniff"},
    )


@router.get("/docs/{doc_id}/assets")
def list_doc_assets(doc_id: int, payload: dict = Depends(_auth_header)):
    """文档图片资产清单（M10 D10 管理后台展示）：JWT + 可见部门过滤，
    每条资产附带签名访问 URL（10 分钟时效，页面刷新重新拉取本接口获取新 URL）。"""
    from docspace.models import DocumentAsset
    from docspace.services import sign_asset_url

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        doc = (
            session.query(Document)
            .filter(Document.id == doc_id, Document.tenant_id == tenant_id)
            .first()
        )
        if doc is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        visible = _visible_dept_ids(session, payload)
        if visible is not None and doc.department_id not in visible:
            raise HTTPException(status_code=403, detail="无权操作该部门文档")
        assets = (
            session.query(DocumentAsset)
            .filter(DocumentAsset.document_id == doc_id)
            .order_by(DocumentAsset.index)
            .all()
        )
        return [
            {
                "index": a.index,
                "page": a.page,
                "format": a.format,
                "size_bytes": a.size_bytes,
                "mime": a.mime,
                "url": sign_asset_url(a),
            }
            for a in assets
        ]


@router.post("/departments")
def create_department(body: dict, payload: dict = Depends(_auth_header)):
    tenant_id = _tenant_or_403(payload)
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="部门名不能为空")
    with session_scope() as session:
        if (
            session.query(Department)
            .filter(Department.tenant_id == tenant_id, Department.name == name)
            .first()
        ):
            raise HTTPException(status_code=409, detail="部门已存在")
        dep = Department(
            tenant_id=tenant_id, name=name, is_shared=bool(body.get("is_shared", False))
        )
        session.add(dep)
        session.commit()
        return {"id": dep.id, "name": dep.name}


@router.delete("/departments/{dep_id}")
def delete_department(dep_id: int, payload: dict = Depends(_auth_header)):
    """删除部门（R2 改动 10：新增用户占用检查——部门下还有用户时 409，
    与用户编辑功能同批上线，避免「删不掉也移不走」）。"""
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        dep = (
            session.query(Department)
            .filter(Department.id == dep_id, Department.tenant_id == tenant_id)
            .first()
        )
        if dep is None:
            raise HTTPException(status_code=404, detail="部门不存在")
        doc_cnt = session.query(Document).filter(Document.department_id == dep_id).count()
        if doc_cnt:
            raise HTTPException(status_code=409, detail=f"部门下还有 {doc_cnt} 篇文档，无法删除")
        from docspace.models import UserDepartment

        user_cnt = (
            session.query(UserDepartment).filter(UserDepartment.department_id == dep_id).count()
        )
        if user_cnt:
            raise HTTPException(
                status_code=409, detail=f"部门下还有 {user_cnt} 个用户，请先重新指派或删除用户"
            )
        session.delete(dep)
        session.commit()
        return {"ok": True}


@router.get("/departments")
def list_departments(
    page: int | None = None, page_size: int = 15, payload: dict = Depends(_auth_header)
):
    """部门列表（含文档数）。D9：dept_admin 仅返回其可见部门（指定部门 + 共享区），
    admin/vendor_admin 全量——前端部门下拉（Docs 上传/WIKI）联动收窄，前端零改动。
    M10：可选 page/page_size 分页（不传 = 全量数组，兼容旧调用）；
    传参返回 {"total", "items"}。dept_admin 收窄先于分页切片。"""
    if page is not None and page < 1:
        raise HTTPException(status_code=400, detail="page 必须 ≥ 1")
    page_size = max(1, min(page_size, 200))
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
            rows.append(
                {"id": dep.id, "name": dep.name, "is_shared": dep.is_shared, "doc_count": cnt}
            )
        if page is None:
            return rows
        total = len(rows)
        start = (page - 1) * page_size
        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": rows[start : start + page_size],
        }


@router.get("/users")
def list_users(page: int | None = None, page_size: int = 15, payload: dict = Depends(_auth_header)):
    """用户列表。D3：过滤已删除；D9：仅 dept_admin 视角按可见部门交集收窄
    （admin/vendor_admin 全量——含 D8 新建的无部门关联超管）。
    M10：可选 page/page_size 分页（不传 = 全量数组，兼容旧调用）；
    dept_admin 收窄是内存过滤，分页切片必须在过滤后（先过滤再分页）。"""
    tenant_id = _tenant_or_403(payload)
    from docspace.models import UserDepartment

    if page is not None and page < 1:
        raise HTTPException(status_code=400, detail="page 必须 ≥ 1")
    page_size = max(1, min(page_size, 200))
    with session_scope() as session:
        q = session.query(User).filter(User.tenant_id == tenant_id, User.is_deleted.is_(False))
        users = q.all()
        visible = None
        if payload.get("role") == "dept_admin":
            visible = _visible_dept_ids(session, payload)
        from docspace.models import SelfServiceAccount

        accounts = {
            a.user_id: a
            for a in session.query(SelfServiceAccount).filter(
                SelfServiceAccount.tenant_id == tenant_id
            )
        }
        rows = []
        for u in users:
            if u.role == "admin":
                # D8：超管恒全部门，dept_admin 隐式可见（不依赖 UserDepartment）
                dept_ids = []
                rows.append(
                    {
                        "id": u.id,
                        "username": u.username,
                        "role": u.role,
                        "status": u.status,
                        "has_key": bool(u.api_key_hash),
                        "department_ids": dept_ids,
                    }
                )
                continue
            dept_ids = [
                ud.department_id
                for ud in session.query(UserDepartment).filter(UserDepartment.user_id == u.id).all()
            ]
            if visible is not None and not (set(dept_ids) & visible):
                continue  # dept_admin：无部门交集的用户不可见
            rows.append(
                {
                    "id": u.id,
                    "username": u.username,
                    "role": u.role,
                    "status": u.status,
                    "has_key": bool(u.api_key_hash),
                    "department_ids": dept_ids,
                }
            )
        for row in rows:
            account = accounts.get(row["id"])
            row["email"] = account.email if account else None
            row["phone"] = account.phone if account else None
        if page is None:
            return rows
        total = len(rows)
        start = (page - 1) * page_size
        return {
            "total": total,
            "page": page,
            "page_size": page_size,
            "items": rows[start : start + page_size],
        }


def _validate_user_departments(session, payload: dict, role: str, dept_ids: list[int]) -> list[int]:
    """用户部门校验（create_user / patch_user 共用，返回实际存储的 department_ids）。

    与 M9 D8 规则一致：admin 不接收/不存储 UserDepartment（恒为全部门）；
    dept_admin 须 ≥1 且全部在操作者可见部门内；普通 user 恰 1 个且可见。
    共享区自动可见，不可显式指定。"""
    tenant_id = payload.get("tenant_id")
    visible = _visible_dept_ids(session, payload)
    if role == "admin":
        # D8：超管恒为全部门，不接收/不存储 UserDepartment
        # 同时清理历史残留（seed.py 旧版曾给 admin 绑定部门）
        from docspace.models import UserDepartment, User

        admin_uids = [u.id for u in session.query(User.id).filter(User.role == "admin").all()]
        if admin_uids:
            session.query(UserDepartment).filter(UserDepartment.user_id.in_(admin_uids)).delete(
                synchronize_session=False
            )
        return []
    if role == "dept_admin":
        if not dept_ids:
            raise HTTPException(status_code=400, detail="部门管理员须至少选择一个部门")
        if visible is not None and not set(dept_ids) <= visible:
            raise HTTPException(status_code=403, detail="含无权管理的部门")
    else:  # user：R2 放开为多部门（≥1），可见性校验不变
        if len(dept_ids) < 1:
            raise HTTPException(status_code=400, detail="普通用户须至少选择一个部门")
        if visible is not None and not set(dept_ids) <= visible:
            raise HTTPException(status_code=403, detail="含无权指定的部门")
    existing = {
        d.id for d in session.query(Department).filter(Department.tenant_id == tenant_id).all()
    }
    if not set(dept_ids) <= existing:
        raise HTTPException(status_code=400, detail="部门不存在")
    # 共享区自动对所有用户可见（D4/D6），不作为「所属部门」显式指定
    shared_ids = {
        d.id
        for d in session.query(Department)
        .filter(Department.tenant_id == tenant_id, Department.is_shared.is_(True))
        .all()
    }
    if set(dept_ids) & shared_ids:
        raise HTTPException(status_code=400, detail="共享区自动对所有用户可见，无需选择")
    return dept_ids


@router.post("/users")
def create_user(body: dict, response: Response, payload: dict = Depends(_auth_header)):
    response.headers["Cache-Control"] = "no-store"
    from docspace.models import UserDepartment
    from docspace.credentials import issue_user_key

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
        dept_ids = _validate_user_departments(session, payload, role, dept_ids)
        if session.query(User).filter(User.username == username).first():
            raise HTTPException(status_code=409, detail="用户名已存在")
        user = User(tenant_id=tenant_id, username=username, role=role, status="active")
        session.add(user)
        session.flush()
        for did in dept_ids:
            session.add(UserDepartment(user_id=user.id, department_id=did))
        key = issue_user_key(session, user) if body.get("generate_key") else None
        session.commit()
        result = {"user": {"id": user.id, "username": user.username, "role": user.role}}
        if key:
            result["key"] = key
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
        from docspace.credentials import revoke_user_key

        revoke_user_key(session, user)
        from docspace.models import AccountSession

        session.query(AccountSession).filter(AccountSession.user_id == uid).delete()
        # 释放原用户名（截断防超 String(128)）
        new_name = f"{old_name}__deleted_{user.id}"
        user.username = new_name[:128]
        log(
            session,
            tenant_id,
            payload.get("user_id"),
            "user_delete",
            "user",
            user.id,
            detail=old_name,
            result="ok",
        )
        session.commit()
        return {"ok": True, "username": old_name}


@router.post("/users/{uid}/key")
def generate_key(uid: int, response: Response, payload: dict = Depends(_auth_header)):
    response.headers["Cache-Control"] = "no-store"
    from docspace.credentials import issue_user_key

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        user = _visible_user_or_403(session, payload, uid)
        # 锁定用户，确保并发重新生成的密文与索引始终一致。
        session.refresh(user, with_for_update=True)
        if user.is_deleted:
            raise HTTPException(404, "用户不存在")
        key = issue_user_key(session, user)
        session.commit()
        return {"key": key, "username": user.username}


@router.get("/users/{uid}/key")
def view_key(uid: int, response: Response, payload: dict = Depends(_auth_header)):
    from docspace.credentials import read_user_key

    response.headers["Cache-Control"] = "no-store"
    with session_scope() as session:
        if uid == payload.get("user_id") and payload.get("role") == "admin":
            user = session.get(User, uid)
        else:
            user = _visible_user_or_403(session, payload, uid)
        if user.status != "active":
            raise HTTPException(403, "账号已停用")
        try:
            key = read_user_key(session, user)
        except RuntimeError:
            raise HTTPException(503, "密钥服务不可用，请检查加密配置") from None
        if not key:
            raise HTTPException(404, "密钥已吊销或尚未生成")
        return {"key": key, "username": user.username}


@router.delete("/users/{uid}/key")
def revoke_key(uid: int, payload: dict = Depends(_auth_header)):
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        user = _visible_user_or_403(session, payload, uid)
        from docspace.credentials import revoke_user_key

        revoke_user_key(session, user)
        session.commit()
        return {"ok": True, "username": user.username}


@router.patch("/users/{uid}")
def patch_user(uid: int, body: dict, payload: dict = Depends(_auth_header)):
    """编辑用户（R2 改动 10）：改状态/角色/姓名/部门。

    角色权限沿用 M9：改角色仅超管/厂商；dept_admin 仅限可见部门交集内非
    admin 用户（防提权）。部门校验复用 create_user 规则（_validate_user_
    departments），UserDepartment 先删后插全量替换；超管不接收/不存储关联。
    改名重名 → 409。"""
    from docspace.models import UserDepartment

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        user = _visible_user_or_403(session, payload, uid)
        new_role = body.get("role", user.role)
        if new_role not in ("user", "dept_admin", "admin"):
            raise HTTPException(status_code=400, detail=f"不支持的角色: {new_role}")
        if new_role != user.role and payload.get("role") not in ("admin", "vendor_admin"):
            raise HTTPException(status_code=403, detail="仅超管可调整角色")
        if "status" in body:
            if body["status"] not in ("active", "disabled"):
                raise HTTPException(400, "不支持的账号状态")
            user.status = body["status"]
        if user.status != "active" or new_role != user.role:
            from docspace.models import AccountSession

            session.query(AccountSession).filter(AccountSession.user_id == uid).delete()
        if "username" in body:
            name = (body["username"] or "").strip()
            if not name:
                raise HTTPException(status_code=400, detail="用户名不能为空")
            if session.query(User).filter(User.username == name, User.id != uid).first():
                raise HTTPException(status_code=409, detail="用户名已存在")
            user.username = name
        # 部门变更（显式传 department_ids 或角色变更后原关联不再适用）→ 先删后插
        if "department_ids" in body or new_role != user.role:
            dept_ids = _validate_user_departments(
                session, payload, new_role, list(body.get("department_ids") or [])
            )
            session.query(UserDepartment).filter(UserDepartment.user_id == uid).delete()
            for did in dept_ids:
                session.add(UserDepartment(user_id=uid, department_id=did))
        user.role = new_role
        session.commit()
        return {"id": user.id, "username": user.username, "status": user.status, "role": user.role}


@router.get("/docs/{doc_id}/view")
def view_doc_text(doc_id: int, payload: dict = Depends(_auth_header)):
    """文档可读视图文本（M10 D10 预览面板）：可见部门过滤后返回视图文件内容
    （图片文档 = VLM 转述文本；普通文档 = 归一化文本）。"""
    from docspace.services import _view_path

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        doc = (
            session.query(Document)
            .filter(Document.id == doc_id, Document.tenant_id == tenant_id)
            .first()
        )
        if doc is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        visible = _visible_dept_ids(session, payload)
        if visible is not None and doc.department_id not in visible:
            raise HTTPException(status_code=403, detail="无权操作该部门文档")
        p = _view_path(doc_id)
        if not p.exists():
            return {
                "id": doc_id,
                "status": doc.status,
                "content": "",
                "note": "文档尚未生成可读视图（pending/failed）",
            }
        content = p.read_text(encoding="utf-8")
    return {"id": doc_id, "status": doc.status, "content": content}


@router.get("/qa")
def list_qa(
    page: int | None = None,
    page_size: int = 20,
    search: str | None = None,
    payload: dict = Depends(_auth_header),
):
    """QA 问答对列表。不传 page 时返回全量数组（兼容旧行为）；
    传 page 时返回分页结构 {items, total, page, page_size}。
    search 可选：模糊匹配 question 字段。"""
    from docspace.models import DocumentAsset, QaPair
    from docspace.services import sign_asset_url

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        q = session.query(QaPair).filter(QaPair.tenant_id == tenant_id)
        if search:
            q = q.filter(QaPair.question.contains(search))
        if page is not None:
            if page < 1:
                raise HTTPException(status_code=400, detail="page 必须 >= 1")
            page_size = max(1, min(page_size, 200))
            total = q.count()
            rows = (
                q.order_by(QaPair.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
            )
        else:
            rows = q.order_by(QaPair.id.desc()).all()

        visible = _visible_dept_ids(session, payload)
        items = []
        for qa in rows:
            try:
                doc_ids = json.loads(qa.doc_ids)
            except json.JSONDecodeError:
                doc_ids = []
            q_assets = session.query(DocumentAsset).filter(
                DocumentAsset.document_id.in_(doc_ids or [0])
            )
            if visible is not None:
                q_assets = q_assets.join(Document, Document.id == DocumentAsset.document_id).filter(
                    Document.department_id.in_(visible)
                )
            assets = q_assets.order_by(DocumentAsset.document_id, DocumentAsset.index).all()
            items.append(
                {
                    "id": qa.id,
                    "question": qa.question,
                    "answer_summary": qa.answer_summary,
                    "snippet": qa.snippet,
                    "hit_count": qa.hit_count,
                    "doc_ids": sorted(doc_ids or []),
                    "images": [sign_asset_url(a) for a in assets],
                    "created_at": qa.created_at.isoformat(),
                }
            )
        if page is not None:
            return {"items": items, "total": total, "page": page, "page_size": page_size}
        return items


@router.put("/qa/{qa_id}")
def update_qa(qa_id: int, body: dict = Body(...), payload: dict = Depends(_auth_header)):
    """编辑问答对（question / answer_summary / snippet）。
    改 question 时重算 embedding（M18）。"""
    from docspace.models import QaPair
    from docspace.qa import _compute_embedding, _serialize_embedding

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        qa = session.query(QaPair).filter(QaPair.id == qa_id, QaPair.tenant_id == tenant_id).first()
        if qa is None:
            raise HTTPException(status_code=404, detail="问答对不存在")
        new_question = body.get("question")
        if new_question and new_question != qa.question:
            qa.question = new_question
            # 重算 embedding
            emb = _compute_embedding(new_question)
            if emb is not None:
                qa.embedding = _serialize_embedding(emb)
            else:
                qa.embedding = None
        if "answer_summary" in body:
            qa.answer_summary = body["answer_summary"]
        if "snippet" in body:
            qa.snippet = body["snippet"]
        session.commit()
        return {"ok": True}


@router.delete("/qa/{qa_id}")
def delete_qa(qa_id: int, payload: dict = Depends(_auth_header)):
    """删除单条问答对。"""
    from docspace.models import QaPair

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        qa = session.query(QaPair).filter(QaPair.id == qa_id, QaPair.tenant_id == tenant_id).first()
        if qa is None:
            raise HTTPException(status_code=404, detail="问答对不存在")
        session.delete(qa)
        session.commit()
        return {"ok": True}


@router.get("/qa/export")
def export_qa(payload: dict = Depends(_auth_header)):
    """导出全量问答对 JSON。"""
    from docspace.models import QaPair

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        rows = session.query(QaPair).filter(QaPair.tenant_id == tenant_id).order_by(QaPair.id).all()
        items = []
        for qa in rows:
            try:
                doc_ids = json.loads(qa.doc_ids)
            except json.JSONDecodeError:
                doc_ids = []
            items.append(
                {
                    "id": qa.id,
                    "question": qa.question,
                    "answer_summary": qa.answer_summary,
                    "snippet": qa.snippet,
                    "hit_count": qa.hit_count,
                    "doc_ids": sorted(doc_ids or []),
                    "created_at": qa.created_at.isoformat(),
                    "updated_at": qa.updated_at.isoformat() if hasattr(qa, "updated_at") else None,
                }
            )
        return Response(
            content=json.dumps(items, ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": "attachment; filename=qa_export.json"},
        )


@router.post("/qa/cleanup")
def trigger_qa_cleanup(payload: dict = Depends(_auth_header)):
    """手动触发 QA 问答对 LLM 合并去重。"""
    from docspace.qa_cleanup import cleanup_qa

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        result = cleanup_qa(session, tenant_id)
        return result


@router.delete("/qa")
def clear_qa(payload: dict = Depends(_auth_header)):
    from docspace.models import QaPair

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        session.query(QaPair).filter(QaPair.tenant_id == tenant_id).delete()
        session.commit()
        return {"ok": True}


@router.get("/audit")
def list_audit(
    action: str | None = None,
    user_id: int | None = None,
    page: int | None = None,
    page_size: int = 15,
    limit: int = 100,
    payload: dict = Depends(_auth_header),
):
    """审计日志。不传 page 时保持旧行为（按 limit 截断返回数组，兼容 Dashboard）；
    传 page 时启用分页：{"items": [...], "total", "page", "page_size"}。"""
    from docspace.models import AuditLog, User

    if page is not None and page < 1:
        raise HTTPException(status_code=400, detail="page 必须 ≥ 1")
    page_size = max(1, min(page_size, 200))
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        q = (
            session.query(AuditLog, User.username)
            .outerjoin(User, AuditLog.user_id == User.id)
            .filter(AuditLog.tenant_id == tenant_id)
        )
        if action:
            q = q.filter(AuditLog.action == action)
        if user_id:
            q = q.filter(AuditLog.user_id == user_id)
        q = q.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        if page is not None:
            total = q.count()
            rows = q.offset((page - 1) * page_size).limit(page_size).all()
            items = [
                {
                    "id": r.id,
                    "user_id": r.user_id,
                    "username": uname or "—",
                    "action": r.action,
                    "object_type": r.object_type,
                    "object_id": r.object_id,
                    "detail": r.detail,
                    "result": r.result,
                    "created_at": r.created_at.isoformat(),
                }
                for r, uname in rows
            ]
            return {"items": items, "total": total, "page": page, "page_size": page_size}
        rows = q.limit(limit).all()
        return [
            {
                "id": r.id,
                "user_id": r.user_id,
                "username": uname or "—",
                "action": r.action,
                "object_type": r.object_type,
                "object_id": r.object_id,
                "detail": r.detail,
                "result": r.result,
                "created_at": r.created_at.isoformat(),
            }
            for r, uname in rows
        ]


@router.get("/usage")
def usage(payload: dict = Depends(_auth_header)):
    from docspace.audit import flush_usage
    from docspace.models import AuditLog, UsageSample

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        flush_usage(session)  # 内存计数落库
        mcp_calls = (
            session.query(func.coalesce(func.sum(UsageSample.mcp_calls), 0))
            .filter(UsageSample.tenant_id == tenant_id)
            .scalar()
        ) or 0
        samples = (
            session.query(UsageSample)
            .filter(UsageSample.tenant_id == tenant_id)
            .order_by(UsageSample.sampled_at.asc())
            .all()
        )
        bandwidth = [
            {
                "ts": s.sampled_at.isoformat(),
                "bytes_in": s.bytes_in,
                "bytes_out": s.bytes_out,
                "calls": s.mcp_calls,
            }
            for s in samples
        ]
        storage_rows = (
            session.query(Department.name, func.sum(Document.size_bytes))
            .join(Document, Document.department_id == Department.id)
            .filter(Department.tenant_id == tenant_id)
            .group_by(Department.id)
            .all()
        )
        return {
            "mcp_calls": mcp_calls,
            "bandwidth": bandwidth,
            "storage_by_dept": [{"dept": n, "bytes": b or 0} for n, b in storage_rows],
        }


@router.get("/settings")
def get_settings(payload: dict = Depends(_auth_header)):
    # 受限代管模式：厂商（未进入实例的 vendor 角色）不可读/改全局配置
    if payload.get("role") == "vendor" and not settings.vendor_full_access:
        raise HTTPException(status_code=403, detail="受限代管模式：厂商不可访问系统设置")
    # VW-05/VW-07: 不返回实际 base_url，仅返回是否已配置
    return {
        "vision_configured": bool(settings.vision_base_url),
        "vision_model": settings.vision_model,
        "vision_api_key_set": bool(settings.vision_api_key),
        "llm_configured": bool(settings.llm_base_url or settings.vision_base_url),
        "llm_model": settings.llm_model,
        "llm_api_key_set": bool(settings.llm_api_key or settings.vision_api_key),
        "text_model": settings.text_model,
        "embedding_configured": bool(settings.embedding_base_url),
        "embedding_model": settings.embedding_model,
        "embedding_api_key_set": bool(settings.embedding_api_key),
        "qualification_recheck_mode": getattr(settings, "qualification_recheck_mode", "ocr"),
        "qualification_vlm_fallback": getattr(settings, "qualification_vlm_fallback", False),
    }


@router.put("/settings")
def put_settings(body: dict, payload: dict = Depends(_auth_header)):
    # 受限代管模式：厂商不可修改全局配置（防篡改 VLM/LLM 端点与密钥）
    if payload.get("role") == "vendor" and not settings.vendor_full_access:
        raise HTTPException(status_code=403, detail="受限代管模式：厂商不可修改系统设置")
    # M11：配置持久化——写 DB（upsert）并同步内存，重启后仍生效；
    # 仅处理白名单键（vision/llm/text/embedding/资质归集模式），其余 body 字段忽略
    save_settings(body)
    # VW-05/VW-07: 不返回实际 base_url，仅返回是否已配置
    return {
        "vision_configured": bool(settings.vision_base_url),
        "vision_model": settings.vision_model,
        "vision_api_key_set": bool(settings.vision_api_key),
        "llm_configured": bool(settings.llm_base_url or settings.vision_base_url),
        "llm_model": settings.llm_model,
        "llm_api_key_set": bool(settings.llm_api_key or settings.vision_api_key),
        "text_model": settings.text_model,
        "embedding_configured": bool(settings.embedding_base_url),
        "embedding_model": settings.embedding_model,
        "embedding_api_key_set": bool(settings.embedding_api_key),
        "qualification_recheck_mode": getattr(settings, "qualification_recheck_mode", "ocr"),
        "qualification_vlm_fallback": getattr(settings, "qualification_vlm_fallback", False),
    }


@router.post("/settings/test")
def test_model_connection(body: dict, payload: dict = Depends(_auth_header)):
    """Test VLM, LLM or Embedding connectivity. body: {"type": "vlm"|"llm"|"embedding"}"""
    # 受限代管模式：厂商不可触发外部连接探测
    if payload.get("role") == "vendor" and not settings.vendor_full_access:
        raise HTTPException(status_code=403, detail="受限代管模式：厂商不可测试模型连接")
    import httpx

    test_type = body.get("type", "vlm")
    if test_type == "embedding":
        api_key = settings.embedding_api_key
        base_url = settings.embedding_base_url.rstrip("/")
        model = settings.embedding_model
        if not api_key or not base_url:
            return {"ok": False, "error": "Embedding API not configured"}
        try:
            resp = httpx.post(
                f"{base_url}/embeddings",
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": model, "input": "hello"},
                timeout=30,
            )
            if resp.status_code == 200:
                dim = len(resp.json()["data"][0]["embedding"])
                return {"ok": True, "model": model, "response": f"OK, vector dimension = {dim}"}
            else:
                return {"ok": False, "status": resp.status_code, "error": resp.text[:300]}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    elif test_type == "llm":
        api_key = settings.llm_api_key or settings.vision_api_key
        base_url = (settings.llm_base_url or settings.vision_base_url).rstrip("/")
        model = settings.llm_model or settings.text_model
        if not api_key or not base_url:
            return {"ok": False, "error": "LLM API not configured"}
        payload_req = {
            "model": model,
            "messages": [{"role": "user", "content": "Say hi"}],
            "max_tokens": 5,
        }
    else:
        api_key = settings.vision_api_key
        base_url = settings.vision_base_url.rstrip("/")
        model = settings.vision_model
        if not api_key or not base_url:
            return {"ok": False, "error": "VLM API not configured"}
        tiny_png = _make_test_png()
        payload_req = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "What color?"},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{tiny_png}"},
                        },
                    ],
                }
            ],
            "max_tokens": 5,
        }
    try:
        resp = httpx.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json=payload_req,
            timeout=30,
        )
        if resp.status_code == 200:
            content = resp.json()["choices"][0]["message"]["content"]
            return {"ok": True, "model": model, "response": content[:100]}
        else:
            return {"ok": False, "status": resp.status_code, "error": resp.text[:300]}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _make_test_png() -> str:
    """Generate a 100x100 red PNG as base64 for VLM testing."""
    import base64, struct, zlib

    width, height = 100, 100

    def make_chunk(chunk_type, data):
        c = chunk_type + data
        crc = struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)
        return struct.pack(">I", len(data)) + c + crc

    sig = b"\x89PNG\r\n\x1a\n"
    ihdr = make_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    raw = b""
    for _ in range(height):
        raw += b"\x00" + b"\xff\x00\x00" * width
    idat = make_chunk(b"IDAT", zlib.compress(raw))
    iend = make_chunk(b"IEND", b"")
    return base64.b64encode(sig + ihdr + idat + iend).decode()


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
            storage = (
                session.query(func.coalesce(func.sum(Document.size_bytes), 0))
                .filter(Document.tenant_id == t.id)
                .scalar()
            ) or 0
            last = (
                session.query(AuditLog)
                .filter(AuditLog.tenant_id == t.id)
                .order_by(AuditLog.created_at.desc())
                .first()
            )
            rows.append(
                {
                    "id": t.id,
                    "name": t.name,
                    "documents": docs,
                    "storage_bytes": storage,
                    "last_activity": last.created_at.isoformat() if last else None,
                }
            )
        return rows


@router.get("/vendor/mode")
def vendor_mode(payload: dict = Depends(_auth_header)):
    """厂商权限模式（前端据此切换「进入管理」vs「开通企业/查看目录」）。"""
    _vendor_or_403(payload)
    return {"vendor_full_access": settings.vendor_full_access}


@router.get("/vendor/enter")
def vendor_enter(tenant_id: int, payload: dict = Depends(_auth_header)):
    """厂商进入客户实例：签发该租户视角的 JWT（厂商常驻可见）。

    仅全权模式（settings.vendor_full_access=true）可用；受限代管模式
    （默认 false）下厂商不可进入实例全权操作，只能开通企业与查看文档目录。
    """
    _vendor_or_403(payload)
    if not settings.vendor_full_access:
        raise HTTPException(
            status_code=403,
            detail="受限代管模式：厂商不可进入客户实例全权操作"
            "（如需恢复请在 .env 设 DOCSPACE_VENDOR_FULL_ACCESS=true）",
        )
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
            calls = (
                session.query(func.coalesce(func.sum(UsageSample.mcp_calls), 0))
                .filter(UsageSample.tenant_id == t.id)
                .scalar()
            ) or 0
            storage = (
                session.query(func.coalesce(func.sum(Document.size_bytes), 0))
                .filter(Document.tenant_id == t.id)
                .scalar()
            ) or 0
            instances.append(
                {"tenant_id": t.id, "name": t.name, "mcp_calls": calls, "storage_bytes": storage}
            )
        return {"instances": instances}


# ---------- 受限代管模式（vendor_full_access=false，默认） ----------
# 厂商仅可：①新建企业（租户）并开通其初始超管；②查看企业文档目录（元数据，
# 无内容/下载/上传/详情）。客户域端点（/docs、/users 等）依赖 JWT tenant_id，
# 厂商未进入实例天然 403（见 _tenant_or_403），此处不再逐点收窄。


@router.post("/vendor/tenants")
def vendor_create_tenant(body: dict, payload: dict = Depends(_auth_header)):
    """新建企业（租户）并开通其初始超管（厂商唯一可创建的企业级账号；
    企业内下属账号由企业超管自行管理，厂商不可创建）。两种模式均可使用。"""
    _vendor_or_403(payload)
    name = (body.get("name") or "").strip()
    admin_username = (body.get("admin_username") or "").strip()
    admin_password = body.get("admin_password") or ""
    if not name:
        raise HTTPException(status_code=400, detail="企业名称不能为空")
    if not admin_username:
        raise HTTPException(status_code=400, detail="初始超管用户名不能为空")
    if not admin_password:
        raise HTTPException(status_code=400, detail="须设置初始超管密码")
    err = password_strength_error(admin_password)
    if err:
        raise HTTPException(status_code=400, detail=f"初始超管密码过弱：{err}")
    from docspace.audit import log

    with session_scope() as session:
        if session.query(Tenant).filter(Tenant.name == name).first():
            raise HTTPException(status_code=409, detail="企业名称已存在")
        if session.query(User).filter(User.username == admin_username).first():
            raise HTTPException(status_code=409, detail="用户名已存在")
        t = Tenant(name=name)
        session.add(t)
        session.flush()
        u = User(
            tenant_id=t.id,
            username=admin_username,
            role="admin",
            password_hash=hash_password(admin_password),
            status="active",
        )
        session.add(u)
        session.flush()
        log(
            session,
            t.id,
            payload.get("user_id"),
            "vendor_create_tenant",
            "tenant",
            t.id,
            detail=f"{name} / 初始超管 {admin_username}",
            result="ok",
        )
        tid, tname, uid, uname = t.id, t.name, u.id, u.username
        session.commit()
    return {"tenant_id": tid, "name": tname, "admin": {"id": uid, "username": uname}}


@router.get("/vendor/tenants/{tenant_id}/departments")
def vendor_list_departments(tenant_id: int, payload: dict = Depends(_auth_header)):
    """查看企业部门目录（仅元数据：部门名/共享/资质库标记）。"""
    _vendor_or_403(payload)
    with session_scope() as session:
        t = session.query(Tenant).filter(Tenant.id == tenant_id).first()
        if t is None:
            raise HTTPException(status_code=404, detail="租户不存在")
        rows = session.query(Department).filter(Department.tenant_id == tenant_id).all()
    return [
        {
            "id": d.id,
            "name": d.name,
            "is_shared": d.is_shared,
            "is_qualification": d.is_qualification,
        }
        for d in rows
    ]


@router.get("/vendor/tenants/{tenant_id}/docs")
def vendor_list_docs(
    tenant_id: int,
    dept: str | None = None,
    page: int | None = None,
    page_size: int = 50,
    payload: dict = Depends(_auth_header),
):
    """查看企业文档目录：仅元数据（部门/路径/原名/格式/大小/状态）。

    刻意不含：正文/预览（/view）、下载、图片资产与签名 URL、上传/删除——
    厂商只能“看到空间里有什么”，不能看详情、不能取走内容。
    """
    _vendor_or_403(payload)
    if page is not None and page < 1:
        raise HTTPException(status_code=400, detail="page 必须 ≥ 1")
    page_size = max(1, min(page_size, 200))
    with session_scope() as session:
        t = session.query(Tenant).filter(Tenant.id == tenant_id).first()
        if t is None:
            raise HTTPException(status_code=404, detail="租户不存在")
        q = session.query(Document).filter(Document.tenant_id == tenant_id)
        dept_name = {
            d.id: d.name
            for d in session.query(Department).filter(Department.tenant_id == tenant_id).all()
        }
        if dept:
            dep = (
                session.query(Department)
                .filter(Department.tenant_id == tenant_id, Department.name == dept)
                .first()
            )
            if dep is None:
                raise HTTPException(status_code=404, detail=f"部门不存在: {dept}")
            q = q.filter(Document.department_id == dep.id)
        total = q.count()
        if page is not None:
            q = q.order_by(Document.id.desc())  # 新文档在前
            q = q.offset((page - 1) * page_size).limit(page_size)
        items = [
            {
                "id": d.id,
                "path": d.path,
                "dept": dept_name.get(d.department_id, "?"),
                "original_name": d.original_name,
                "format": d.format,
                "size_bytes": d.size_bytes,
                "status": d.status,
                "updated_at": d.updated_at.isoformat(),
            }
            for d in q.all()
        ]
    if page is None:
        return items
    return {"items": items, "total": total, "page": page, "page_size": page_size}


# ---- 资质库（独立部门，权限零特例；admin/vendor/dept_admin 默认可见） ----


def _qual_dept_or_403(session, payload: dict) -> Department:
    """资质库部门；当前用户可见（可见集含资质库）否则 403。"""
    from docspace.qualifications import ensure_qualification_department

    tenant_id = _tenant_or_403(payload)
    dept = ensure_qualification_department(session, tenant_id)
    visible = _visible_dept_ids(session, payload)
    if visible is not None and dept.id not in visible:
        raise HTTPException(status_code=403, detail="无资质库访问权限")
    return dept


@router.get("/qualifications")
def list_qualifications_admin(
    page: int = 1,
    page_size: int = 10,
    category: str | None = None,
    domain: str | None = None,
    dept: str | None = None,
    keyword: str | None = None,
    payload: dict = Depends(_auth_header),
):
    """资质列表（分页 + 类别/领域/来源部门/关键词筛选）。"""
    from datetime import date

    from docspace.models import Qualification

    if page < 1:
        raise HTTPException(status_code=400, detail="page 必须 >= 1")
    page_size = max(1, min(page_size, 200))
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        _qual_dept_or_403(session, payload)
        q = session.query(Qualification).filter(
            Qualification.tenant_id == tenant_id, Qualification.status == "active"
        )
        if category:
            q = q.filter(Qualification.category == category)
        if domain:
            q = q.filter(Qualification.domain == domain)
        if keyword:
            q = q.filter(Qualification.name.like(f"%{keyword}%"))
        total = q.count()
        q = q.order_by(Qualification.id.desc())
        q = q.offset((page - 1) * page_size).limit(page_size)
        rows = q.all()
        # 来源信息（部门名/文档路径）+ 缩略图
        dept_name = {
            d.id: d.name
            for d in session.query(Department).filter(Department.tenant_id == tenant_id).all()
        }
        doc_info = {}
        from docspace.models import Document as _Doc

        for d in (
            session.query(_Doc).filter(_Doc.id.in_([r.document_id for r in rows] or [0])).all()
        ):
            doc_info[d.id] = {"path": d.path, "dept": dept_name.get(d.department_id, "?")}
        from docspace.models import DocumentAsset
        from docspace.services import sign_asset_url

        thumb = {}
        for row in rows:
            a = (
                session.query(DocumentAsset)
                .filter(
                    DocumentAsset.document_id == row.document_id,
                    DocumentAsset.index == (row.asset_index or 1),
                )
                .first()
            )
            if a is not None:
                thumb[(row.document_id, row.asset_index or 1)] = sign_asset_url(a)
        items = [
            {
                "id": r.id,
                "name": r.name,
                "category": r.category,
                "domain": r.domain,
                "org": r.org,
                "valid_until": r.valid_until.isoformat() if r.valid_until else None,
                "description": r.description,
                "details": r.details,
                "edited_fields": r.edited_fields,
                "source_type": r.source_type,
                "source": (
                    "手动上传"
                    if r.source_type == "manual"
                    else f"{doc_info.get(r.document_id, {}).get('dept', '?')}/"
                    f"{doc_info.get(r.document_id, {}).get('path', '?')}"
                ),
                "document_id": r.document_id,
                "thumb_url": thumb.get((r.document_id, r.asset_index or 1)),
                "expired": bool(r.valid_until and r.valid_until < date.today()),
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
        return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.post("/qualifications/parse")
async def parse_qualification_upload(
    file: UploadFile = File(...), payload: dict = Depends(_auth_header)
):
    """手动上传解析预填：图片 → OCR→LLM/VLM 兜底 → 预填字段（不落库）。

    支持 svg（矢量资质文件常用）：先按原尺寸转位图再识别（OCR/VLM 都不认 svg）。
    """
    from docspace import formats
    from docspace.qualifications import parse_image_qualification

    _tenant_or_403(payload)
    data = await _read_upload_limited(file)
    mime = file.content_type or "image/png"
    fmt = formats.of(file.filename or "")
    if fmt in formats.NEEDS_RASTER:
        from docspace.pipeline.vector import to_png

        png = to_png(fmt, data)
        if png is None:
            raise HTTPException(
                status_code=400, detail="矢量图解析失败（无法转换为图片），请改用 png/jpg 上传"
            )
        data, mime = png, "image/png"
    prefilled = parse_image_qualification(data, mime)
    return {"prefilled": prefilled}


@router.post("/qualifications")
async def create_qualification(
    file: UploadFile = File(...),
    name: str = Form(""),
    category: str = Form(""),
    domain: str = Form(""),
    org: str = Form(""),
    valid_until: str = Form(""),
    description: str = Form(""),
    details: str = Form(""),
    payload: dict = Depends(_auth_header),
):
    """手动上传资质：资质库部门下建图片文档（走上传管线）+ manual 资质记录。"""
    from docspace.qualifications import ensure_qualification_department
    from docspace.services import ingest_document

    tenant_id = _tenant_or_403(payload)
    data = await _read_upload_limited(file)
    fname = file.filename or "资质.png"
    if not name.strip():
        raise HTTPException(status_code=400, detail="名称不能为空")
    if category not in ("营业执照", "许可证", "认证证书", "其他"):
        raise HTTPException(status_code=400, detail="类别无效")
    with session_scope() as session:
        dept = _qual_dept_or_403(session, payload)
        try:
            doc = ingest_document(session, tenant_id, dept.id, fname, fname, data)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"上传失败: {e}")
        vd = None
        if valid_until.strip():
            from datetime import date

            try:
                vd = date.fromisoformat(valid_until.strip()[:10])
            except ValueError:
                raise HTTPException(status_code=400, detail="有效期格式应为 YYYY-MM-DD")
        from docspace.models import Qualification

        q = Qualification(
            tenant_id=tenant_id,
            department_id=dept.id,
            source_type="manual",
            document_id=doc.id,
            page=1,
            seq=1,
            asset_index=1,
            name=name.strip(),
            category=category,
            domain=domain.strip() or None,
            org=org.strip() or None,
            valid_until=vd,
            description=description.strip() or None,
            details=details.strip() or None,
        )
        session.add(q)
        session.commit()
        return {"id": q.id, "name": q.name, "category": q.category}


@router.put("/qualifications/{qid}")
def update_qualification(qid: int, body: dict, payload: dict = Depends(_auth_header)):
    """编辑资质字段（名称/类别/领域/机构/有效期/描述/详情）。
    被编辑过的字段写入 edited_fields 标记，重跑归集时不覆盖（人工编辑优先 M13）。"""
    import json

    from docspace.models import Qualification
    from docspace.qualifications import _parse_field_set, refresh_wiki_category_pages

    tenant_id = _tenant_or_403(payload)
    EDITABLE = {"name", "category", "domain", "org", "valid_until", "description", "details"}
    with session_scope() as session:
        _qual_dept_or_403(session, payload)
        q = (
            session.query(Qualification)
            .filter(Qualification.id == qid, Qualification.tenant_id == tenant_id)
            .first()
        )
        if q is None:
            raise HTTPException(status_code=404, detail="资质不存在")
        changed = set()
        for f in EDITABLE:
            if f not in body:
                continue
            v = body[f]
            if f == "category" and v not in ("营业执照", "许可证", "认证证书", "其他"):
                raise HTTPException(status_code=400, detail="类别无效")
            if f == "valid_until":
                if v:
                    from datetime import date

                    try:
                        v = date.fromisoformat(str(v)[:10])
                    except ValueError:
                        raise HTTPException(status_code=400, detail="有效期格式应为 YYYY-MM-DD")
                else:
                    v = None
            if f == "name" and not (v or "").strip():
                raise HTTPException(status_code=400, detail="名称不能为空")
            v = (v or "").strip() if isinstance(v, str) else v
            if getattr(q, f) != v:
                setattr(q, f, v)
                changed.add(f)
        if changed:
            edited = _parse_field_set(q)
            edited.update(changed)
            q.edited_fields = json.dumps(sorted(edited), ensure_ascii=False)
            session.commit()
            refresh_wiki_category_pages(session, tenant_id)
            session.commit()
            _logger.info("[qual] 资质 %s 字段被人工编辑: %s", qid, sorted(changed))
        return {"ok": True, "changed": sorted(changed)}


@router.delete("/qualifications/{qid}")
def delete_qualification(qid: int, payload: dict = Depends(_auth_header)):
    """软删资质（重跑不复活）。"""
    from docspace.models import Qualification

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        _qual_dept_or_403(session, payload)
        q = (
            session.query(Qualification)
            .filter(Qualification.id == qid, Qualification.tenant_id == tenant_id)
            .first()
        )
        if q is None:
            raise HTTPException(status_code=404, detail="资质不存在")
        q.status = "deleted"
        session.commit()
        from docspace.qualifications import refresh_wiki_category_pages

        refresh_wiki_category_pages(session, tenant_id)
        session.commit()
        return {"ok": True}


@router.post("/qualifications/batch-delete")
def batch_delete_qualifications(body: dict, payload: dict = Depends(_auth_header)):
    """批量软删资质。body: {"ids": [1, 2, 3]}"""
    from docspace.models import Qualification

    tenant_id = _tenant_or_403(payload)
    ids = body.get("ids", [])
    if not ids:
        raise HTTPException(status_code=400, detail="ids 不能为空")
    deleted = 0
    failed = 0
    with session_scope() as session:
        _qual_dept_or_403(session, payload)
        for qid in ids:
            q = (
                session.query(Qualification)
                .filter(Qualification.id == qid, Qualification.tenant_id == tenant_id)
                .first()
            )
            if q is None:
                failed += 1
                continue
            q.status = "deleted"
            deleted += 1
        session.commit()
        from docspace.qualifications import refresh_wiki_category_pages

        refresh_wiki_category_pages(session, tenant_id)
        session.commit()
        return {"deleted": deleted, "failed": failed}


@router.post("/qualifications/recollect")
def recollect_qualifications(body: dict, payload: dict = Depends(_auth_header)):
    """手动重跑归集（异步执行，立即返回待处理文档数；进度轮询 /qualifications/recollect/status）。

    归集判断依赖 LLM（OCR 内置，但逐页资质判断走 LLM）：启动前先检查 LLM
    可用性，不可用直接拒绝（400 + 原因），避免后台空跑产出空清单。
    """
    tenant_id = _tenant_or_403(payload)
    dept_name = (body.get("department") or "").strip() or None
    path = (body.get("path") or "").strip() or None
    with session_scope() as session:
        _qual_dept_or_403(session, payload)
        visible = _visible_dept_ids(session, payload)
    from docspace.qualifications import recollect_async
    from docspace.vision import check_llm

    llm = check_llm()
    if not llm["ok"]:
        raise HTTPException(status_code=400, detail=f"LLM 不可用，无法重新归集：{llm['error']}")
    total = recollect_async(tenant_id, visible, dept_name, path)
    if total < 0:
        raise HTTPException(status_code=409, detail="已有归集任务在运行中，请等待完成")
    return {"ok": True, "total": total, "message": f"已开始归集，共 {total} 个文档"}


@router.get("/qualifications/recollect/status")
def recollect_status(payload: dict = Depends(_auth_header)):
    """查询当前租户的归集进度。"""
    tenant_id = _tenant_or_403(payload)
    from docspace.qualifications import get_collect_status

    return get_collect_status(tenant_id)


@router.get("/qualifications/docs-tree")
def list_docs_tree(payload: dict = Depends(_auth_header)):
    """M17: 获取可见部门+文档树（供前端树形多选归集）。
    返回 [{id, name, children: [{id, name, path}]}]，排除资质库部门。"""
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        visible = _visible_dept_ids(session, payload)
        q = session.query(Department).filter(Department.tenant_id == tenant_id)
        if visible is not None:
            q = q.filter(Department.id.in_(visible))
        depts = [d for d in q.order_by(Department.id).all() if not d.is_qualification]
        tree = []
        for d in depts:
            docs = (
                session.query(Document)
                .filter(Document.department_id == d.id, Document.status == "ready")
                .order_by(Document.id)
                .all()
            )
            tree.append(
                {
                    "id": d.id,
                    "name": d.name,
                    "children": [{"id": doc.id, "name": doc.path} for doc in docs],
                }
            )
        return tree


@router.post("/qualifications/recollect-docs")
def recollect_selected_docs(body: dict, payload: dict = Depends(_auth_header)):
    """M17: 多选文档归集——对指定文档列表异步执行资质归集。
    body: {"doc_ids": [1, 2, 3]}"""
    tenant_id = _tenant_or_403(payload)
    doc_ids = body.get("doc_ids", [])
    if not doc_ids:
        raise HTTPException(status_code=400, detail="doc_ids 不能为空")
    with session_scope() as session:
        _qual_dept_or_403(session, payload)
    from docspace.qualifications import recollect_docs_async
    from docspace.vision import check_llm

    llm = check_llm()
    if not llm["ok"]:
        raise HTTPException(status_code=400, detail=f"LLM 不可用，无法归集：{llm['error']}")
    total = recollect_docs_async(tenant_id, doc_ids)
    if total < 0:
        raise HTTPException(status_code=409, detail="已有归集任务在运行中，请等待完成")
    return {"ok": True, "total": total, "message": f"已开始归集，共 {total} 个文档"}


@router.post("/qualifications/recollect/stop")
def stop_recollect(payload: dict = Depends(_auth_header)):
    """停止当前正在运行的归集任务（处理完当前文档后停止）。"""
    tenant_id = _tenant_or_403(payload)
    from docspace.qualifications import stop_recollect as _stop

    stopped = _stop(tenant_id)
    if stopped:
        return {"ok": True, "message": "已请求停止，将在当前文档处理完成后停止"}
    return {"ok": False, "message": "没有正在运行的归集任务"}


@router.get("/qualifications/members")
def list_qual_members(payload: dict = Depends(_auth_header)):
    """资质库部门成员（UserDepartment 授权）+ 全部候选用户（仅 admin/vendor 可管理）。"""
    from docspace.models import Qualification  # noqa: F401（确保表已建）
    from docspace.models import User as _User, UserDepartment as _UD

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        dept = _qual_dept_or_403(session, payload)
        member_ids = {
            ud.user_id for ud in session.query(_UD).filter(_UD.department_id == dept.id).all()
        }
        users = (
            session.query(_User)
            .filter(_User.tenant_id == tenant_id, _User.is_deleted.is_(False))
            .order_by(_User.username)
            .all()
        )
        items = [
            {"id": u.id, "username": u.username, "role": u.role, "is_member": u.id in member_ids}
            for u in users
        ]
        return {"dept_id": dept.id, "members": items}


@router.post("/qualifications/members")
def add_qual_member(body: dict, payload: dict = Depends(_auth_header)):
    if payload.get("role") not in ("admin", "vendor_admin"):
        raise HTTPException(status_code=403, detail="仅超管/厂商可管理资质库成员")
    from docspace.models import User as _User, UserDepartment as _UD

    uid = body.get("user_id")
    if not uid:
        raise HTTPException(status_code=400, detail="user_id 必填")
    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        dept = _qual_dept_or_403(session, payload)
        u = (
            session.query(_User)
            .filter(_User.id == uid, _User.tenant_id == tenant_id, _User.is_deleted.is_(False))
            .first()
        )
        if u is None:
            raise HTTPException(status_code=404, detail="用户不存在")
        if not session.query(_UD).filter(_UD.user_id == uid, _UD.department_id == dept.id).first():
            session.add(_UD(user_id=uid, department_id=dept.id))
            session.commit()
        return {"ok": True, "username": u.username}


@router.delete("/qualifications/members/{uid}")
def remove_qual_member(uid: int, payload: dict = Depends(_auth_header)):
    if payload.get("role") not in ("admin", "vendor_admin"):
        raise HTTPException(status_code=403, detail="仅超管/厂商可管理资质库成员")
    from docspace.models import UserDepartment as _UD

    tenant_id = _tenant_or_403(payload)
    with session_scope() as session:
        dept = _qual_dept_or_403(session, payload)
        session.query(_UD).filter(_UD.user_id == uid, _UD.department_id == dept.id).delete()
        session.commit()
        return {"ok": True}
