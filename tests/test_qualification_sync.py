"""Task 5: 归集同步（键 (doc,page,seq)、软删不复活、资质库部门跳过）。

R4 修复测试：小图片过滤、多图复核不绑图、独立图片文档不过滤。
"""
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import (Base, Department, Document, DocumentAsset,
                             Qualification, ReadableView, Tenant)
from docspace.qualifications import (ensure_qualification_department,
                                     sync_qualifications, judge_page,
                                     _page_assets, _MIN_ASSET_BYTES,
                                     _is_standalone_image)
from docspace.services import _view_path, ingest_document


def _seed(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        t = Tenant(name="t1"); session.add(t); session.flush(); tid = t.id
        tech = Department(tenant_id=tid, name="技术部")
        session.add(tech); session.flush()
        qual = ensure_qualification_department(session, tid)
        session.commit()
        return {"tid": tid, "tech": tech.id, "qual": qual.id}


def _make_doc(tmp_path, tid, dept_id, path="a.md", text="营业执照 统一社会信用代码 9123"):
    from docspace.config import settings
    settings.views_dir = str(tmp_path / "views")
    with session_scope() as session:
        doc = ingest_document(session, tid, dept_id, path, path, text.encode("utf-8"))
        doc_id = doc.id
        session.commit()
    return doc_id


def test_sync_inserts_and_updates(tmp_path, monkeypatch):
    import docspace.qualifications as qual_mod
    s = _seed(tmp_path)
    doc_id = _make_doc(tmp_path, s["tid"], s["tech"], text="营业执照 9123")
    monkeypatch.setattr(qual_mod, "judge_page", lambda session, doc, page, text: [{
        "is_qualification": True, "category": "营业执照", "domain": "工商",
        "name": "营业执照", "org": "市监局", "valid_until": "2027-12-31", "confidence": "high"}])
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        r = sync_qualifications(session, doc)
        session.commit()
        assert r["added"] == 1
        q = session.query(Qualification).filter(
            Qualification.document_id == doc_id).first()
        assert q.category == "营业执照" and q.status == "active"
    # 重跑：deleted 不复活 + M17: 归集不删除
    with session_scope() as session:
        q = session.query(Qualification).filter(Qualification.document_id == doc_id).first()
        q.status = "deleted"
        session.commit()
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        sync_qualifications(session, doc)
        session.commit()
    with session_scope() as session:
        q = session.query(Qualification).filter(Qualification.document_id == doc_id).first()
        assert q.status == "deleted"  # 人工删除不复活
    # M17: 该页不再是资质 → 未命中但不删除（归集只新增/更新，不置 deleted）
    monkeypatch.setattr(qual_mod, "judge_page", lambda *a, **kw: [])
    with session_scope() as session:
        q = session.query(Qualification).filter(Qualification.document_id == doc_id).first()
        q.status = "active"
        session.commit()
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        sync_qualifications(session, doc)
        session.commit()
    with session_scope() as session:
        q = session.query(Qualification).filter(Qualification.document_id == doc_id).first()
        assert q.status == "active"  # M17: 不再置 deleted


def test_worker_processes_queue_item(tmp_path, monkeypatch):
    import docspace.qualifications as qual_mod
    s = _seed(tmp_path)
    doc_id = _make_doc(tmp_path, s["tid"], s["tech"])
    monkeypatch.setattr(qual_mod, "sync_qualifications", lambda session, doc: {"added": 1})
    monkeypatch.setattr(qual_mod, "refresh_wiki_category_pages", lambda session, tid: None)
    qual_mod.enqueue_qualification_collect(doc_id)
    qual_mod._process_qual_queue_item(doc_id)  # 同步消费（无真实线程）
    with session_scope() as session:
        q = session.query(Qualification).filter(Qualification.document_id == doc_id).count()
        assert q == 0  # sync 被 mock，不落库；此处只验证链路可跑


def test_edited_fields_skip_on_resync(tmp_path, monkeypatch):
    """M13 人工编辑优先：字段在 edited_fields 中，重新归集时不覆盖（含 details）。"""
    import docspace.qualifications as qual_mod
    s = _seed(tmp_path)
    doc_id = _make_doc(tmp_path, s["tid"], s["tech"], text="营业执照 9123")
    monkeypatch.setattr(qual_mod, "judge_page", lambda session, doc, page, text: [{
        "is_qualification": True, "category": "营业执照", "domain": "工商",
        "name": "泰州XX工程有限公司营业执照", "org": "市监局",
        "valid_until": "2027-12-31", "confidence": "high",
        "description": "机器描述", "details": "- 统一社会信用代码: 9123"}])
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        sync_qualifications(session, doc)
        session.commit()
    # 人工编辑 name + details → edited_fields 记录
    with session_scope() as session:
        q = session.query(Qualification).filter(
            Qualification.document_id == doc_id).first()
        q.name = "人工改名"
        q.details = "- 人工补充"
        import json
        q.edited_fields = json.dumps(["name", "details"])
        session.commit()
    # 重新归集：机器结果不同，但 edited 字段保持人工值
    monkeypatch.setattr(qual_mod, "judge_page", lambda session, doc, page, text: [{
        "is_qualification": True, "category": "营业执照", "domain": "工商",
        "name": "机器新名", "org": "市监局", "valid_until": "2027-12-31",
        "confidence": "high", "description": "机器描述2",
        "details": "- 机器 details"}])
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        sync_qualifications(session, doc)
        session.commit()
    with session_scope() as session:
        q = session.query(Qualification).filter(
            Qualification.document_id == doc_id).first()
        assert q.name == "人工改名"          # 编辑过的不覆盖
        assert q.details == "- 人工补充"
        assert q.description == "机器描述2"   # 未编辑的照常更新


def test_m16_page_seq_change_not_deleted(tmp_path, monkeypatch):
    """M16: LLM 两次归集返回不同 page/seq 但相同 name/category，资质不被误删。"""
    import docspace.qualifications as qual_mod
    s = _seed(tmp_path)
    doc_id = _make_doc(tmp_path, s["tid"], s["tech"], text="营业执照 9123")
    # 第一轮：page=1, seq=0
    monkeypatch.setattr(qual_mod, "judge_page", lambda session, doc, page, text: [{
        "is_qualification": True, "category": "营业执照", "domain": "工商",
        "name": "泰州XX公司营业执照", "org": "市监局",
        "valid_until": "2027-12-31", "confidence": "high"}])
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        sync_qualifications(session, doc)
        session.commit()
    with session_scope() as session:
        q = session.query(Qualification).filter(
            Qualification.document_id == doc_id).first()
        assert q.status == "active"
        assert q.name == "泰州XX公司营业执照"
        old_id = q.id
    # 第二轮：name/category 完全相同，page/seq 应不影响
    # （judge_page 返回相同结构，模拟 LLM 稳定输出但页码可能不同的情况）
    monkeypatch.setattr(qual_mod, "judge_page", lambda session, doc, page, text: [{
        "is_qualification": True, "category": "营业执照", "domain": "工商",
        "name": "泰州XX公司营业执照", "org": "市监局",
        "valid_until": "2028-06-30", "confidence": "high"}])
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        r = sync_qualifications(session, doc)
        session.commit()
        assert r["added"] == 0 and r["updated"] == 1 and "deactivated" not in r
    with session_scope() as session:
        q = session.query(Qualification).filter(
            Qualification.document_id == doc_id).first()
        assert q.status == "active"
        assert q.id == old_id  # 同一条记录，未新建
        assert q.valid_until.isoformat() == "2028-06-30"  # 更新了 valid_until


# ---- R4 修复测试：小图片过滤、多图复核不绑图、独立图片文档不过滤 ----

def _add_asset(session, doc_id, tid, page, index, size_bytes=10000, fmt="png"):
    """向文档添加一条 DocumentAsset 记录。"""
    asset = DocumentAsset(
        tenant_id=tid, document_id=doc_id, page=page, index=index,
        format=fmt, size_bytes=size_bytes, mime=f"image/{fmt}")
    session.add(asset)
    session.flush()
    return asset


def _mock_storage_get(monkeypatch, fake_bytes=b"fake-image"):
    """Mock storage.get() 返回模拟图片字节，避免读文件。

    get_storage() 每次返回新实例，必须 patch get_storage 函数本身，
    而非某个实例的 get 方法（否则 _page_assets 内部新建的实例不受影响）。
    """
    from unittest.mock import MagicMock
    mock_storage = MagicMock()
    mock_storage.get = lambda tid, key: fake_bytes
    import docspace.storage as storage_mod
    monkeypatch.setattr(storage_mod, "get_storage", lambda: mock_storage)
    return mock_storage


def test_small_image_filtered_for_pdf(tmp_path, monkeypatch):
    """R4-1a: PDF 内嵌小图片（<5KB）被 _page_assets 过滤，不参与归集判断。

    场景：PDF 某页有 1 张大图(100KB) + 1 张小图(2KB logo)，
    _page_assets 只返回大图，小图不被 OCR/LLM 判断。
    """
    import docspace.qualifications as qual_mod

    s = _seed(tmp_path)
    doc_id = _make_doc(tmp_path, s["tid"], s["tech"], path="标书.pdf",
                       text="某资质页文字")
    # 修正文档格式为 pdf（_make_doc 默认按内容判断格式）
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        doc.format = "pdf"
        session.commit()
    # 构造 2 个 asset：大图 + 小图
    with session_scope() as session:
        _add_asset(session, doc_id, s["tid"], page=1, index=1, size_bytes=100000)
        _add_asset(session, doc_id, s["tid"], page=1, index=2, size_bytes=2048)
        session.commit()
    # mock 存储读取，避免文件不存在
    _mock_storage_get(monkeypatch)
    # 验证 _page_assets 只返回大图
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        assets = qual_mod._page_assets(session, doc, 1)
        assert len(assets) == 1
        assert assets[0][0] == 1  # index=1 是大图


def test_small_image_not_filtered_for_standalone_image(tmp_path, monkeypatch):
    """R4-1b: 独立图片文档（png）的小图片不过滤，因为图片本身就是文档内容。

    场景：一张 3KB 的 PNG 作为独立图片文档上传，
    _page_assets 应返回该图（不过滤）。
    """
    import docspace.qualifications as qual_mod

    s = _seed(tmp_path)
    doc_id = _make_doc(tmp_path, s["tid"], s["tech"], path="证书.png",
                       text="证书")
    # 修正文档格式为 png
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        doc.format = "png"
        session.commit()
    with session_scope() as session:
        _add_asset(session, doc_id, s["tid"], page=1, index=1, size_bytes=3072)
        session.commit()
    # mock 存储读取
    _mock_storage_get(monkeypatch)
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        # 独立图片文档不过滤
        assert qual_mod._is_standalone_image(doc)
        assets = qual_mod._page_assets(session, doc, 1)
        assert len(assets) == 1
        assert assets[0][0] == 1  # 小图也被返回


def test_multirecheck_no_result_no_bind(tmp_path, monkeypatch):
    """R4-2: 多图页面，OCR 复核每张图都无资质结果 -> 回退页级 LLM 但 _asset_index=None。

    场景：PDF 某页有 2 张大图，页文字 LLM 判断出 1 条资质，
    但逐图 OCR + LLM 都没识别出资质（OCR 返回空/LLM 无结果）。
    修复后：回退到页级 LLM 结果，但 _asset_index=None（不绑图）。
    修复前：会 fallback 到该页最大 asset，导致图片-内容错配。
    """
    import docspace.qualifications as qual_mod

    s = _seed(tmp_path)
    doc_id = _make_doc(tmp_path, s["tid"], s["tech"], path="多图.pdf",
                       text="ISO9001 认证证书")
    # 修正文档格式为 pdf
    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        doc.format = "pdf"
        session.commit()
    with session_scope() as session:
        _add_asset(session, doc_id, s["tid"], page=1, index=1, size_bytes=50000)
        _add_asset(session, doc_id, s["tid"], page=1, index=2, size_bytes=40000)
        session.commit()
    # mock 存储读取
    _mock_storage_get(monkeypatch)
    # mock OCR 返回空（模拟图片无文字或识别失败）
    import docspace.ocr as ocr_mod
    monkeypatch.setattr(ocr_mod, "ocr_text", lambda img: "")
    # mock 页级 LLM 返回 1 条资质
    def fake_judge_text(session, tid, did, page, text):
        return [{"is_qualification": True, "category": "认证证书",
                 "name": "ISO9001 认证", "org": "中国质量认证中心",
                 "valid_until": "2027-12-31", "confidence": "high"}]
    import docspace.vision as vision_mod
    monkeypatch.setattr(vision_mod, "judge_qualification_text", fake_judge_text)
    # vlm_fallback=False（默认），确保走 OCR 复核分支
    from docspace.config import settings
    monkeypatch.setattr(settings, "qualification_vlm_fallback", False, raising=False)

    with session_scope() as session:
        doc = session.query(Document).get(doc_id)
        entries = qual_mod.judge_page(session, doc, 1, "ISO9001 认证证书")
        assert len(entries) == 1
        # 核心断言：多图复核无结果时，_asset_index=None（不绑图）
        assert entries[0]["_asset_index"] is None


def test_ooxml_ocr_separate_page_from_text(tmp_path, monkeypatch):
    """R4-3: OOXML（docx）OCR 段落使用独立编号空间，不与文本页混合。

    场景：DOCX 有 1 页文本 + 2 张内嵌图，
    文本 page=1，图1 OCR 段落 page=2，图2 OCR 段落 page=3。
    修复前：图片 page（media 序号）与文本 page 重叠，OCR 段落拼入文本页。
    修复后：OCR 段落使用 text_page_count + index 独立编号。
    """
    import io
    import zipfile
    import docspace.services as services_mod
    import docspace.ocr as ocr_mod

    # 构造最小 DOCX：1 段文本 + 2 张 PNG
    def _png(w=40, h=30):
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
        return buf.getvalue()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Default Extension="png" ContentType="image/png"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   "</Relationships>")
        z.writestr("word/document.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   "<w:body><w:p><w:r><w:t>文档正文</w:t></w:r></w:p></w:body></w:document>")
        z.writestr("word/media/image1.png", _png())
        z.writestr("word/media/image2.png", _png())
    docx_data = buf.getvalue()

    # mock OCR：按图片内容区分返回
    ocr_map = {0: "第一张图文字", 1: "第二张图文字"}
    call_count = {"n": 0}
    def fake_ocr(image_bytes):
        idx = call_count["n"]
        call_count["n"] += 1
        return ocr_map.get(idx, "")
    monkeypatch.setattr(ocr_mod, "ocr_text", fake_ocr)

    s = _seed(tmp_path)
    from docspace.config import settings
    settings.views_dir = str(tmp_path / "views")
    with session_scope() as session:
        doc = ingest_document(session, s["tid"], s["tech"], "混排.docx",
                              "混排.docx", docx_data)
        doc_id = doc.id
        session.commit()

    with session_scope() as session:
        assert session.get(Document, doc_id).status == "ready"
        views = (session.query(ReadableView)
                 .filter(ReadableView.document_id == doc_id)
                 .order_by(ReadableView.page).all())
        pages = sorted(v.page for v in views)
        # page=1 是文本页，page=2 是图1 OCR 段落，page=3 是图2 OCR 段落
        assert 1 in pages  # 文本页
        assert 2 in pages  # OCR 段落 1
        assert 3 in pages  # OCR 段落 2
        # 文本页不应包含 OCR 提取标记
        from docspace.services import _read_view_lines, _view_path
        vp = _view_path(doc_id)
        text_page_view = [v for v in views if v.page == 1][0]
        text_lines = _read_view_lines(vp, text_page_view.line_start,
                                       text_page_view.line_count)
        text_content = "\n".join(text_lines)
        assert "OCR 提取" not in text_content
        assert "文档正文" in text_content
        # OCR 段落页应包含 OCR 提取标记
        ocr_page1_view = [v for v in views if v.page == 2][0]
        ocr1_lines = _read_view_lines(vp, ocr_page1_view.line_start,
                                        ocr_page1_view.line_count)
        ocr1_content = "\n".join(ocr1_lines)
        assert "OCR 提取" in ocr1_content
        assert "第一张图文字" in ocr1_content
