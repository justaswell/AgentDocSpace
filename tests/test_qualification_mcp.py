"""Task 7: MCP collect_qualifications 读库语义。"""
import json

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from docspace.auth import current_user, resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Tenant, User, UserDepartment
from docspace.qualifications import ensure_qualification_department
from docspace.security import hash_api_key


def _seed(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        t = Tenant(name="t1"); session.add(t); session.flush(); tid = t.id
        tech = Department(tenant_id=tid, name="技术部")
        qual = ensure_qualification_department(session, tid)
        session.add_all([tech]); session.flush()
        dadmin = User(tenant_id=tid, username="dadmin", role="dept_admin",
                      api_key_hash=hash_api_key("k1"), status="active")
        plain = User(tenant_id=tid, username="user1", role="user",
                     api_key_hash=hash_api_key("k2"), status="active")
        session.add_all([dadmin, plain]); session.flush()
        session.add(UserDepartment(user_id=dadmin.id, department_id=tech.id))
        session.commit()
        return {"tid": tid, "tech": tech.id, "k1": "k1", "k2": "k2"}


async def _call_tool(key, args):
    from docspace.mcp_server import mcp

    user = resolve_api_key(key)
    # 注意：current_user 必须在进入 connected session 之前 set——
    # memory transport 的 server 端在独立 task 运行，task 创建时复制
    # 调用方上下文快照（进入 async with 之后再 set 不传播）。
    token = current_user.set(user)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as client:
            return await client.call_tool("collect_qualifications", args)
    finally:
        current_user.reset(token)


@pytest.mark.asyncio
async def test_collect_reads_library(tmp_path, monkeypatch):
    from docspace.models import Document, Qualification
    s = _seed(tmp_path)
    # 直接落一条 manual 资质
    with session_scope() as session:
        qual = ensure_qualification_department(session, s["tid"])
        doc = Document(tenant_id=s["tid"], department_id=qual.id, path="手动.png",
                       original_name="手动.png", format="png", size_bytes=1,
                       status="ready")
        session.add(doc); session.flush()
        session.add(Qualification(tenant_id=s["tid"], department_id=qual.id,
                                  source_type="manual", document_id=doc.id,
                                  page=1, seq=1, asset_index=1,
                                  name="营业执照", category="营业执照",
                                  domain="工商", valid_until=None))
        session.commit()
    result = await _call_tool(s["k1"], {})
    text = result.content[0].text
    data = json.loads(text)
    assert data["qualifications"][0]["name"] == "营业执照"
    assert data["qualifications"][0]["category"] == "营业执照"


@pytest.mark.asyncio
async def test_collect_unauthorized_note(tmp_path, monkeypatch):
    s = _seed(tmp_path)
    result = await _call_tool(s["k2"], {})  # user 无资质库
    data = json.loads(result.content[0].text)
    assert data["qualifications"] == []
    assert "无资质库" in (data.get("note") or "")
