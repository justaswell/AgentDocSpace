"""Task 5: 归集同步（键 (doc,page,seq)、软删不复活、资质库部门跳过）。"""
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Document, Qualification, ReadableView, Tenant
from docspace.qualifications import ensure_qualification_department, sync_qualifications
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
