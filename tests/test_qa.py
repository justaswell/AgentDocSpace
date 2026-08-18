import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, QaPair
from docspace.qa import find_qa, record_qa
from docspace.seed import seed_demo
from docspace.services import ingest_document


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        doc = ingest_document(session, keys["tenant_id"], tech.id, "合同.md", "合同.md",
                              "# 合同\n付款条款".encode())
        return {**keys, "tech_doc_id": doc.id}


def test_record_and_find(seeded):
    with session_scope() as session:
        r = record_qa(session, resolve_api_key(seeded["tech_key"]),
                      "合同付款条款是什么", [seeded["tech_doc_id"]],
                      answer_summary="验收后 30 日付款", snippet="付款条款")
        assert r["ok"] is True
        res = find_qa(session, resolve_api_key(seeded["tech_key"]), "合同付款条款")
        assert len(res["matches"]) == 1
        assert "30 日付款" in res["matches"][0]["answer_summary"]


def test_find_qa_increments_hit(seeded):
    with session_scope() as session:
        record_qa(session, resolve_api_key(seeded["tech_key"]), "付款", [seeded["tech_doc_id"]])
        find_qa(session, resolve_api_key(seeded["tech_key"]), "付款")
        pair = session.query(QaPair).first()
        assert pair.hit_count == 1


def test_qa_permission_scope(seeded):
    # legal 看不到技术部文档 → 不命中含技术部 doc_id 的问答对
    with session_scope() as session:
        record_qa(session, resolve_api_key(seeded["tech_key"]), "机密", [seeded["tech_doc_id"]])
        res = find_qa(session, resolve_api_key(seeded["legal_key"]), "机密")
        assert res["matches"] == []


def test_record_forbidden_doc(seeded):
    with session_scope() as session:
        with pytest.raises(PermissionError):
            record_qa(session, resolve_api_key(seeded["legal_key"]), "x",
                      [seeded["tech_doc_id"]])


# ---- QA 权限漏洞修复（2026-08-18 方案 T1–T6）----

def test_t1_record_empty_doc_ids_rejected(seeded):
    """T1：record_qa(doc_ids=[]) → ValueError，不落库。"""
    with session_scope() as session:
        with pytest.raises(ValueError):
            record_qa(session, resolve_api_key(seeded["tech_key"]),
                      "合同金额多少", [], answer_summary="500万")
        assert session.query(QaPair).count() == 0


def test_t2_stale_empty_doc_ids_not_matched(seeded):
    """T2：存量空 doc_ids 脏数据（构造）→ find_qa 不命中。"""
    with session_scope() as session:
        session.add(QaPair(tenant_id=seeded["tenant_id"], question="合同金额多少",
                           doc_ids="[]", answer_summary="500万，分三期付款"))
        session.commit()
        res = find_qa(session, resolve_api_key(seeded["tech_key"]), "合同金额多少")
        assert res["matches"] == []


def test_t3_cross_dept_no_leak(seeded):
    """T3：技术部沉淀（引技术部文档）→ 法务部问同问题 0 命中（权限继承回归）。"""
    with session_scope() as session:
        record_qa(session, resolve_api_key(seeded["tech_key"]),
                  "合同金额多少", [seeded["tech_doc_id"]], answer_summary="500万")
        res = find_qa(session, resolve_api_key(seeded["legal_key"]), "合同金额多少")
        assert res["matches"] == []


def test_t4_shared_dept_visible(seeded):
    """T4：共享区文档问答对 → 各角色可见（回归）。"""
    with session_scope() as session:
        shared = session.query(Department).filter(Department.name == "共享区").first()
        shared_doc = ingest_document(session, seeded["tenant_id"], shared.id,
                                     "公告.md", "公告.md", "# 公告".encode())
        record_qa(session, resolve_api_key(seeded["tech_key"]),
                  "公告内容", [shared_doc.id], answer_summary="放假通知")
        # 法务部与共享区有交集（seed：legal1 关联 法务部+共享区）→ 可见
        res = find_qa(session, resolve_api_key(seeded["legal_key"]), "公告内容")
        assert len(res["matches"]) == 1
        assert "放假通知" in res["matches"][0]["answer_summary"]


def test_t5_normal_match_hit_count(seeded):
    """T5：同问题/相似问题正常命中 + hit_count 递增（回归）。"""
    with session_scope() as session:
        record_qa(session, resolve_api_key(seeded["tech_key"]),
                  "合同付款条款是什么", [seeded["tech_doc_id"]], answer_summary="验收后 30 日付款")
        res1 = find_qa(session, resolve_api_key(seeded["tech_key"]), "合同付款条款")
        assert len(res1["matches"]) == 1
        res2 = find_qa(session, resolve_api_key(seeded["tech_key"]), "合同付款条款")
        assert res2["matches"][0]["hit_count"] == 2


def test_t6_empty_and_invisible_never_match(seeded):
    """T6：空 doc_ids 与全量不可见场景均不命中、不报错。"""
    with session_scope() as session:
        session.add(QaPair(tenant_id=seeded["tenant_id"], question="内部预算",
                           doc_ids="[]", answer_summary="机密"))
        session.commit()
        # vendor 可见全部文档，但空 doc_ids 仍不命中（脏数据兜底优先）
        res = find_qa(session, resolve_api_key(seeded["vendor_key"]), "内部预算")
        assert res["matches"] == []
