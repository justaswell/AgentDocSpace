"""资质库域逻辑：判断链路（LLM 主链路 + VLM 兜底）、归集同步、后台队列、wiki 索引。

依赖方向：qualifications → vision/services/models（单向）；services 不依赖本模块。
"""
from docspace.models import Department, Document, DocumentAsset

import logging

_logger = logging.getLogger("docspace.qualification")


QUAL_CATEGORIES = ("营业执照", "许可证", "认证证书", "其他")


def _page_assets(session, doc: Document, page: int) -> list[tuple[int, bytes, str]]:
    """返回某页所有 asset 图片 [(index, image_bytes, mime)]，按 size 降序；无 asset 返回 []。"""
    from docspace.storage import get_storage

    assets = (session.query(DocumentAsset)
              .filter(DocumentAsset.document_id == doc.id,
                      DocumentAsset.page == page)
              .order_by(DocumentAsset.size_bytes.desc()).all())
    result = []
    for a in assets:
        try:
            raw = get_storage().get(doc.tenant_id,
                                    f"assets/{doc.id}/{a.index:04d}.{a.format}")
            result.append((a.index, raw, a.mime))
        except Exception as e:
            _logger.warning("[页图] doc=%s asset=%s 读取失败，跳过: %s", doc.id, a.index, e)
    return result


def _page_judge_image(session, doc: Document, page: int) -> tuple[bytes, str] | None:
    """判断用图片字节（兼容旧调用）：取该页 size 最大 asset；无 asset 则 pdftoppm 渲染页图。"""
    assets = _page_assets(session, doc, page)
    if assets:
        # (index, bytes, mime) -> (bytes, mime)
        return (assets[0][1], assets[0][2])
    from docspace.vision import _page_image_bytes
    try:
        return _page_image_bytes(doc, page)
    except Exception as e:
        _logger.warning("[页图渲染] doc=%s page=%s 渲染失败: %s", doc.id, page, e)
        return None


def judge_page(session, doc: Document, page: int, text: str) -> list[dict]:
    """单页资质判断（增强版）：逐 asset 图片独立判断，精确绑定 asset_index。

    流程：
    1. 页面文字 → LLM 判断（主链路），得到候选资质条目列表
    2. 若该页只有 0~1 个 asset → 旧逻辑兼容（asset_index 取唯一/最大）
    3. 若该页有多个 asset → 按 qualification_recheck_mode 逐图复核：
       - "ocr"（默认）: 逐图 OCR → LLM 判断，每张图独立出资质条目，asset_index 精确绑定
       - "vlm": 逐图直接 VLM 判断（准确但费钱）
       - "off": 旧逻辑，取最大 asset 共用
    4. 无 asset 的页走 pdftoppm 渲染 → VLM 兜底
    返回条目数组，每条额外带 _asset_index 字段供 sync 使用。
    """
    from docspace.config import settings
    from docspace.vision import judge_qualification, judge_qualification_text

    mode = getattr(settings, "qualification_recheck_mode", "ocr")
    vlm_fallback = getattr(settings, "qualification_vlm_fallback", False)
    assets = _page_assets(session, doc, page)

    _logger.info("[judge_page] doc=%s page=%s: 开始判断 | text长度=%d | asset数=%d | mode=%s | vlm_fallback=%s",
                 doc.id, page, len(text), len(assets), mode, vlm_fallback)

    # --- Step 1: page-level text LLM ---
    entries: list[dict] = []
    llm_failed = False
    if text.strip():
        try:
            entries = judge_qualification_text(session, doc.tenant_id, doc.id, page, text)
        except Exception as e:
            llm_failed = True
            _logger.warning("[judge_page] doc=%s page=%s: 页面文字LLM判断异常 → llm_failed=True: %s",
                            doc.id, page, e)
    else:
        _logger.debug("[judge_page] doc=%s page=%s: 页面文字为空，跳过LLM文本判断", doc.id, page)

    # --- No assets or single asset: legacy path ---
    if len(assets) <= 1:
        _logger.debug("[judge_page] doc=%s page=%s: 进入单图/无图分支 (assets=%d)", doc.id, page, len(assets))
        if vlm_fallback and (not text.strip() or llm_failed or not entries or \
                any(e.get("confidence") == "low" for e in entries)):
            reason = ("文字为空" if not text.strip()
                      else "LLM失败" if llm_failed
                      else "LLM无结果" if not entries
                      else "存在low置信度条目")
            _logger.info("[judge_page] doc=%s page=%s: 触发VLM兜底 (原因=%s)", doc.id, page, reason)
            img = _page_judge_image(session, doc, page)
            if img is not None:
                try:
                    entries = judge_qualification(session, doc.tenant_id, doc.id,
                                                  page, img[0], img[1],
                                                  asset_index=assets[0][0] if assets else None)
                except Exception as e:
                    _logger.warning("[judge_page] doc=%s page=%s: VLM兜底调用异常 → 返回[]: %s",
                                   doc.id, page, e)
                    entries = []
            else:
                _logger.debug("[judge_page] doc=%s page=%s: VLM兜底无可用图片 → 返回[]", doc.id, page)
        else:
            if not vlm_fallback:
                _logger.debug("[judge_page] doc=%s page=%s: vlm_fallback=False，不走VLM兜底", doc.id, page)
        # bind asset_index
        ai = assets[0][0] if assets else None
        for e in entries:
            e["_asset_index"] = ai
        _logger.info("[judge_page] doc=%s page=%s: 单图分支完成，返回%d条", doc.id, page, len(entries))
        return entries

    # --- Multiple assets: per-image recheck ---
    if mode == "off":
        _logger.debug("[judge_page] doc=%s page=%s: mode=off，取最大asset共用", doc.id, page)
        # legacy: pick largest, all entries share it
        ai = assets[0][0]  # largest by size (already sorted desc)
        for e in entries:
            e["_asset_index"] = ai
        return entries

    _logger.debug("[judge_page] doc=%s page=%s: 进入多图逐图复核分支 (mode=%s, assets=%d)",
                 doc.id, page, mode, len(assets))
    # mode == "ocr" or "vlm": judge each asset image independently
    per_image_entries: list[dict] = []
    for idx, img_bytes, mime in assets:
        img_entries: list[dict] = []
        if mode == "ocr":
            # per-image OCR -> LLM text judgment
            ocr_text_str = ""
            try:
                from docspace.ocr import ocr_text as _ocr
                ocr_text_str = _ocr(img_bytes) or ""
            except Exception as e:
                _logger.warning("[judge_page] doc=%s page=%s asset=%s: OCR异常 → ocr_text=空: %s",
                               doc.id, page, idx, e)
                ocr_text_str = ""
            if ocr_text_str.strip():
                try:
                    img_entries = judge_qualification_text(
                        session, doc.tenant_id, doc.id, page, ocr_text_str)
                except Exception as e:
                    _logger.warning("[judge_page] doc=%s page=%s asset=%s: OCR文本LLM判断异常 → []: %s",
                                   doc.id, page, idx, e)
                    img_entries = []
            else:
                _logger.debug("[judge_page] doc=%s page=%s asset=%s: OCR结果为空", doc.id, page, idx)
            # OCR empty or no result -> VLM fallback (only if enabled)
            if vlm_fallback and (not ocr_text_str.strip() or not img_entries):
                reason = "OCR空" if not ocr_text_str.strip() else "LLM无结果"
                _logger.info("[judge_page] doc=%s page=%s asset=%s: 触发VLM兜底 (原因=%s)",
                             doc.id, page, idx, reason)
                try:
                    img_entries = judge_qualification(
                        session, doc.tenant_id, doc.id, page, img_bytes, mime,
                        asset_index=idx)
                except Exception as e:
                    _logger.warning("[judge_page] doc=%s page=%s asset=%s: VLM兜底异常 → []: %s",
                                   doc.id, page, idx, e)
                    img_entries = []
            elif not vlm_fallback and (not ocr_text_str.strip() or not img_entries):
                _logger.debug("[judge_page] doc=%s page=%s asset=%s: vlm_fallback=False，不走VLM兜底",
                              doc.id, page, idx)
        elif mode == "vlm" and vlm_fallback:
            # direct VLM judgment per image (only if VLM fallback enabled)
            _logger.debug("[judge_page] doc=%s page=%s asset=%s: mode=vlm直接VLM判断", doc.id, page, idx)
            try:
                img_entries = judge_qualification(
                    session, doc.tenant_id, doc.id, page, img_bytes, mime,
                    asset_index=idx)
            except Exception as e:
                _logger.warning("[judge_page] doc=%s page=%s asset=%s: VLM判断异常 → []: %s",
                               doc.id, page, idx, e)
                img_entries = []
        elif mode == "vlm" and not vlm_fallback:
            _logger.debug("[judge_page] doc=%s page=%s asset=%s: mode=vlm但vlm_fallback=False → 跳过",
                          doc.id, page, idx)
        # bind asset_index to each entry from this image
        for e in img_entries:
            e["_asset_index"] = idx
        per_image_entries.extend(img_entries)

    # If per-image recheck found nothing, fall back to page-level entries
    if per_image_entries:
        _logger.info("[judge_page] doc=%s page=%s: 多图复核完成，返回%d条", doc.id, page, len(per_image_entries))
        return per_image_entries
    # fallback: use page-level LLM entries with largest asset
    _logger.info("[judge_page] doc=%s page=%s: 多图复核无结果，回退到页面级LLM结果%d条", doc.id, page, len(entries))
    ai = assets[0][0]
    for e in entries:
        e["_asset_index"] = ai
    return entries


def parse_image_qualification(image_bytes: bytes, mime: str) -> dict:
    """手动上传预填：OCR → LLM 判断；OCR 无文字/结果空 → VLM 兜底。取首条，无则空 dict。"""
    from docspace.ocr import ocr_text
    from docspace.vision import judge_qualification, judge_qualification_text

    text = ""
    try:
        text = ocr_text(image_bytes) or ""
    except Exception as e:
        _logger.warning("[预填] OCR失败: %s", e, exc_info=True)
        text = ""
    entries: list[dict] = []
    if text.strip():
        try:
            entries = judge_qualification_text(None, 0, 0, 0, text)
        except Exception as e:
            _logger.warning("[预填] LLM文本判断失败: %s", e, exc_info=True)
            entries = []
    if not entries:
        from docspace.config import settings as _cfg
        if getattr(_cfg, "qualification_vlm_fallback", False):
            try:
                entries = judge_qualification(None, 0, 0, 0, image_bytes, mime)
            except Exception as e:
                _logger.warning("[预填] VLM判断失败: %s", e, exc_info=True)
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

    规则：同键 active 记录更新机器字段；同键 deleted 记录不复活（collect 类型，
    人工删除尊重）；未命中键的 active collect 记录置 deleted；manual 记录不触碰。
    资质库部门文档（手动上传资质）跳过（避免二次归集冲突）。"""
    if doc.department_id is not None:
        dept = session.query(Department).filter(Department.id == doc.department_id).first()
        if dept is not None and dept.is_qualification:
            _logger.debug("[sync] doc=%s: 跳过资质库部门文档", doc.id)
            return {"added": 0, "updated": 0, "deactivated": 0}
    _logger.info("[sync] doc=%s (%s): 开始归集", doc.id, doc.path)
    qual_dept = ensure_qualification_department(session, doc.tenant_id)
    pages = _doc_pages_text(session, doc)
    _logger.debug("[sync] doc=%s: 共 %d 页待判断", doc.id, len(pages))
    _assets = (session.query(DocumentAsset)
                  .filter(DocumentAsset.document_id == doc.id).all())
    asset_page = {}
    for _a in _assets:
        _cur = asset_page.get(_a.page)
        if _cur is None or _a.size_bytes > _cur[1]:
            asset_page[_a.page] = (_a.index, _a.size_bytes)
    asset_page = {p: idx for p, (idx, _) in asset_page.items()}
    new_entries: list[tuple[int, int, dict]] = []
    for page, text in pages:
        page_entries = judge_page(session, doc, page, text)
        for i, e in enumerate(page_entries):
            new_entries.append((page, i, e))
    _logger.info("[sync] doc=%s: 判断完成，共 %d 条候选资质条目", doc.id, len(new_entries))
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
        asset_idx = e.get("_asset_index") or asset_page.get(page)
        if key in by_key:
            r = by_key[key]
            if r.status == "deleted":
                continue  # 人工删除不复活（collect 类型）
            r.name, r.category, r.domain, r.org, r.valid_until = \
                name, category, domain, org, valid
            r.asset_index = asset_idx
            r.status = "active"
            updated += 1
        else:
            session.add(Qualification(
                tenant_id=doc.tenant_id, department_id=qual_dept.id,
                source_type="collect", document_id=doc.id, page=page, seq=seq,
                asset_index=asset_idx, name=name, category=category,
                domain=domain, org=org, valid_until=valid))
            added += 1
    for key, r in by_key.items():
        if r.source_type == "collect" and r.status == "active" and key not in new_keys:
            r.status = "deleted"
            deactivated += 1
    _logger.info("[sync] doc=%s: 归集完成 → 新增%d 更新%d 停用%d",
                 doc.id, added, updated, deactivated)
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
            _logger.debug("[queue] doc=%s: 跳过（不存在或状态非ready, status=%s）",
                          document_id, doc.status if doc else "不存在")
            return
        sync_qualifications(session, doc)
        session.commit()
        refresh_wiki_category_pages(session, doc.tenant_id)
        session.commit()


def _qual_worker_loop() -> None:
    while True:
        doc_id = _qual_queue.get()
        try:
            _process_qual_queue_item(doc_id)
        except Exception:
            _logger.exception("资质自动归集失败 doc=%s", doc_id)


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
    # key by (document_id, index) to avoid cross-document index collision
    assets = {(a.document_id, a.index): a for a in session.query(DocumentAsset).filter(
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
        asset = assets.get((r.document_id, r.asset_index)) if r.asset_index else None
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


# ---- Async recollect with progress tracking ----

import threading as _threading

_collect_progress: dict[int, dict] = {}
_collect_lock = _threading.Lock()


def get_collect_status(tenant_id: int) -> dict:
    with _collect_lock:
        p = _collect_progress.get(tenant_id)
        if p is None:
            return {"running": False, "total": 0, "done": 0, "current": ""}
        return dict(p)


def stop_recollect(tenant_id: int) -> bool:
    """Request the recollect worker to stop after current document.
    Returns True if a running task was found and stop was requested."""
    with _collect_lock:
        p = _collect_progress.get(tenant_id)
        if p and p.get("running"):
            p["_stop"] = True
            return True
        return False


def recollect_async(tenant_id: int, visible: set[int] | None,
                    dept_name: str | None, path: str | None) -> int:
    """Launch async recollect. Returns total doc count, or -1 if already running."""
    with _collect_lock:
        if tenant_id in _collect_progress and _collect_progress[tenant_id].get("running"):
            return -1

    from docspace.db import session_scope
    from docspace.models import Department as _Dept

    with session_scope() as session:
        q = session.query(Document).filter(
            Document.tenant_id == tenant_id,
            Document.status == "ready")
        if visible is not None:
            q = q.filter(Document.department_id.in_(visible))
        if dept_name is not None:
            dept_ids = {d.id for d in session.query(_Dept).filter(
                _Dept.tenant_id == tenant_id, _Dept.name == dept_name).all()}
            q = q.filter(Document.department_id.in_(dept_ids or [0]))
        if path is not None:
            q = q.filter(Document.path == path)
        docs = q.all()
        doc_ids = [d.id for d in docs]

    with _collect_lock:
        _collect_progress[tenant_id] = {
            "running": True, "total": len(doc_ids), "done": 0,
            "current": ""
        }

    t = _threading.Thread(target=_recollect_worker, args=(tenant_id, doc_ids), daemon=True)
    t.start()
    return len(doc_ids)


def _recollect_worker(tenant_id: int, doc_ids: list[int]):
    from docspace.db import session_scope

    _logger.info("[recollect] tenant=%s: 开始重跑归集，共 %d 个文档", tenant_id, len(doc_ids))
    for i, did in enumerate(doc_ids):
        with _collect_lock:
            if _collect_progress.get(tenant_id, {}).get("_stop"):
                _logger.info("[recollect] tenant=%s: 收到停止信号，中断处理", tenant_id)
                break
            _collect_progress[tenant_id]["current"] = f"doc_id={did}"
        try:
            with session_scope() as session:
                doc = session.query(Document).filter(Document.id == did).first()
                if doc is not None:
                    _logger.info("[recollect] 进度 %d/%d: doc=%s (%s)", i + 1, len(doc_ids), did, doc.path)
                    sync_qualifications(session, doc)
                    session.commit()
                else:
                    _logger.debug("[recollect] doc=%s: 文档不存在，跳过", did)
        except Exception as e:
            _logger.error("[recollect] doc_id=%s 归集失败: %s", did, e, exc_info=True)
        finally:
            with _collect_lock:
                p = _collect_progress.get(tenant_id)
                if p:
                    p["done"] = i + 1
                    p["current"] = ""

    # Refresh wiki after all docs processed
    try:
        with session_scope() as session:
            refresh_wiki_category_pages(session, tenant_id)
            session.commit()
            _logger.info("[recollect] tenant=%s: wiki索引页刷新完成", tenant_id)
    except Exception as e:
        _logger.error("[recollect] wiki刷新失败: %s", e, exc_info=True)

    with _collect_lock:
        p = _collect_progress.get(tenant_id)
        if p:
            p["running"] = False
            p["current"] = ""
            p.pop("_stop", None)
    _logger.info("[recollect] tenant=%s: 重跑归集完成", tenant_id)
