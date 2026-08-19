"""R3 深度解析测试（T13）：手动深度解析 = VLM 语义层（OCR 文字层已自动）。

覆盖执行单 T13：
① 深度解析 → VLM 段落追加（mock transcribe_image/VLM API）
② 幂等（已有转述段落跳过 → skipped，不重复调 API）
③ 无资产文档 skipped 提示
"""
import io

import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base, Department, Document
from docspace.seed import seed_demo
from docspace.services import ingest_document


def _png_bytes(w=40, h=30) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def _mock_vlm(monkeypatch):
    """mock VLM API（httpx.post 计数 + 固定回答）；OCR 正常返回固定文本。"""
    import docspace.ocr as ocr_mod
    import docspace.vision as vision_mod
    from docspace.config import settings

    settings.vision_base_url = "http://mock/vision"
    settings.vision_api_key = "mock-key"
    settings.vision_model = "mock-model"
    calls = {"n": 0}

    def fake_ocr(image_bytes: bytes) -> str:
        return "证书编号：CERT-2026-0001"

    def fake_post(*a, **kw):
        calls["n"] += 1

        class Resp:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {
                    "content": "这是 VLM 深度解析的语义描述"}}]}

            def raise_for_status(self):
                return None

        return Resp()

    monkeypatch.setattr(ocr_mod, "ocr_text", fake_ocr)
    monkeypatch.setattr(vision_mod.httpx, "post", fake_post)
    return calls


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        # 图片文档（OCR 就绪）+ 纯文本文档（无资产）
        ingest_document(session, keys["tenant_id"], tech.id, "图.png", "图.png",
                        _png_bytes())
        ingest_document(session, keys["tenant_id"], tech.id, "纯文.md", "纯文.md",
                        "# 纯文本".encode())
    return keys


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _admin_token(c):
    r = await c.post("/api/admin/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _doc_id(path: str) -> int:
    with session_scope() as s:
        return s.query(Document).filter(Document.path == path).first().id


# ---- ① 深度解析 → VLM 段落追加（图片文档：OCR ready → 深度解析 → vision 视图）----
async def test_deep_parse_appends_vlm(seeded, monkeypatch):
    import docspace.admin as admin_mod
    calls = _mock_vlm(monkeypatch)
    img_id = _doc_id("图.png")

    def sync_spawn(doc_ids):
        from docspace.services import transcribe_document
        with session_scope() as s:
            for did in doc_ids:
                doc = s.get(Document, did)
                assert doc.status == "processing"
                assert transcribe_document(s, doc)
                doc.status = "ready"
                s.commit()

    monkeypatch.setattr(admin_mod, "_spawn_transcribe", sync_spawn)
    async with _client() as c:
        t = await _admin_token(c)
        r = await c.post("/api/admin/docs/transcribe",
                         json={"doc_ids": [img_id]}, headers=_h(t))
        assert r.status_code == 200
        assert r.json() == {"processing": [img_id], "skipped": [], "note": None}
        assert calls["n"] == 1  # VLM 调用一次
    from docspace.services import _view_path
    content = _view_path(img_id).read_text(encoding="utf-8")
    assert "VLM 深度解析的语义描述" in content  # VLM 段落已写入


# ---- ② 幂等：已有转述段落 → skipped，不重复调 API ----
async def test_deep_parse_idempotent(seeded, monkeypatch):
    import docspace.admin as admin_mod
    calls = _mock_vlm(monkeypatch)
    img_id = _doc_id("图.png")
    # 先手动完成一次深度解析（直接调核心）
    with session_scope() as s:
        from docspace.services import transcribe_document
        doc = s.get(Document, img_id)
        assert transcribe_document(s, doc)
        s.commit()
    assert calls["n"] == 1
    # 再次提交 → 视图已有「转述」段落 → skipped
    monkeypatch.setattr(admin_mod, "_spawn_transcribe",
                        lambda ids: pytest.fail("已转述文档不应进入线程"))
    async with _client() as c:
        t = await _admin_token(c)
        r = await c.post("/api/admin/docs/transcribe",
                         json={"doc_ids": [img_id]}, headers=_h(t))
        assert r.status_code == 200
        assert r.json() == {"processing": [], "skipped": [img_id], "note": None}
    assert calls["n"] == 1  # 未重复调 API


# ---- ③ 无资产文档 skipped 提示 ----
async def test_deep_parse_skip_no_assets(seeded, monkeypatch):
    import docspace.admin as admin_mod
    calls = _mock_vlm(monkeypatch)
    md_id = _doc_id("纯文.md")
    monkeypatch.setattr(admin_mod, "_spawn_transcribe",
                        lambda ids: pytest.fail("无资产文档不应进入线程"))
    async with _client() as c:
        t = await _admin_token(c)
        r = await c.post("/api/admin/docs/transcribe",
                         json={"doc_ids": [md_id]}, headers=_h(t))
        assert r.status_code == 200
        assert r.json() == {"processing": [], "skipped": [md_id], "note": None}
    assert calls["n"] == 0
