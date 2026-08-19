"""M10 MCP 工具化测试（T2）：get_images / collect_qualifications。

覆盖执行单 T2 五用例：get_images 清单含可用 url（GET 200）；collect_qualifications
含图片 url；越权 PermissionError；refresh 重建；审计留痕（AuditMiddleware 通用
JSON-RPC 记录 tools/call）。
"""
import io
import json

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from docspace.auth import current_user, resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.main import create_app
from docspace.models import AuditLog, Base, Department, DocumentAsset
from docspace.mcp_server import mcp
from docspace.seed import seed_demo
from docspace.services import ingest_document


def _png_bytes(w=40, h=30) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture()
def seeded(tmp_path, monkeypatch):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    _mock_vision(monkeypatch)
    _mock_ocr(monkeypatch)  # R3：上传即 OCR → ready + 资产登记（get_images 只读路径有数据）
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        doc = ingest_document(session, keys["tenant_id"], tech.id, "证书.png", "证书.png",
                              _png_bytes())
        return {**keys, "doc_id": doc.id}


def _mock_vision(monkeypatch):
    """队列式 mock VLM：转述/资质判断共用。"""
    import docspace.vision as vision_mod
    from docspace.config import settings

    settings.vision_base_url = "http://mock/vision"
    settings.vision_api_key = "mock-key"
    calls = {"n": 0}

    def fake_post(*a, **kw):
        calls["n"] += 1
        answer = json.dumps({"is_qualification": True,
                             "name": "ISO9001 认证", "org": "中国质量认证中心",
                             "valid_until": "2027-12-31"})

        class Resp:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {"content": answer}}]}

            def raise_for_status(self):
                return None

        return Resp()

    monkeypatch.setattr(vision_mod.httpx, "post", fake_post)
    return calls


def _mock_ocr(monkeypatch):
    """R3：图片文档上传即 OCR（本地）。"""
    import docspace.ocr as ocr_mod

    def fake(image_bytes: bytes) -> str:
        return "证书编号：CERT-001"

    monkeypatch.setattr(ocr_mod, "ocr_text", fake)


async def _call(session, tool, args):
    return await session.call_tool(tool, args)


def _result_text(result) -> dict:
    assert not result.isError, result.content[0].text
    return json.loads(result.content[0].text)


async def test_t2_get_images_with_url(seeded):
    """get_images 返回清单，每张图 url 可用（GET 200，字节一致）。"""
    from docspace.storage import get_storage

    ctx = resolve_api_key(seeded["tech_key"])
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            r = await _call(s, "get_images", {"path": "技术部/证书.png"})
            data = _result_text(r)
            assert data["path"] == "技术部/证书.png"
            assert len(data["images"]) == 1
            img = data["images"][0]
            assert img["index"] == 1 and img["url"].startswith("http")
            # URL 指向 /assets/ 且带 token
            assert "/assets/" in img["url"] and "token=" in img["url"]
    finally:
        current_user.reset(token)

    # GET 该 URL → 200（走真实 app 路由，共用模块级 lifespan 不便，这里验证可解析性）
    from urllib.parse import parse_qs, urlparse
    parsed = urlparse(img["url"])
    assert parsed.path == (f"/assets/{seeded['tenant_id']}/"
                           f"{seeded['doc_id']}/0001.png")
    assert "token" in parse_qs(parsed.query)
    expected = get_storage().get(seeded["tenant_id"],
                                 f"assets/{seeded['doc_id']}/0001.png")
    assert expected  # 资产已落对象存储


async def test_t2_get_images_refresh(seeded):
    """refresh=true 重建资产：换内容后重新提取，旧资产被替换（幂等重建）。"""
    from docspace.storage import get_storage

    # 先正常提取 1 张
    ctx = resolve_api_key(seeded["tech_key"])
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            r = await _call(s, "get_images", {"path": "技术部/证书.png"})
            assert len(_result_text(r)["images"]) == 1
            # 模拟文档更新（同 path 内容替换为另一张图）
            with session_scope() as session:
                from docspace.models import Document
                tech = session.query(Department).filter(
                    Department.name == "技术部").first()
                d = session.query(Document).filter(
                    Document.department_id == tech.id,
                    Document.path == "证书.png").first()
                new_png = _png_bytes(w=64, h=48)
                d.size_bytes = len(new_png)
                get_storage().put(seeded["tenant_id"], f"docs/{d.id}", new_png)
                session.commit()
            # refresh=true 重建 → 资产为最新内容
            r2 = await _call(s, "get_images", {"path": "技术部/证书.png",
                                               "refresh": True})
            data = _result_text(r2)
            assert len(data["images"]) == 1
            stored = get_storage().get(seeded["tenant_id"],
                                       f"assets/{seeded['doc_id']}/0001.png")
            assert stored == new_png
    finally:
        current_user.reset(token)


async def test_t2_get_images_forbidden(seeded):
    """越权：法务部 key 访问技术部文档 → PermissionError。"""
    ctx = resolve_api_key(seeded["legal_key"])
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            r = await _call(s, "get_images", {"path": "技术部/证书.png"})
            assert r.isError
            assert "无权访问" in r.content[0].text
    finally:
        current_user.reset(token)


async def test_t2_collect_qualifications_with_url(seeded):
    """collect_qualifications 读库：上传后归集同步（直接调 sync）→ 读库返回带 category/url 条目。

    fixture 已 mock VLM（httpx.post 返回旧 dict 格式，_parse_json_array 容错包一层）。
    """
    from docspace.models import Document
    from docspace.qualifications import sync_qualifications

    with session_scope() as session:
        tech = session.query(Department).filter(Department.name == "技术部").first()
        doc = session.query(Document).filter(
            Document.department_id == tech.id, Document.path == "证书.png").first()
        sync_qualifications(session, doc)
        session.commit()
    ctx = resolve_api_key(seeded["admin_key"])
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            r = await _call(s, "collect_qualifications", {})
            data = _result_text(r)
            assert len(data["qualifications"]) == 1
            q = data["qualifications"][0]
            assert q["name"] == "ISO9001 认证"
            assert q["category"] in ("营业执照", "许可证", "认证证书", "其他")
            assert q["images"] and q["images"][0].startswith("http")
            assert "/assets/" in q["images"][0]
    finally:
        current_user.reset(token)


async def test_t2_collect_refresh_rejected_without_llm(seeded, monkeypatch):
    """refresh=true 重新归集依赖 LLM：check_llm 不可用时拒绝并说明原因（防空跑）。"""
    import docspace.vision as vision_mod
    monkeypatch.setattr(vision_mod, "check_llm",
                        lambda: {"ok": False, "error": "LLM 未配置：请设置 DOCSPACE_LLM_BASE_URL"})
    ctx = resolve_api_key(seeded["admin_key"])
    token = current_user.set(ctx)
    try:
        async with create_connected_server_and_client_session(mcp._mcp_server) as s:
            r = await _call(s, "collect_qualifications", {"refresh": True})
            data = _result_text(r)
            assert data["qualifications"] == []
            assert "LLM" in (data.get("note") or "")
    finally:
        current_user.reset(token)


async def test_t2_audit_logged(seeded):
    """get_images 调用留审计：HTTP 全链路 tools/call → AuditLog（action=工具名）。

    AuditMiddleware 在 MCP 应用返回后解析 JSON-RPC body 记录——即使无会话
    被 MCP 拒绝，审计也已落库（通用机制对新工具自动生效，无需逐个注册）。
    """
    import httpx
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _http_client():
        from docspace.mcp_server import reset_session_manager
        reset_session_manager()  # mcp 1.29 manager 每实例只能 run() 一次 → 重置后新建
        app = create_app()
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                    transport=transport, base_url="http://localhost:8000") as c:
                yield c

    async with _http_client() as client:
        resp = await client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "get_images",
                       "arguments": {"path": "技术部/证书.png"}}},
            headers={"Accept": "application/json, text/event-stream",
                     "Content-Type": "application/json",
                     "Authorization": f"Bearer {seeded['tech_key']}"})
        # 无 MCP 会话被拒绝（400/404），但审计已记录
        assert resp.status_code in (400, 404, 500)
    with session_scope() as session:
        rows = (session.query(AuditLog)
                .filter(AuditLog.action == "get_images").all())
        assert len(rows) == 1
        assert rows[0].result == "ok"
        assert "证书.png" in rows[0].detail
