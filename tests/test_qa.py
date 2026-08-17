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
