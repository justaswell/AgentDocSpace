import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department
from docspace.seed import seed_demo
from docspace.search import search_docs
from docspace.services import ingest_document


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        shared = session.query(Department).filter(Department.name == "共享区").first()
        ingest_document(session, keys["tenant_id"], tech.id, "方案/技术方案.md",
                        "技术方案.md", "# 技术方案\n\n数据库选型 MySQL\n连接池大小 100".encode())
        ingest_document(session, keys["tenant_id"], shared.id, "公司制度.md",
                        "公司制度.md", "# 公司制度\n\n报销流程见附件".encode())
    return keys


def _ctx(keys, name):
    return resolve_api_key(keys[name])


def test_search_keyword(seeded):
    ctx = _ctx(seeded, "tech_key")
    with session_scope() as session:
        r = search_docs(session, ctx, "MySQL")
    assert len(r["matches"]) == 1
    m = r["matches"][0]
    assert m["path"] == "技术部/方案/技术方案.md"
    assert m["page"] == 1
    assert "MySQL" in m["text"]
    assert m["source_type"] == "native_text"


def test_search_regex(seeded):
    ctx = _ctx(seeded, "tech_key")
    with session_scope() as session:
        r = search_docs(session, ctx, r"选型|流程", regex=True)
    # "选型"命中技术方案、"流程"命中共享区制度 → 2 处（tech 两部门可见）
    assert len(r["matches"]) == 2
    assert r["regex"] is True


def test_search_shared_dept_visible(seeded):
    ctx = _ctx(seeded, "tech_key")  # tech 有共享区
    with session_scope() as session:
        r = search_docs(session, ctx, "报销")
    assert len(r["matches"]) == 1
    assert "公司制度" in r["matches"][0]["path"]


def test_search_forbidden_dept_hidden(seeded):
    ctx = _ctx(seeded, "legal_key")  # legal 看不到技术部
    with session_scope() as session:
        r = search_docs(session, ctx, "MySQL")
    assert r["matches"] == []


def test_search_context_lines(seeded):
    ctx = _ctx(seeded, "tech_key")
    with session_scope() as session:
        r = search_docs(session, ctx, "连接池", context=1)
    m = r["matches"][0]
    assert len(m["context"]) >= 1
    assert "数据库选型" in m["context"][0]
