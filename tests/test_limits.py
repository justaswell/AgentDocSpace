"""改动 9 服务端上下文安全带测试（T8）：read/search 单次返回上限 + 体积兜底。

覆盖执行单 T8 五用例：
① 5000 行文档不传 limit → 1000 行 + truncated + note + total_lines=5000 + next_offset=1000
② 显式 limit=5000 同样截断（硬上限，非仅默认值）
③ offset/limit 组合：next_offset = start + 实际返回行数；完整读取不返回 next_offset
④ search 超限 → 50 条 + total + note（按路径排序保留前 50）
⑤ 体积兜底：max_return_bytes 调小后超长返回被截断（json 总长 ≤ 上限）
"""
import json

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from docspace.auth import current_user, resolve_api_key
from docspace.config import settings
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
        # 5000 行文档（每行约 10 字符）
        content = "\n".join(f"第{i}行热点词内容" for i in range(5000))
        doc = ingest_document(session, keys["tenant_id"], tech.id, "长文档.txt",
                              "长文档.txt", content.encode("utf-8"))
        # 200 行 × 200 字符 = 40KB 的文档（体积兜底用例）
        big = "\n".join("x" * 200 for _ in range(200))
        big_doc = ingest_document(session, keys["tenant_id"], tech.id, "大文档.txt",
                                  "大文档.txt", big.encode("utf-8"))
        return {**keys, "doc_id": doc.id, "big_doc_id": big_doc.id}


async def _call(session, tool, args):
    result = await session.call_tool(tool, args)
    assert not result.isError, result.content[0].text
    return json.loads(result.content[0].text)


@pytest.fixture()
def ctx(seeded):
    user = resolve_api_key(seeded["tech_key"])
    token = current_user.set(user)
    yield user
    current_user.reset(token)


async def test_t8_read_default_truncates(ctx, seeded):
    """① 5000 行文档不传 limit（offset=0 行读取）→ 1000 行 + truncated + note + next_offset。"""
    async with create_connected_server_and_client_session(mcp._mcp_server) as s:
        r = await _call(s, "read", {"path": "技术部/长文档.txt", "offset": 0})
    assert len(r["lines"]) == 1000
    assert r["truncated"] is True
    assert "共 5000 行" in r["note"]
    assert r["total_lines"] == 5000
    assert r["next_offset"] == 1000
    # 续读：next_offset 为起点再读 1000 行
    async with create_connected_server_and_client_session(mcp._mcp_server) as s:
        r2 = await _call(s, "read", {"path": "技术部/长文档.txt",
                                     "offset": r["next_offset"]})
    assert len(r2["lines"]) == 1000
    assert r2["next_offset"] == 2000
    assert "第1000行" in r2["lines"][0]


async def test_t8_read_explicit_large_limit_truncated(ctx, seeded):
    """② 显式 limit=5000 同样截断（硬上限，显式大 limit 不豁免）。"""
    async with create_connected_server_and_client_session(mcp._mcp_server) as s:
        r = await _call(s, "read", {"path": "技术部/长文档.txt", "limit": 5000})
    assert len(r["lines"]) == 1000
    assert r["truncated"] is True
    assert r["next_offset"] == 1000


async def test_t8_read_offset_combination(ctx, seeded):
    """③ offset 组合：next_offset = start + 实际返回；完整读取不返回 next_offset。"""
    async with create_connected_server_and_client_session(mcp._mcp_server) as s:
        r = await _call(s, "read", {"path": "技术部/长文档.txt", "offset": 800})
    assert len(r["lines"]) == 1000
    assert r["next_offset"] == 1800  # 800 + 1000
    # 尾部：剩余 200 行完整返回 → 无 truncated/next_offset
    async with create_connected_server_and_client_session(mcp._mcp_server) as s:
        r2 = await _call(s, "read", {"path": "技术部/长文档.txt", "offset": 4800})
    assert len(r2["lines"]) == 200
    assert "truncated" not in r2
    assert "next_offset" not in r2
    assert r2["total_lines"] == 5000


async def test_t8_search_truncated(ctx, seeded):
    """④ search 超限 → 50 条 + total + note（5000 命中截断为 50）。"""
    async with create_connected_server_and_client_session(mcp._mcp_server) as s:
        r = await _call(s, "search", {"query": "热点词"})
    assert len(r["matches"]) == 50
    assert r["total"] == 5000
    assert "命中过多" in r["note"]
    # 未超限的正常调用不返回 total/note
    async with create_connected_server_and_client_session(mcp._mcp_server) as s:
        r2 = await _call(s, "search", {"query": "不存在的词xyz"})
    assert r2["matches"] == []
    assert "total" not in r2


async def test_t8_return_bytes_bounded(ctx, seeded, monkeypatch):
    """⑤ 体积兜底：调小 max_return_bytes 后，40KB 返回被截断到上限内。"""
    monkeypatch.setattr(settings, "max_return_bytes", 8192)
    async with create_connected_server_and_client_session(mcp._mcp_server) as s:
        r = await _call(s, "read", {"path": "技术部/大文档.txt", "offset": 0})
    size = len(json.dumps(r, ensure_ascii=False))
    assert size <= 8192
    assert "返回体积超限" in r.get("note", "")
    assert len(r["lines"]) < 200  # 列表已被截断


async def test_t8_normal_calls_unaffected(ctx, seeded):
    """⑤' 正常小返回零影响：无 truncated/total/note 注入。"""
    async with create_connected_server_and_client_session(mcp._mcp_server) as s:
        r = await _call(s, "list", {"path": ""})
    assert "truncated" not in r and "note" not in r
    async with create_connected_server_and_client_session(mcp._mcp_server) as s:
        r2 = await _call(s, "stat", {"path": "技术部/长文档.txt"})
    assert r2["status"] == "ready" and "note" not in r2
