import json
from contextlib import asynccontextmanager

import httpx
import pytest

from docspace.auth import current_user, resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.main import create_app
from docspace.models import Base, Department
from docspace.seed import seed_demo
from docspace.services import ingest_document


@asynccontextmanager
async def _client():
    """httpx ASGITransport 不自动跑 lifespan，MCP streamable-HTTP 依赖 lifespan
    初始化 task group（真实 uvicorn 会自动执行），测试需手动进入。
    reset + create_app：mcp 1.29 session manager 每实例只能 run() 一次，
    每个测试模块需重建实例。"""
    from docspace.mcp_server import reset_session_manager
    reset_session_manager()
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8000") as client:
            yield client


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tenant_id = keys["tenant_id"]
        tech = session.query(Department).filter(Department.name == "技术部").first()
        doc = ingest_document(session, tenant_id, tech.id, "项目/方案.md", "方案.md",
                              "# 技术方案\n端到端内容".encode("utf-8"))
        return {**keys, "tech_doc_id": doc.id}


async def test_http_gate(seeded):
    """认证闸门 + MCP 协议全链路：无 key → 401；带合法 key → initialize 成功，
    tools/list 返回 list/stat/read 等工具。
    stateless 模式：每次请求独立 transport，不追踪 session ID，
    服务端重启后客户端无需重新 initialize。
    mcp 1.29 的 StreamableHTTPSessionManager 每实例只能 run() 一次，
    与真实 uvicorn 一致（lifespan 只执行一次），故多个断言共用一个 lifespan。"""
    async with _client() as client:
        base_headers = {"Accept": "application/json, text/event-stream",
                        "Content-Type": "application/json"}
        # 1) 无 key → 中间件直接 401
        r = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1,
                                            "method": "tools/list", "params": {}},
                              headers=base_headers)
        assert r.status_code == 401
        # 2) 带合法 key → initialize（stateless 模式无需 session 追踪）
        auth_headers = {**base_headers, "Authorization": f"Bearer {seeded['tech_key']}"}
        init_resp = await client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "e2e-test", "version": "0.1"}}},
            headers=auth_headers)
        assert init_resp.status_code == 200
        # 3) tools/list → 工具列表包含 list/stat/read（stateless 模式不需 session ID header）
        list_resp = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 2,
                                                    "method": "tools/list", "params": {}},
                                      headers=auth_headers)
        assert list_resp.status_code == 200
        tools = [t["name"] for t in list_resp.json()["result"]["tools"]]
        assert set(tools) >= {"list", "stat", "read", "search", "describe", "find_qa", "record_qa"}


async def test_mcp_flow_with_context(seeded):
    """模拟中间件注入用户后，MCP 全链路 list→read。"""
    from mcp.shared.memory import create_connected_server_and_client_session
    from docspace.mcp_server import mcp

    ctx = resolve_api_key(seeded["tech_key"])
    assert ctx is not None
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            r1 = await s.call_tool("list", {"path": "技术部"})
            assert not r1.isError
            d1 = json.loads(r1.content[0].text)
            assert [f["name"] for f in d1["files"]] == [] or "项目" in d1["directories"]
            r2 = await s.call_tool("read", {"path": "技术部/项目/方案.md"})
            assert not r2.isError
            d2 = json.loads(r2.content[0].text)
            assert "端到端内容" in d2["content"]
    finally:
        current_user.reset(token)


async def test_mcp_search_qa_flow(seeded):
    """search → read 链路 + record_qa → find_qa 链路。"""
    from mcp.shared.memory import create_connected_server_and_client_session
    from docspace.mcp_server import mcp

    ctx = resolve_api_key(seeded["tech_key"])
    assert ctx is not None
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            # search → 命中 → read 该页
            r1 = await s.call_tool("search", {"query": "端到端"})
            assert not r1.isError
            d1 = json.loads(r1.content[0].text)
            assert len(d1["matches"]) == 1
            hit = d1["matches"][0]
            assert hit["path"] == "技术部/项目/方案.md"
            r2 = await s.call_tool("read", {"path": hit["path"], "page": hit["page"]})
            assert not r2.isError
            d2 = json.loads(r2.content[0].text)
            assert "端到端内容" in d2["content"]
            # record_qa → find_qa 链路
            r3 = await s.call_tool("record_qa", {"question": "端到端文档讲了什么",
                                                  "doc_ids": [seeded["tech_doc_id"]],
                                                  "answer_summary": "方案说明"})
            assert not r3.isError
            r4 = await s.call_tool("find_qa", {"question": "端到端文档讲了什么"})
            assert not r4.isError
            d4 = json.loads(r4.content[0].text)
            assert len(d4["matches"]) == 1
            assert d4["matches"][0]["answer_summary"] == "方案说明"
    finally:
        current_user.reset(token)
