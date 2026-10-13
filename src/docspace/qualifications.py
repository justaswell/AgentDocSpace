"""资质库域逻辑：判断链路（LLM 主链路 + VLM 兜底）、归集同步、后台队列、wiki 索引。

依赖方向：qualifications → vision/services/models（单向）；services 不依赖本模块。
"""
from __future__ import annotations

from docspace import formats
from docspace.models import Department, Document, DocumentAsset

import logging
from datetime import UTC, datetime, timedelta

_logger = logging.getLogger("docspace.qualification")


QUAL_CATEGORIES = ("营业执照", "许可证", "认证证书", "其他")

# 小图片过滤阈值（字节）：< 5KB 的图片通常是 logo/水印/装饰图，
# OCR 识别出零星文字后易被 LLM 误判为资质，归集时过滤掉
_MIN_ASSET_BYTES = 5120

# 独立图片文档格式：图片本身就是文档内容，不应用 size 过滤
# （清单统一在 docspace/formats.py；含 svg 矢量文档）
_IMAGE_FORMATS = formats.IMAGE_DOC


def _is_standalone_image(doc: Document) -> bool:
    """是否为独立图片文档（图片本身就是文档内容，不是内嵌图）。"""
    return (doc.format or "").lower() in _IMAGE_FORMATS


def _page_assets(session, doc: Document, page: int) -> list[tuple[int, bytes, str]]:
    """返回某页所有 asset 图片 [(index, image_bytes, mime)]，按 size 降序；无 asset 返回 []。

    过滤 < 5KB 的小图片（logo/水印/装饰），避免 OCR 噪声导致误判。
    """
    from docspace.storage import get_storage

    query = (session.query(DocumentAsset)
              .filter(DocumentAsset.document_id == doc.id,
                      DocumentAsset.page == page))
    # 独立图片文档不过滤 size（图片本身就是文档内容）
    if not _is_standalone_image(doc):
        query = query.filter(DocumentAsset.size_bytes >= _MIN_ASSET_BYTES)
    assets = query.order_by(DocumentAsset.size_bytes.desc()).all()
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
    img = None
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
        # bind asset_index: VLM 兜底验证过的条目保留 asset_index，
        # 页级 LLM 结果未经图片验证，不绑图（asset_index=None），
        # 避免把无关图错绑为资质图片（方案1）
        if vlm_fallback and img is not None and entries:
            ai = assets[0][0] if assets else None
        else:
            ai = None
        for e in entries:
            e["_asset_index"] = ai
        _logger.info("[judge_page] doc=%s page=%s: 单图分支完成，返回%d条 (asset_index=%s)",
                     doc.id, page, len(entries), ai)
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
    # fallback: use page-level LLM entries, but do NOT bind to largest asset
    # （多图复核无结果说明每张图的 OCR 都没识别出资质文字，页面级 LLM 的结果
    # 可能来自页面正文而非图片，绑图会导致图片-内容错配）
    _logger.info("[judge_page] doc=%s page=%s: 多图复核无结果，回退到页面级LLM结果%d条（不绑图）", doc.id, page, len(entries))
    for e in entries:
        e["_asset_index"] = None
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
            "valid_until": e.get("valid_until", ""),
            "description": e.get("description", ""), "details": e.get("details", "")}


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
        _logger.warning("[sync] doc=%s: 视图文件不存在 (%s)，返回空页列表", doc.id, vp)
        return []
    out = []
    for v in views:
        lines = _read_view_lines(vp, v.line_start, v.line_count)
        out.append((v.page, "\n".join(lines)))
    return out


def _parse_field_set(r) -> set[str]:
    """解析 edited_fields JSON 数组为字段名集合（容错：解析失败返回空集）。"""
    if not getattr(r, "edited_fields", None):
        return set()
    import json
    try:
        v = json.loads(r.edited_fields)
        return {str(x) for x in v} if isinstance(v, list) else set()
    except Exception:
        return set()


def sync_qualifications(session: Session, doc: Document,
                        on_page_done: Callable | None = None,
                        should_stop: Callable[[], bool] | None = None) -> dict:
    """单文档资质归集同步：逐页判断 → 以 (name, category) 为业务键同步 qualifications。

    M16 修复：同步键从 (page, seq) 改为 (name, category)。LLM 每次归集返回的
    页码/条目数不稳定，旧键导致已归集资质被误标 deleted。改用业务键后，同名同
    类别的资质视为同一条，page/seq 降级为展示字段（归集时更新但不参与去重）。

    规则：同业务键 active 记录更新机器字段（含 page/seq）；同业务键 deleted 记录
    不复活（collect 类型，人工删除尊重）。M17: 归集只新增/更新，不删除（不
    再置 deleted）。manual 记录不触碰。人工编辑优先（M13）：edited_fields 中的
    字段在归集时跳过，不覆盖人工数据。资质库部门文档跳过（避免二次归集冲突）。

    M17: should_stop 回调用于页级停止检查，返回 True 时中断循环。"""
    if doc.department_id is not None:
        dept = session.query(Department).filter(Department.id == doc.department_id).first()
        if dept is not None and dept.is_qualification:
            _logger.debug("[sync] doc=%s: 跳过资质库部门文档", doc.id)
            return {"added": 0, "updated": 0}
    _logger.info("[sync] doc=%s (%s): 开始归集", doc.id, doc.path)
    qual_dept = ensure_qualification_department(session, doc.tenant_id)
    pages = _doc_pages_text(session, doc)
    _logger.debug("[sync] doc=%s: 共 %d 页待判断", doc.id, len(pages))
    _assets = (session.query(DocumentAsset)
                  .filter(DocumentAsset.document_id == doc.id).all())
    asset_page = {}
    asset_count_per_page: dict[int, int] = {}
    for _a in _assets:
        # 过滤小图片（logo/水印/装饰），不参与 asset_page fallback 绑定
        # 独立图片文档不过滤（图片本身就是文档内容）
        if not _is_standalone_image(doc) and _a.size_bytes < _MIN_ASSET_BYTES:
            continue
        _cur = asset_page.get(_a.page)
        if _cur is None or _a.size_bytes > _cur[1]:
            asset_page[_a.page] = (_a.index, _a.size_bytes)
        asset_count_per_page[_a.page] = asset_count_per_page.get(_a.page, 0) + 1
    asset_page = {p: idx for p, (idx, _) in asset_page.items()}
    new_entries: list[tuple[int, int, dict]] = []
    for page, text in pages:
        if should_stop and should_stop():
            _logger.info("[sync] doc=%s: stop signal received, breaking", doc.id)
            break
        page_entries = judge_page(session, doc, page, text)
        if on_page_done:
            on_page_done(page, 1)
        for i, e in enumerate(page_entries):
            new_entries.append((page, i, e))
    _logger.info("[sync] doc=%s: 判断完成，共 %d 条候选资质条目", doc.id, len(new_entries))
    records = (session.query(Qualification)
               .filter(Qualification.document_id == doc.id).all())
    # M16: 业务键 (name, category) 替代 (page, seq)
    by_key = {(r.name.strip(), r.category): r for r in records}
    # M16: page/seq 兜底索引（人工编辑 name 后业务键不匹配时用 page+seq 回找）
    by_ps = {(r.page, r.seq): r for r in records if r.page is not None}
    added = updated = 0
    matched_ids = set()  # M16: 用记录 ID 判断是否被本轮命中，替代 new_keys
    for page, seq, e in new_entries:
        name = (e.get("name") or "").strip() or "资质"
        category = e.get("category") or "其他"
        if category not in QUAL_CATEGORIES:
            category = "其他"
        key = (name, category)
        domain = (e.get("domain") or "").strip() or None
        org = (e.get("org") or "").strip() or None
        valid = _parse_date(e.get("valid_until"))
        description = (e.get("description") or "").strip() or None
        details = (e.get("details") or "").strip() or None
        asset_idx = e.get("_asset_index") or asset_page.get(page)
        r = by_key.get(key)
        # M16: 业务键不命中时用 page/seq 兜底（人工编辑 name 场景）
        if r is None:
            r = by_ps.get((page, seq))
        if r is not None:
            matched_ids.add(r.id)
            if r.status == "deleted":
                continue  # 人工删除不复活（collect 类型）
            # 机器提取字段集合（M13 人工编辑优先：跳过 edited_fields 中的字段）
            collect_fields = {
                "name": name, "category": category, "domain": domain,
                "org": org, "valid_until": valid, "description": description,
                "details": details,
            }
            edited = _parse_field_set(r)
            for f, v in collect_fields.items():
                if f not in edited:
                    setattr(r, f, v)
            # M16: page/seq 降级为展示字段，归集时更新
            r.page = page
            r.seq = seq
            r.asset_index = asset_idx
            r.status = "active"
            updated += 1
        else:
            new_q = Qualification(
                tenant_id=doc.tenant_id, department_id=qual_dept.id,
                source_type="collect", document_id=doc.id, page=page, seq=seq,
                asset_index=asset_idx, name=name, category=category,
                domain=domain, org=org, valid_until=valid, description=description,
                details=details)
            session.add(new_q)
            by_key[key] = new_q
            added += 1
    # M17: 归集只新增不删除——不再置 deleted
    _logger.info("[sync] doc=%s: 归集完成 → 新增%d 更新%d", doc.id, added, updated)
    return {"added": added, "updated": updated}


def _parse_date(value) -> None | object:
    from datetime import date

    if not value:
        return None
    try:
        d = date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return None
    # 过滤明显异常日期（早于 2000 年或距今超 30 年）
    from docspace.config import settings as _cfg
    today = date.today()
    if d.year < 2000 or d.year > today.year + 10:
        _logger.warning("[日期] 过滤异常 valid_until=%s（年份不在 2000-%d 范围）", d, today.year + 10)
        return None
    return d


# ---- M15: DB-persisted auto-collect queue (replaces in-memory queue.Queue) ----

import json as _json
import time as _time


def enqueue_qualification_collect(document_id: int) -> None:
    """M15: DB-persisted enqueue (multi-worker safe)."""
    from docspace.models import CollectTask
    with session_scope() as session:
        doc = session.query(Document).filter(Document.id == document_id).first()
        if doc is None:
            return
        session.add(CollectTask(
            tenant_id=doc.tenant_id, document_id=document_id,
            task_type="auto", status="pending"))
        session.commit()


def _process_qual_queue_item(document_id: int) -> None:
    """Process single doc auto-collect (worker thread or test sync call)."""
    with session_scope() as session:
        doc = session.query(Document).filter(Document.id == document_id).first()
        if doc is None or doc.status != "ready":
            _logger.debug("[queue] doc=%s: skip (not found or not ready, status=%s)",
                          document_id, doc.status if doc else "not found")
            return
        sync_qualifications(session, doc)
        session.commit()
        refresh_wiki_category_pages(session, doc.tenant_id)
        session.commit()


def _qual_worker_loop() -> None:
    """M15: poll DB for pending auto tasks (replaces queue.Queue.get())."""
    from docspace.models import CollectTask
    while True:
        try:
            with session_scope() as session:
                task = (session.query(CollectTask)
                        .filter(CollectTask.task_type == "auto",
                                CollectTask.status == "pending")
                        .order_by(CollectTask.id).first())
                if task is None:
                    session.rollback()
                    _time.sleep(1)
                    continue
                task.status = "running"
                session.commit()
                doc_id = task.document_id
                task_id = task.id
            try:
                _process_qual_queue_item(doc_id)
                with session_scope() as session:
                    t = session.get(CollectTask, task_id)
                    if t:
                        t.status = "done"
                    session.commit()
            except Exception:
                _logger.exception("auto collect failed doc=%s", doc_id)
                with session_scope() as session:
                    t = session.get(CollectTask, task_id)
                    if t:
                        t.status = "failed"
                    session.commit()
        except Exception:
            _logger.exception("[worker] qual worker loop error")
            _time.sleep(1)


def start_qual_worker() -> threading.Thread:
    t = threading.Thread(target=_qual_worker_loop, name="qual-worker",
                         daemon=True)
    t.start()
    return t


def refresh_wiki_category_pages(session: Session, tenant_id: int) -> None:
    """按类别重生成 `_wiki/资质库/{category}.md` 索引页（资质库部门下文档，
    正常部门权限；markdown 表格 + 图片位置标注，不塞会过期的签名 URL）。
    类别只增不减：已创建的类别页保留（active 资质清空后留空表说明）；
    已删除资质不出现；页面不显示有效期列——时效信息由 MCP
    list_qualifications 返回（含 valid_until）。"""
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
    # 类别只增不减：已存在的类别索引页保留（含 active 资质清空后的空类别）；
    # 仅渲染 active 资质（已删除的不出现）；页面不显示有效期列（时效信息
    # 由 MCP list_qualifications 返回 valid_until，供 agent 检索）。
    existing_cats = set()
    for wdoc in session.query(Document).filter(
            Document.department_id == qual_dept.id,
            Document.path.like("_wiki/资质库/%.md")).all():
        existing_cats.add(wdoc.path.rsplit("/", 1)[-1][:-3])
    for cat in sorted(set(by_cat) | existing_cats):
        quals = by_cat.get(cat, [])
        lines = [f"# {cat}", ""]
        if quals:
            lines += ["| 名称 | 机构 | 描述 | 来源 | 图片 |",
                      "|---|---|---|---|---|"]
            for r in sorted(quals, key=lambda x: x.id):
                src = "手动上传" if r.source_type == "manual" else None
                img = "—"
                if r.source_type == "collect":
                    doc = session.query(Document).filter(
                        Document.id == r.document_id).first()
                    src = f"{dept_name.get(doc.department_id, '?')}/{doc.path}" if doc else "?"
                    if r.asset_index:
                        img = f"{src} 内嵌图 #{r.asset_index}"
                else:
                    img = "手动上传图片"
                lines.append(f"| {r.name} | {r.org or '—'} | "
                             f"{r.description or '—'} | "
                             f"{src} | {img} |")
        else:
            lines.append("> 该类别当前无有效资质")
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
            "description": r.description,
            "details": r.details,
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

# ---- M15: Async recollect with DB-persisted progress tracking ----

_TASK_LEASE_SECONDS = 300
_TASK_HEARTBEAT_SECONDS = 15


def _utcnow() -> datetime:
    # MySQL/SQLite 的 DATETIME 列不带时区，心跳统一写 UTC。
    return datetime.now(UTC).replace(tzinfo=None)


def _fail_stale_tasks(session: Session, tenant_id: int | None = None) -> int:
    """只回收租约过期的手动任务；条件更新避免覆盖另一副本刚续写的心跳。"""
    from docspace.models import CollectTask

    now = _utcnow()
    q = session.query(CollectTask).filter(
        CollectTask.task_type == "recollect", CollectTask.status == "running",
        CollectTask.updated_at < now - timedelta(seconds=_TASK_LEASE_SECONDS))
    if tenant_id is not None:
        q = q.filter(CollectTask.tenant_id == tenant_id)
    return q.update({CollectTask.status: "failed",
                     CollectTask.current: "归集心跳超时，服务可能已中断，请重新触发",
                     CollectTask.updated_at: now}, synchronize_session=False)


def _renew_task_lease(session: Session, task_id: int, **updates) -> bool:
    """在当前事务续租并更新进度；旧线程不能写入已过期或已收尾的任务。"""
    from docspace.models import CollectTask

    now = _utcnow()
    return bool(session.query(CollectTask).filter(
        CollectTask.id == task_id, CollectTask.status == "running",
        CollectTask.updated_at >= now - timedelta(seconds=_TASK_LEASE_SECONDS)
    ).update({"updated_at": now, **updates}, synchronize_session=False))


def _heartbeat_recollect_task(task_id: int) -> bool:
    """续租仍有效的任务；已过期/收尾的任务不能被旧线程复活。"""
    with session_scope() as session:
        changed = _renew_task_lease(session, task_id)
        session.commit()
    return bool(changed)


def get_collect_status(tenant_id: int) -> dict:
    """Query latest recollect task progress (DB-persisted, multi-worker visible)."""
    from docspace.models import CollectTask
    with session_scope() as session:
        # 刚重启时未满租约的任务由进度轮询继续回收，无需再次重启服务。
        _fail_stale_tasks(session, tenant_id)
        session.commit()
        task = (session.query(CollectTask)
                .filter(CollectTask.tenant_id == tenant_id,
                        CollectTask.task_type == "recollect")
                .order_by(CollectTask.id.desc()).first())
        if task is None:
            return {"running": False, "total": 0, "done": 0, "current": "",
                    "total_images": 0, "done_images": 0}
        return {
            "running": task.status == "running",
            "total": task.total, "done": task.done,
            "current": task.current or "",
            "total_images": task.total_images, "done_images": task.done_images,
        }


def stop_recollect(tenant_id: int) -> bool:
    """Request stop for running recollect task (DB stop flag, multi-worker safe)."""
    from docspace.models import CollectTask
    with session_scope() as session:
        task = (session.query(CollectTask)
                .filter(CollectTask.tenant_id == tenant_id,
                        CollectTask.task_type == "recollect",
                        CollectTask.status == "running").first())
        if task:
            changed = _renew_task_lease(session, task.id, stop=True)
            session.commit()
            return changed
        return False


def _claim_recollect_task(session: Session, tenant_id: int, doc_ids: list[int],
                          total_pages: int) -> int | None:
    """原子占位：本租户无 running 归集任务时插入一行并返回 task_id，已有则返回 None。

    为什么必须加锁：原先「先查 running 再插入」的写法在云端会失效——部署脚本
    (deploy/entrypoint.sh) 用 `--workers 2` 起了两个进程，同一租户的两个请求可以
    同时通过检查，跑出两个并发全量归集，互相覆盖资质行与 wiki 页；用户在后台
    连点两次按钮也能触发同样的竞态。
    做法：先对本租户行加排它锁（SELECT ... FOR UPDATE）把「查 + 插」串行化。
    SQLite 测试只能验证顺序调用；生产并发互斥依赖 MySQL 行锁。
    """
    from docspace.models import CollectTask, Tenant

    session.query(Tenant).filter(Tenant.id == tenant_id).with_for_update().first()
    _fail_stale_tasks(session, tenant_id)
    existing = (session.query(CollectTask)
                .filter(CollectTask.tenant_id == tenant_id,
                        CollectTask.task_type == "recollect",
                        CollectTask.status == "running").with_for_update().first())
    if existing is not None:
        return None
    task = CollectTask(
        tenant_id=tenant_id, task_type="recollect", status="running",
        doc_ids=_json.dumps(doc_ids), total=len(doc_ids), done=0,
        total_images=total_pages, updated_at=_utcnow())
    session.add(task)
    session.flush()
    return task.id


def recover_stale_tasks() -> dict:
    """回收超过 5 分钟无心跳的手动任务，保留其他副本仍有效的任务。

    worker 每 15 秒独立续租，耗时模型调用不影响心跳。服务崩溃后最多等待
    一个租约周期；启动、查询进度、再次认领都会检查过期任务。auto 队列保持不变。
    """
    from docspace.models import CollectTask

    with session_scope() as session:
        stale_failed = _fail_stale_tasks(session)
        pending_left = (session.query(CollectTask)
                        .filter(CollectTask.status == "pending").count())
        session.commit()
    if stale_failed or pending_left:
        _logger.warning(
            "[任务恢复] 心跳超时的归集任务 %d 个已置 failed；仍在排队的 auto 任务 %d 个",
            stale_failed, pending_left)
    return {"failed": stale_failed, "pending": pending_left}


def recollect_async(tenant_id: int, visible: set[int] | None,
                    dept_name: str | None, path: str | None) -> int:
    """Start async recollect. Returns doc count, or -1 if already running.
    M15: DB CollectTask for multi-worker safety（互斥见 _claim_recollect_task）。"""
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
        total_pages = (session.query(ReadableView)
                       .filter(ReadableView.document_id.in_(doc_ids or [0])).count()
                       if doc_ids else 0)
        task_id = _claim_recollect_task(session, tenant_id, doc_ids, total_pages)
        if task_id is None:
            session.rollback()
            return -1
        session.commit()
    t = threading.Thread(target=_recollect_worker_guarded,
                         args=(task_id, tenant_id, doc_ids), daemon=True)
    t.start()
    return len(doc_ids)


def recollect_docs_async(tenant_id: int, doc_ids: list[int]) -> int:
    """M17: 多选文档异步归集。返回文档数，已有任务运行中返回 -1。"""
    with session_scope() as session:
        # 页级进度：total_images 语义为总页数（按 ReadableView 页记录统计）
        total_images = (session.query(ReadableView)
                        .filter(ReadableView.document_id.in_(doc_ids or [0])).count()
                        if doc_ids else 0)
        task_id = _claim_recollect_task(session, tenant_id, doc_ids, total_images)
        if task_id is None:
            session.rollback()
            return -1
        session.commit()
    t = threading.Thread(target=_recollect_worker_guarded,
                         args=(task_id, tenant_id, doc_ids), daemon=True)
    t.start()
    return len(doc_ids)


def _recollect_worker_guarded(task_id: int, tenant_id: int, doc_ids: list[int]) -> None:
    """线程入口包装：无论怎么崩，都要把任务置为终态。

    _recollect_worker 内部已按文档隔离异常，但 DB 抖动等意外仍可能让线程带着
    running 状态消失——那正是「云端归集卡住」的成因，所以这里兜一层：异常 → failed
    + 原因（进程级崩溃则由下次启动 recover_stale_tasks 收尾）。
    """
    from docspace.models import CollectTask

    heartbeat_stop = threading.Event()

    def heartbeat_loop():
        while not heartbeat_stop.wait(_TASK_HEARTBEAT_SECONDS):
            try:
                if not _heartbeat_recollect_task(task_id):
                    return
            except Exception:
                _logger.warning("[recollect] task=%s 心跳失败", task_id, exc_info=True)

    heartbeat = None
    try:
        if not _heartbeat_recollect_task(task_id):
            recover_stale_tasks()
            return
        heartbeat = threading.Thread(target=heartbeat_loop,
                                     name=f"recollect-heartbeat-{task_id}", daemon=True)
        heartbeat.start()
        _recollect_worker(task_id, tenant_id, doc_ids)
    except Exception as e:
        _logger.error("[recollect] tenant=%s worker 异常退出: %s", tenant_id, e, exc_info=True)
        try:
            with session_scope() as session:
                t = session.get(CollectTask, task_id)
                if t is not None and t.status == "running":
                    t.status = "failed"
                    t.current = f"归集异常中断：{e}"[:200]
                session.commit()
        except Exception:
            _logger.error("[recollect] 标记 failed 亦失败（留待下次启动恢复）", exc_info=True)
    finally:
        heartbeat_stop.set()
        if heartbeat is not None and heartbeat.ident is not None:
            heartbeat.join(timeout=1)


def _recollect_worker(task_id: int, tenant_id: int, doc_ids: list[int]):
    """Recollect worker: per-doc sync, DB progress update + stop signal check.

    M17: progress refined to page level -- on_page_done callback accumulates
    processed page count, flushed to DB every 3s to reduce write frequency.
    """
    from docspace.models import CollectTask
    _logger.info("[recollect] tenant=%s: start, %d docs", tenant_id, len(doc_ids))
    done_pages_accum = 0
    last_flush_time = _time.time()
    current_doc_name = ""

    def should_stop():
        with session_scope() as s:
            t = s.get(CollectTask, task_id)
            return t is None or t.status != "running" or t.stop

    def on_page_done(page: int, asset_count: int):
        nonlocal done_pages_accum, last_flush_time
        done_pages_accum += 1  # 页级进度：每处理一页 +1
        now = _time.time()
        if now - last_flush_time >= 3:
            with session_scope() as s:
                _renew_task_lease(s, task_id, done_images=done_pages_accum,
                                 current=f"{current_doc_name} p.{page}")
                s.commit()
            last_flush_time = now

    for i, did in enumerate(doc_ids):
        with session_scope() as session:
            task = session.get(CollectTask, task_id)
            if task is None or task.status != "running":
                return
            if task and task.stop:
                _logger.info("[recollect] tenant=%s: stop signal received", tenant_id)
                _renew_task_lease(session, task_id, status="stopped")
                session.commit()
                return
        try:
            with session_scope() as session:
                doc = session.query(Document).filter(Document.id == did).first()
                if doc is not None:
                    current_doc_name = doc.path
                    _logger.info("[recollect] progress %d/%d: doc=%s (%s)",
                                 i + 1, len(doc_ids), did, doc.path)
                    # update current to doc name for better UX
                    with session_scope() as s2:
                        if not _renew_task_lease(s2, task_id, current=doc.path):
                            return
                        s2.commit()
                    sync_qualifications(session, doc, on_page_done=on_page_done,
                                         should_stop=should_stop)
                    if not _renew_task_lease(session, task_id):
                        session.rollback()
                        return
                    session.commit()
                else:
                    _logger.debug("[recollect] doc=%s: not found, skip", did)
        except Exception as e:
            _logger.error("[recollect] doc_id=%s failed: %s", did, e, exc_info=True)
        finally:
            with session_scope() as session:
                _renew_task_lease(session, task_id, done=i + 1,
                                 done_images=done_pages_accum, current="")
                session.commit()
    if not _heartbeat_recollect_task(task_id):
        return
    try:
        with session_scope() as session:
            refresh_wiki_category_pages(session, tenant_id)
            if not _renew_task_lease(session, task_id):
                session.rollback()
                return
            session.commit()
            _logger.info("[recollect] tenant=%s: wiki refresh done", tenant_id)
    except Exception as e:
        _logger.error("[recollect] wiki refresh failed: %s", e, exc_info=True)
    with session_scope() as session:
        task = session.get(CollectTask, task_id)
        if task and task.status == "running":
            _renew_task_lease(session, task_id,
                             status="stopped" if task.stop else "done", current="")
            session.commit()
    _logger.info("[recollect] tenant=%s: done", tenant_id)
