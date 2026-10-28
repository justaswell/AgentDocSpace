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
        tech = session.query(Department).filter(Department.name == "技术部").first()
        ingest_document(session, keys["tenant_id"], tech.id, "技术方案.md", "技术方案.md",
                        "# 技术方案\n数据库选型 MySQL".encode())
    return keys


async def _search(seeded, **kwargs):
    ctx = resolve_api_key(seeded["tech_key"])
    assert ctx is not None
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            result = await s.call_tool("search", kwargs)
            assert not result.isError
            return json.loads(result.content[0].text)
    finally:
        current_user.reset(token)


async def test_search_tool(seeded):
    data = await _search(seeded, query="MySQL")
    assert len(data["matches"]) == 1
    assert data["matches"][0]["path"] == "技术部/技术方案.md"


async def test_search_cache_hit(seeded, monkeypatch):
    import docspace.search as search_mod
    from docspace.search_cache import _cache

    _cache.clear()
    calls = {"n": 0}
    real = search_mod.search_docs

    def spy(*a, **kw):
        calls["n"] += 1
        return real(*a, **kw)

    monkeypatch.setattr(search_mod, "search_docs", spy)
    await _search(seeded, query="MySQL")
    await _search(seeded, query="MySQL")
    assert calls["n"] == 1  # 第二次命中缓存，未再扫描


async def test_search_cache_scoped_by_filters(seeded, monkeypatch):
    """缓存 key 必须包含 dept/path：范围限定不得复用全量缓存结果。

    回归背景：key 仅含 (tenant, query, regex, scope) 时，先做全量搜索、
    再做范围限定会直接命中全量缓存，导致 dept/path 过滤形同虚设。
    """
    import docspace.search as search_mod
    from docspace.search_cache import _cache

    _cache.clear()
    calls = {"n": 0}
    real = search_mod.search_docs

    def spy(*a, **kw):
        calls["n"] += 1
        return real(*a, **kw)

    monkeypatch.setattr(search_mod, "search_docs", spy)

    full = await _search(seeded, query="MySQL")
    assert len(full["matches"]) == 1

    other_dept = await _search(seeded, query="MySQL", dept="不存在的部门")
    assert other_dept["matches"] == []

    other_path = await _search(seeded, query="MySQL", path="不存在的目录")
    assert other_path["matches"] == []

    assert calls["n"] == 3  # 三次不同范围，均应真实扫描
