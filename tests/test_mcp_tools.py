import json

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from docspace.auth import current_user, resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department
from docspace.mcp_server import mcp
from docspace.seed import seed_demo
from docspace.services import ingest_document


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tenant_id = keys["tenant_id"]
        tech = session.query(Department).filter(Department.name == "技术部").first()
        ingest_document(session, tenant_id, tech.id, "项目/方案.md", "方案.md",
                        "# 技术方案\n第一章内容".encode("utf-8"))
    return keys


async def _call(session, tool, args):
    result = await session.call_tool(tool, args)
    return result


async def test_list_tool(seeded):
    ctx = resolve_api_key(seeded["tech_key"])
    assert ctx is not None
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            result = await _call(s, "list", {"path": ""})
            assert not result.isError
            data = json.loads(result.content[0].text)
            assert set(data["directories"]) == {"技术部", "共享区"}
            # list 接口返回文档数字 ID（record_qa 需要）
            result2 = await _call(s, "list", {"path": "技术部/项目"})
            assert not result2.isError
            data2 = json.loads(result2.content[0].text)
            assert len(data2["files"]) == 1
            assert "doc_id" in data2["files"][0]
            assert isinstance(data2["files"][0]["doc_id"], int)
    finally:
        current_user.reset(token)


async def test_read_tool(seeded):
    ctx = resolve_api_key(seeded["tech_key"])
    assert ctx is not None
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            result = await _call(s, "read", {"path": "技术部/项目/方案.md", "page": 1})
            assert not result.isError
            data = json.loads(result.content[0].text)
            assert "第一章内容" in data["content"]
            assert data["source_type"] == "native_text"
            # read 接口返回文档数字 ID（record_qa 需要）
            assert "doc_id" in data
            assert isinstance(data["doc_id"], int)
    finally:
        current_user.reset(token)


async def test_read_tool_forbidden(seeded):
    ctx = resolve_api_key(seeded["legal_key"])
    assert ctx is not None
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            result = await _call(s, "read", {"path": "技术部/项目/方案.md", "page": 1})
            assert result.isError
            assert "无权访问" in result.content[0].text
    finally:
        current_user.reset(token)


async def test_stat_tool(seeded):
    ctx = resolve_api_key(seeded["tech_key"])
    assert ctx is not None
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            result = await _call(s, "stat", {"path": "技术部/项目/方案.md"})
            assert not result.isError
            data = json.loads(result.content[0].text)
            assert data["status"] == "ready"
            assert data["source_type"] == "native_text"
            # stat 接口返回文档数字 ID（record_qa 需要）
            assert "doc_id" in data
            assert isinstance(data["doc_id"], int)
    finally:
        current_user.reset(token)
