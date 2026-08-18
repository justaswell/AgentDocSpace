"""资质库域逻辑：判断链路（LLM 主链路 + VLM 兜底）、归集同步、后台队列、wiki 索引。

依赖方向：qualifications → vision/services/models（单向）；services 不依赖本模块。
"""
from docspace.models import Department, Document, DocumentAsset


QUAL_CATEGORIES = ("营业执照", "许可证", "认证证书", "其他")


def _page_judge_image(session, doc: Document, page: int) -> tuple[bytes, str] | None:
    """判断用图片字节：优先该页 DocumentAsset 原图；无资产则 pdftoppm 渲染页图（扫描 PDF）。"""
    from docspace.storage import get_storage

    asset = (session.query(DocumentAsset)
             .filter(DocumentAsset.document_id == doc.id,
                     DocumentAsset.page == page).first())
    if asset is not None:
        return (get_storage().get(doc.tenant_id,
                                  f"assets/{doc.id}/{asset.index:04d}.{asset.format}"),
                asset.mime)
    from docspace.vision import _page_image_bytes
    try:
        return _page_image_bytes(doc, page)  # 图片文档直读 / PDF pdftoppm
    except Exception:
        return None


def judge_page(session, doc: Document, page: int, text: str) -> list[dict]:
    """单页资质判断：OCR 文字 → 文本 LLM；文字为空/LLM 异常/结果全空或含低置信
    → VLM 兜底看图（结果整体替换）。返回条目数组（已过滤 is_qualification=True）。"""
    from docspace.vision import judge_qualification, judge_qualification_text

    entries: list[dict] = []
    llm_failed = False
    if text.strip():
        try:
            entries = judge_qualification_text(session, doc.tenant_id, doc.id, page, text)
        except Exception:
            llm_failed = True
    if not text.strip() or llm_failed or not entries or \
            any(e.get("confidence") == "low" for e in entries):
        img = _page_judge_image(session, doc, page)
        if img is not None:
            try:
                entries = judge_qualification(session, doc.tenant_id, doc.id,
                                              page, img[0], img[1])
            except Exception:
                entries = []
    return entries


def parse_image_qualification(image_bytes: bytes, mime: str) -> dict:
    """手动上传预填：OCR → LLM 判断；OCR 无文字/结果空 → VLM 兜底。取首条，无则空 dict。"""
    from docspace.ocr import ocr_text
    from docspace.vision import judge_qualification, judge_qualification_text

    text = ""
    try:
        text = ocr_text(image_bytes) or ""
    except Exception:
        text = ""
    entries: list[dict] = []
    if text.strip():
        try:
            entries = judge_qualification_text(None, 0, 0, 0, text)
        except Exception:
            entries = []
    if not entries:
        try:
            entries = judge_qualification(None, 0, 0, 0, image_bytes, mime)
        except Exception:
            entries = []
    if not entries:
        return {}
    e = entries[0]
    return {"name": e.get("name", ""), "category": e.get("category", ""),
            "domain": e.get("domain", ""), "org": e.get("org", ""),
            "valid_until": e.get("valid_until", "")}


import queue
import threading

from sqlalchemy.orm import Session

from docspace.db import session_scope
from docspace.models import Qualification, ReadableView
from docspace.services import _read_view_lines, _view_path


def ensure_qualification_department(session: Session, tenant_id: int) -> Department:
    """取（无则建）租户资质库部门。名称冲突兜底：已有同名部门则复用并标记。"""
    dept = (session.query(Department).filter(
        Department.tenant_id == tenant_id,
        Department.is_qualification.is_(True)).first())
    if dept is not None:
        return dept
    from sqlalchemy.exc import IntegrityError

    dept = Department(tenant_id=tenant_id, name="资质库",
                      is_shared=False, is_qualification=True)
    session.add(dept)
    try:
        session.flush()
    except IntegrityError:
        session.rollback()
        dept = (session.query(Department).filter(
            Department.tenant_id == tenant_id, Department.name == "资质库").first())
        if dept is None:
            raise
        dept.is_qualification = True
        session.flush()
    return dept


def _doc_pages_text(session: Session, doc: Document) -> list[tuple[int, str]]:
    """按 ReadableView 行范围读视图文件，返回 [(page, text)]。"""
    views = (session.query(ReadableView)
             .filter(ReadableView.document_id == doc.id)
             .order_by(ReadableView.page).all())
    if not views:
        return []
    vp = _view_path(doc.id)
    if not vp.exists():
        return []
    out = []
    for v in views:
        lines = _read_view_lines(vp, v.line_start, v.line_count)
        out.append((v.page, "\n".join(lines)))
    return out


def sync_qualifications(session: Session, doc: Document) -> dict:
    """单文档资质归集同步：逐页判断 → 以 (page, seq) 为键同步 qualifications。

    规则：同键 active 记录更新机器字段；同键 deleted 记录不复活（人工删除保值）；
    未命中键的 active collect 记录置 deleted；manual 记录不触碰。
    资质库部门文档（手动上传资质）跳过（避免二次归集冲突）。"""
    if doc.department_id is not None:
        dept = session.query(Department).filter(Department.id == doc.department_id).first()
        if dept is not None and dept.is_qualification:
            return {"added": 0, "updated": 0, "deactivated": 0}
    qual_dept = ensure_qualification_department(session, doc.tenant_id)
    pages = _doc_pages_text(session, doc)
    asset_page = {a.page: a.index for a in session.query(DocumentAsset)
                  .filter(DocumentAsset.document_id == doc.id).all()}
    new_entries: list[tuple[int, int, dict]] = []
    for page, text in pages:
        for i, e in enumerate(judge_page(session, doc, page, text)):
            new_entries.append((page, i, e))
    records = (session.query(Qualification)
               .filter(Qualification.document_id == doc.id).all())
    by_key = {(r.page, r.seq): r for r in records}
    added = updated = deactivated = 0
    new_keys = set()
    for page, seq, e in new_entries:
        key = (page, seq)
        new_keys.add(key)
        name = (e.get("name") or "").strip() or "资质"
        category = e.get("category") or "其他"
        if category not in QUAL_CATEGORIES:
            category = "其他"
        domain = (e.get("domain") or "").strip() or None
        org = (e.get("org") or "").strip() or None
        valid = _parse_date(e.get("valid_until"))
        if key in by_key:
            r = by_key[key]
            if r.status == "deleted":
                continue  # 人工删除不复活
            r.name, r.category, r.domain, r.org, r.valid_until = \
                name, category, domain, org, valid
            r.status = "active"
            updated += 1
        else:
            session.add(Qualification(
                tenant_id=doc.tenant_id, department_id=qual_dept.id,
                source_type="collect", document_id=doc.id, page=page, seq=seq,
                asset_index=asset_page.get(page), name=name, category=category,
                domain=domain, org=org, valid_until=valid))
            added += 1
    for key, r in by_key.items():
        if r.source_type == "collect" and r.status == "active" and key not in new_keys:
            r.status = "deleted"
            deactivated += 1
    return {"added": added, "updated": updated, "deactivated": deactivated}


def _parse_date(value) -> None | object:
    from datetime import date

    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return None


# ---- 后台自动归集队列（上传不阻塞：入队，worker 线程异步归集） ----
_qual_queue: queue.Queue = queue.Queue()


def enqueue_qualification_collect(document_id: int) -> None:
    _qual_queue.put(document_id)


def _process_qual_queue_item(document_id: int) -> None:
    with session_scope() as session:
        doc = session.query(Document).filter(Document.id == document_id).first()
        if doc is None or doc.status != "ready":
            return
        sync_qualifications(session, doc)
        session.commit()
        refresh_wiki_category_pages(session, doc.tenant_id)
        session.commit()


def _qual_worker_loop() -> None:
    import logging

    logger = logging.getLogger("docspace.qualifications")
    while True:
        doc_id = _qual_queue.get()
        try:
            _process_qual_queue_item(doc_id)
        except Exception:
            logger.exception("资质自动归集失败 doc=%s", doc_id)


def start_qual_worker() -> threading.Thread:
    t = threading.Thread(target=_qual_worker_loop, name="qual-worker",
                         daemon=True)
    t.start()
    return t


def refresh_wiki_category_pages(session: Session, tenant_id: int) -> None:
    """按类别重生成 `_wiki/资质库/{category}.md` 索引页（资质库部门下文档，
    正常部门权限；markdown 表格 + 图片位置标注，不塞会过期的签名 URL）。"""
    from docspace.services import _write_view

    qual_dept = ensure_qualification_department(session, tenant_id)
    rows = (session.query(Qualification).filter(
        Qualification.tenant_id == tenant_id,
        Qualification.department_id == qual_dept.id,
        Qualification.status == "active").all())
    by_cat: dict[str, list[Qualification]] = {}
    for r in rows:
        by_cat.setdefault(r.category, []).append(r)
    dept_name = {d.id: d.name for d in session.query(Department)
                 .filter(Department.tenant_id == tenant_id).all()}
    for cat, quals in by_cat.items():
        lines = [f"# {cat}", "", "| 名称 | 机构 | 有效期 | 来源 | 图片 |",
                 "|---|---|---|---|---|"]
        for r in sorted(quals, key=lambda x: x.id):
            src = "手动上传" if r.source_type == "manual" else None
            img = "—"
            if r.source_type == "collect":
                doc = session.query(Document).filter(Document.id == r.document_id).first()
                src = f"{dept_name.get(doc.department_id, '?')}/{doc.path}" if doc else "?"
                if r.asset_index:
                    img = f"{src} 内嵌图 #{r.asset_index}"
            else:
                img = "手动上传图片"
            lines.append(f"| {r.name} | {r.org or '—'} | "
                         f"{r.valid_until.isoformat() if r.valid_until else '—'} | "
                         f"{src} | {img} |")
        content = "\n".join(lines) + "\n"
        path = f"_wiki/资质库/{cat}.md"
        doc = (session.query(Document).filter(
            Document.department_id == qual_dept.id, Document.path == path).first())
        if doc is None:
            doc = Document(tenant_id=tenant_id, department_id=qual_dept.id,
                           path=path, original_name=path, format="md",
                           size_bytes=len(content.encode("utf-8")), status="pending")
            session.add(doc)
            session.flush()
        doc.size_bytes = len(content.encode("utf-8"))
        _write_view(session, doc, [(1, content)], "native_text", 1.0)
        doc.status = "ready"


def _qualification_access(session: Session, user) -> tuple[Department | None, bool]:
    """资质库部门 + 当前用户是否有权限（admin/vendor 全量；dept_admin 已并入；user 按分配）。"""
    dept = (session.query(Department).filter(
        Department.tenant_id == user.tenant_id,
        Department.is_qualification.is_(True)).first())
    if dept is None:
        return None, False
    if user.role in ("vendor", "admin", "dept_admin"):
        return dept, True
    return dept, bool(user.allowed_department_ids and dept.id in user.allowed_department_ids)


def list_qualifications(session: Session, user, category: str | None = None,
                        domain: str | None = None, department: str | None = None,
                        path: str | None = None) -> dict:
    """读库：资质库 active 记录（可按类别/领域/来源部门/文档路径过滤）。
    无权限 → 空清单 + note（温和降级）。"""
    from docspace.models import Document as _Doc
    from docspace.services import sign_asset_url

    dept, ok = _qualification_access(session, user)
    if not ok:
        return {"qualifications": [], "note": "无资质库访问权限"}
    q = (session.query(Qualification).filter(
        Qualification.tenant_id == user.tenant_id,
        Qualification.department_id == dept.id,
        Qualification.status == "active"))
    if category:
        q = q.filter(Qualification.category == category)
    if domain:
        q = q.filter(Qualification.domain == domain)
    rows = q.order_by(Qualification.id).all()
    # 来源文档信息 + 图片 URL
    doc_ids = {r.document_id for r in rows}
    docs = {d.id: d for d in session.query(_Doc).filter(_Doc.id.in_(doc_ids or [0])).all()}
    dept_name = {d.id: d.name for d in session.query(Department).all()}
    from docspace.models import DocumentAsset
    assets = {a.index: a for a in session.query(DocumentAsset).filter(
        DocumentAsset.document_id.in_(doc_ids or [0])).all()}
    quals = []
    for r in rows:
        d = docs.get(r.document_id)
        if d is None:
            continue
        if department is not None and dept_name.get(d.department_id) != department:
            continue
        if path is not None and d.path != path:
            continue
        src = f"{dept_name.get(d.department_id, '?')}/{d.path}"
        asset = assets.get(r.asset_index) if r.asset_index else None
        image = sign_asset_url(asset) if asset is not None else None
        quals.append({
            "name": r.name, "category": r.category, "domain": r.domain,
            "org": r.org, "valid_until": (r.valid_until.isoformat()
                                          if r.valid_until else None),
            "document": src, "asset_index": r.asset_index,
            "source_type": r.source_type, "source": src,
            "images": [image] if image else [],
        })
    return {"qualifications": quals, "note": None}


def refresh_qualifications(session: Session, user, department: str | None = None,
                           path: str | None = None) -> dict:
    """refresh=true：对可见部门（排除资质库）文档重跑归集同步，再返回清单。"""
    from docspace.services import _visible_departments

    depts = [d for d in _visible_departments(session, user) if not d.is_qualification]
    if department is not None:
        depts = [d for d in depts if d.name == department]
    count = 0
    for d in depts:
        q = session.query(Document).filter(
            Document.tenant_id == user.tenant_id, Document.department_id == d.id,
            Document.status == "ready")
        if path is not None:
            q = q.filter(Document.path == path)
        for doc in q.all():
            sync_qualifications(session, doc)
            count += 1
    session.commit()
    refresh_wiki_category_pages(session, user.tenant_id)
    session.commit()
    return list_qualifications(session, user, department=department, path=path)
