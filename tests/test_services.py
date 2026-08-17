import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department
from docspace.seed import seed_demo
from docspace.services import ingest_document, list_docs, read_doc, stat_doc


@pytest.fixture()
def keys(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        return seed_demo(session)


@pytest.fixture()
def seeded_docs(keys):
    with session_scope() as session:
        tenant_id = keys["tenant_id"]
        tech = session.query(Department).filter(Department.name == "技术部").first()
        ingest_document(session, tenant_id, tech.id, "项目/方案.md", "方案.md",
                        ("# 技术方案\n\n第一章\n第二章\n" * 60).encode("utf-8"))
        ingest_document(session, tenant_id, tech.id, "合同模板.pdf", "合同模板.pdf", b"%PDF-fake")
        shared = session.query(Department).filter(Department.name == "共享区").first()
        ingest_document(session, tenant_id, shared.id, "公司简介.md", "公司简介.md",
                        "公司简介内容".encode("utf-8"))
    return keys


def _ctx(keys, name):
    return resolve_api_key(keys[name])


def test_list_top_level(seeded_docs):
    ctx = _ctx(seeded_docs, "tech_key")
    with session_scope() as session:
        result = list_docs(session, ctx, "")
    assert set(result["directories"]) == {"技术部", "共享区"}  # tech1 看不到法务部


def test_list_inside_dept(seeded_docs):
    ctx = _ctx(seeded_docs, "tech_key")
    with session_scope() as session:
        result = list_docs(session, ctx, "技术部")
    assert result["directories"] == ["项目"]
    result2 = list_docs(session, ctx, "技术部/项目")
    assert [f["name"] for f in result2["files"]] == ["方案.md"]


def test_list_forbidden_dept(seeded_docs):
    ctx = _ctx(seeded_docs, "legal_key")
    with session_scope() as session:
        with pytest.raises(PermissionError):
            list_docs(session, ctx, "技术部")


def test_stat_fields(seeded_docs):
    ctx = _ctx(seeded_docs, "tech_key")
    with session_scope() as session:
        info = stat_doc(session, ctx, "技术部/项目/方案.md")
    assert info["format"] == "md"
    assert info["status"] == "ready"
    assert info["source_type"] == "native_text"
    assert info["pages"] >= 1
    assert info["confidence"] == 1.0


def test_read_page(seeded_docs):
    ctx = _ctx(seeded_docs, "tech_key")
    with session_scope() as session:
        result = read_doc(session, ctx, "技术部/项目/方案.md", page=1)
    assert result["source_type"] == "native_text"
    assert "技术方案" in result["content"]
    assert result["page"] == 1


def test_read_offset_limit(seeded_docs):
    ctx = _ctx(seeded_docs, "tech_key")
    with session_scope() as session:
        result = read_doc(session, ctx, "技术部/项目/方案.md", offset=0, limit=3)
    # "# 技术方案\n\n第一章\n第二章\n"*60 实际 split 为 241 行（块尾 \n 与下块头相接）
    assert result["total_lines"] == 241
    assert len(result["lines"]) == 3


def test_read_pending_doc(seeded_docs):
    ctx = _ctx(seeded_docs, "tech_key")
    with session_scope() as session:
        result = read_doc(session, ctx, "技术部/合同模板.pdf")
    assert result["status"] == "pending"
    assert result["content"] == ""


def test_read_forbidden(seeded_docs):
    ctx = _ctx(seeded_docs, "legal_key")
    with session_scope() as session:
        with pytest.raises(PermissionError):
            read_doc(session, ctx, "技术部/项目/方案.md")


def test_shared_dept_readable(seeded_docs):
    ctx = _ctx(seeded_docs, "legal_key")
    with session_scope() as session:
        result = read_doc(session, ctx, "共享区/公司简介.md")
    assert "公司简介内容" in result["content"]


def test_ingest_writes_view_file(seeded_docs):
    """正文在本地卷视图文件里，数据库只存元数据。"""
    from pathlib import Path

    from docspace.config import settings
    from docspace.models import Document

    with session_scope() as session:
        doc = session.query(Document).filter(Document.path == "项目/方案.md").first()
        assert doc is not None
    view_file = Path(settings.views_dir) / f"doc-{doc.id}.md"
    assert view_file.exists()
    assert "# 技术方案" in view_file.read_text(encoding="utf-8")
