"""write_doc 工具单测（llmwiki 知识库写回通道，设计文档 8.1）。"""
import json
import time

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from docspace.auth import current_user, resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import AuditLog, Base, Department, Document, ReadableView
from docspace.mcp_server import mcp
from docspace.seed import seed_demo
from docspace.services import ingest_document


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        ingest_document(session, keys["tenant_id"], tech.id, "项目/方案.md", "方案.md",
                        "# 技术方案\n第一章内容".encode("utf-8"))
    return keys


async def _call(key, tool, args):
    ctx = resolve_api_key(key)
    assert ctx is not None
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            result = await s.call_tool(tool, args)
            return result
    finally:
        current_user.reset(token)


def _data(result):
    assert not result.isError
    return json.loads(result.content[0].text)


async def test_write_doc_create_then_visible(seeded):
    """新建 _wiki/ 下 md → list/stat/read/search 全链路可见，ReadableView 分页正确。"""
    doc = {"department": "技术部", "path": "_wiki/10-知识点库/核心概念/护城河.md",
           "content": "# 护城河\n\n> 核心定义：企业长期竞争优势\n\n要点：品牌、规模、转换成本"}
    r = await _call(seeded["tech_key"], "write_doc", doc)
    data = _data(r)
    assert data["ok"] is True
    assert data["created"] is True
    assert data["path"] == "技术部/_wiki/10-知识点库/核心概念/护城河.md"
    assert data["size_bytes"] == len(doc["content"].encode("utf-8"))

    # list 可见（目录树）
    data = _data(await _call(seeded["tech_key"], "list", {"path": "技术部/_wiki"}))
    assert "10-知识点库" in data["directories"]
    data = _data(await _call(seeded["tech_key"], "list", {"path": "技术部/_wiki/10-知识点库/核心概念"}))
    assert [f["name"] for f in data["files"]] == ["护城河.md"]

    # stat：native_text + confidence 1.0
    data = _data(await _call(seeded["tech_key"], "stat",
                             {"path": "技术部/_wiki/10-知识点库/核心概念/护城河.md"}))
    assert data["status"] == "ready"
    assert data["source_type"] == "native_text"
    assert data["confidence"] == 1.0
    assert data["pages"] == 1

    # read 返回原文
    data = _data(await _call(seeded["tech_key"], "read",
                             {"path": "技术部/_wiki/10-知识点库/核心概念/护城河.md", "page": 1}))
    assert "核心定义：企业长期竞争优势" in data["content"]

    # search 命中（rg 扫描视图文件）
    data = _data(await _call(seeded["tech_key"], "search", {"query": "护城河"}))
    assert len(data["matches"]) == 1
    assert data["matches"][0]["path"] == "技术部/_wiki/10-知识点库/核心概念/护城河.md"

    # ReadableView 登记正确
    with session_scope() as session:
        doc_row = session.query(Document).filter(
            Document.path == "_wiki/10-知识点库/核心概念/护城河.md").first()
        views = session.query(ReadableView).filter(
            ReadableView.document_id == doc_row.id).all()
        assert len(views) == 1
        assert views[0].source_type == "native_text"
        assert views[0].confidence == 1.0
        assert views[0].line_start == 0
        assert views[0].line_count == len(doc["content"].split("\n"))


async def test_write_doc_overwrite_keeps_id(seeded):
    """覆盖（_wiki/ 内同 path）→ doc_id 不变、内容替换、search 命中新内容、updated_at 刷新。"""
    path = "技术部/_wiki/AGENTS.md"
    await _call(seeded["tech_key"], "write_doc",
                {"department": "技术部", "path": "_wiki/AGENTS.md", "content": "v1"})
    with session_scope() as session:
        doc = session.query(Document).filter(Document.path == "_wiki/AGENTS.md").first()
        doc_id, old_updated = doc.id, doc.updated_at

    time.sleep(1.1)  # updated_at 秒级精度，确保可区分
    r = await _call(seeded["tech_key"], "write_doc",
                    {"department": "技术部", "path": "_wiki/AGENTS.md", "content": "v2 新内容"})
    data = _data(r)
    assert data["created"] is False
    assert data["document_id"] == doc_id  # doc_id 不变，引用稳定

    with session_scope() as session:
        doc = session.query(Document).filter(Document.id == doc_id).first()
        assert doc.updated_at > old_updated  # updated_at 刷新
        views = session.query(ReadableView).filter(ReadableView.document_id == doc_id).all()
        assert len(views) == 1 and views[0].source_type == "native_text"

    data = _data(await _call(seeded["tech_key"], "read", {"path": path, "page": 1}))
    assert data["content"] == "v2 新内容"  # 旧视图已重建，读到新内容
    data = _data(await _call(seeded["tech_key"], "search", {"query": "v2 新内容"}))
    assert len(data["matches"]) == 1
    data = _data(await _call(seeded["tech_key"], "search", {"query": "v1"}))
    assert len(data["matches"]) == 0  # 旧内容不再命中


async def test_write_doc_permission(seeded):
    """权限：写本部门成功；不可见部门 → PermissionError；user 写他部门拒绝。"""
    # 技术部用户写技术部 _wiki/ 成功
    r = await _call(seeded["tech_key"], "write_doc",
                    {"department": "技术部", "path": "_wiki/x.md", "content": "x"})
    assert _data(r)["ok"] is True

    # 技术部用户写法务部 → denied
    r = await _call(seeded["tech_key"], "write_doc",
                    {"department": "法务部", "path": "_wiki/x.md", "content": "x"})
    assert r.isError
    assert "无权访问" in r.content[0].text

    # 不存在的部门 → denied（同样口径）
    r = await _call(seeded["tech_key"], "write_doc",
                    {"department": "不存在部", "path": "_wiki/x.md", "content": "x"})
    assert r.isError
    assert "无权访问" in r.content[0].text


async def test_write_doc_validation(seeded):
    """校验：后缀/`..`/空 content/非 _wiki/ 前缀 全部拒绝，原始文档不可触碰。"""
    cases = [
        ("_wiki/x.txt", "ok", None),                 # txt 允许
        ("_wiki/x.pdf", "拒绝", "仅支持 md/txt"),    # 非 md/txt
        ("_wiki/x", "拒绝", "仅支持 md/txt"),        # 无后缀
        ("_wiki/../evil.md", "拒绝", "不能包含 .."),  # 含 ..
        ("项目/方案.md", "拒绝", "仅允许写入 _wiki/"),  # 原始文档不可覆盖/新建
        ("x.md", "拒绝", "仅允许写入 _wiki/"),        # 非 _wiki/ 前缀
        ("", "拒绝", "不能为空"),                     # 空 path
        ("_wiki/x.md", "", "不能为空"),               # 空 content
    ]
    for path, content, expect in cases:
        r = await _call(seeded["tech_key"], "write_doc",
                        {"department": "技术部", "path": path, "content": content})
        if expect is None:
            assert not r.isError, f"{path} 应允许"
        else:
            assert r.isError, f"{path} 应拒绝"
            assert expect in r.content[0].text, r.content[0].text

    # 双斜杠路径：归一化（与 list/read 同口径）后合法，写入 _wiki/x.md
    r = await _call(seeded["tech_key"], "write_doc",
                    {"department": "技术部", "path": "_wiki//x.md", "content": "x"})
    assert not r.isError
    assert _data(r)["path"] == "技术部/_wiki/x.md"

    # 原始文档（非 _wiki/）未被 write_doc 触碰：上传的 项目/方案.md 仍是原文
    data = _data(await _call(seeded["tech_key"], "read",
                             {"path": "技术部/项目/方案.md", "page": 1}))
    assert "第一章内容" in data["content"]


async def test_write_doc_audit(seeded):
    """审计：action=write_doc 留痕（ok/denied）。"""
    await _call(seeded["tech_key"], "write_doc",
                {"department": "技术部", "path": "_wiki/a.md", "content": "a"})
    await _call(seeded["tech_key"], "write_doc",
                {"department": "法务部", "path": "_wiki/b.md", "content": "b"})

    with session_scope() as session:
        rows = session.query(AuditLog).filter(AuditLog.action == "write_doc") \
            .order_by(AuditLog.id).all()
        assert len(rows) == 2
        assert [r.result for r in rows] == ["ok", "denied"]
        assert [r.detail for r in rows] == ["_wiki/a.md", "_wiki/b.md"]
        assert rows[0].object_type == "document"
        assert rows[0].object_id is not None  # 成功留 doc_id
        assert rows[1].object_id is None
