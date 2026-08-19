"""R3 改写测试（T15）：R2 阈值用例移除 → 上传即 OCR 就绪 + 深度解析链路。

覆盖执行单 T15：
① 上传即 OCR 就绪（图片文档不再因阈值 pending；阈值常量已移除无引用）
② 深度解析 processing → ready（mock OCR 失败制造 pending 对象）
③ 幂等不重复调用（ready 图片文档再提交 → skipped）
④ 无资产文档跳过提示
⑤ 轮询数据正确（list_docs 反映 processing → ready）
"""
import io

import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base, Department, Document
from docspace.seed import seed_demo


def _png_bytes(w=40, h=30) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def _mock_ocr(monkeypatch, fail: bool = False):
    import docspace.ocr as ocr_mod
    calls = {"n": 0}

    def fake(image_bytes: bytes) -> str:
        calls["n"] += 1
        if fail:
            raise RuntimeError("mock OCR 失败")
        return "OCR 识别文字"

    monkeypatch.setattr(ocr_mod, "ocr_text", fake)
    return calls


def _mock_vlm(monkeypatch):
    import docspace.vision as vision_mod
    from docspace.config import settings

    settings.vision_base_url = "http://mock/vision"
    settings.vision_api_key = "mock-key"
    settings.vision_model = "mock-model"
    calls = {"n": 0}

    def fake_post(*a, **kw):
        calls["n"] += 1

        class Resp:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {"content": "VLM 语义描述"}}]}

            def raise_for_status(self):
                return None

        return Resp()

    monkeypatch.setattr(vision_mod.httpx, "post", fake_post)
    return calls


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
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


def _statuses(*names: str) -> dict[str, str | None]:
    with session_scope() as s:
        return {name: (s.query(Document).filter(Document.path == name).first().status
                       if s.query(Document).filter(Document.path == name).first() else None)
                for name in names}


def _ingest_png_pending(keys, name: str, monkeypatch) -> int:
    """mock OCR 失败 → 上传图片文档保持 pending（深度解析对象）。"""
    import docspace.ocr as ocr_mod

    def fake(image_bytes: bytes) -> str:
        raise RuntimeError("mock OCR 失败")

    monkeypatch.setattr(ocr_mod, "ocr_text", fake)
    from docspace.services import ingest_document
    with session_scope() as s:
        tech = s.query(Department).filter(Department.name == "技术部").first()
        doc = ingest_document(s, keys["tenant_id"], tech.id, name, name, _png_bytes())
        return doc.id


# ---- ① 上传即 OCR 就绪 + 阈值常量已移除 ----
def test_threshold_removed_upload_ocr_ready(seeded, monkeypatch):
    import docspace.services as services_mod
    # 阈值常量/预数函数已移除（R3 修订 R2）
    assert not hasattr(services_mod, "TRANSCRIBE_MAX_FILES")
    assert not hasattr(services_mod, "TRANSCRIBE_MAX_IMAGES")
    assert not hasattr(services_mod, "count_images_in_doc")
    _mock_ocr(monkeypatch)
    from docspace.services import ingest_document
    with session_scope() as s:
        tech = s.query(Department).filter(Department.name == "技术部").first()
        doc = ingest_document(s, seeded["tenant_id"], tech.id, "大图.png",
                              "大图.png", _png_bytes())
        assert doc.status == "ready"  # 大批量也不再 pending（OCR 免费全自动）


# ---- ② 深度解析 processing → ready（pending 图片文档）----
async def test_deep_parse_processing_to_ready(seeded, monkeypatch):
    import docspace.admin as admin_mod
    _mock_vlm(monkeypatch)
    ids = [_ingest_png_pending(seeded, f"m{i}.png", monkeypatch) for i in range(1, 4)]
    async with _client() as c:
        t = await _admin_token(c)

        def sync_spawn(doc_ids):
            from docspace.services import transcribe_document
            with session_scope() as s:
                for did in doc_ids:
                    doc = s.get(Document, did)
                    assert doc.status == "processing"  # 接口已置 processing
                    assert transcribe_document(s, doc)
                    doc.status = "ready"
                    s.commit()

        monkeypatch.setattr(admin_mod, "_spawn_transcribe", sync_spawn)
        r = await c.post("/api/admin/docs/transcribe",
                         json={"doc_ids": ids}, headers=_h(t))
        assert r.status_code == 200
        assert r.json() == {"processing": ids, "skipped": [], "note": None}
        st = _statuses("m1.png", "m2.png", "m3.png")
        assert all(v == "ready" for v in st.values())


# ---- ③ 幂等：ready 图片文档再提交 → skipped，不重复调用 API ----
async def test_deep_parse_idempotent(seeded, monkeypatch):
    import docspace.admin as admin_mod
    vlm = _mock_vlm(monkeypatch)
    i1 = _ingest_png_pending(seeded, "i1.png", monkeypatch)
    async with _client() as c:
        t = await _admin_token(c)
        monkeypatch.setattr(admin_mod, "_spawn_transcribe", lambda ids: None)
        r1 = await c.post("/api/admin/docs/transcribe",
                          json={"doc_ids": [i1]}, headers=_h(t))
        assert r1.json() == {"processing": [i1], "skipped": [], "note": None}
        # 完成深度解析后：ready → 再提交 → skipped（只转未转述）
        with session_scope() as s:
            from docspace.services import transcribe_document
            doc = s.get(Document, i1)
            assert transcribe_document(s, doc)
            s.commit()
        r3 = await c.post("/api/admin/docs/transcribe",
                          json={"doc_ids": [i1]}, headers=_h(t))
        assert r3.json() == {"processing": [], "skipped": [i1], "note": None}
        assert vlm["n"] == 1  # 全程只调用一次 VLM（幂等）


# ---- ④ 无资产文档跳过提示 ----
async def test_deep_parse_skip_no_assets(seeded, monkeypatch):
    import docspace.admin as admin_mod
    vlm = _mock_vlm(monkeypatch)
    from docspace.services import ingest_document
    with session_scope() as s:
        tech = s.query(Department).filter(Department.name == "技术部").first()
        doc = ingest_document(s, seeded["tenant_id"], tech.id, "plain.md",
                              "plain.md", "# 纯文本".encode())
        pid = doc.id
    async with _client() as c:
        t = await _admin_token(c)
        monkeypatch.setattr(admin_mod, "_spawn_transcribe",
                            lambda ids: pytest.fail("无资产文档不应进入转述线程"))
        r = await c.post("/api/admin/docs/transcribe",
                         json={"doc_ids": [pid]}, headers=_h(t))
        assert r.status_code == 200
        assert r.json() == {"processing": [], "skipped": [pid], "note": None}
        assert vlm["n"] == 0


# ---- ⑤ 轮询数据正确：list_docs 反映 processing → ready ----
async def test_list_reflects_processing_then_ready(seeded, monkeypatch):
    import docspace.admin as admin_mod
    _mock_vlm(monkeypatch)
    p1 = _ingest_png_pending(seeded, "p1.png", monkeypatch)
    async with _client() as c:
        t = await _admin_token(c)
        monkeypatch.setattr(admin_mod, "_spawn_transcribe", lambda ids: None)
        r = await c.post("/api/admin/docs/transcribe",
                         json={"doc_ids": [p1]}, headers=_h(t))
        assert r.status_code == 200
        rows = (await c.get("/api/admin/docs", headers=_h(t))).json()
        row = next(x for x in rows if x["id"] == p1)
        assert row["status"] == "processing"
        # 同步完成深度解析 → 再查显示 ready
        with session_scope() as s:
            from docspace.services import transcribe_document
            doc = s.get(Document, p1)
            assert transcribe_document(s, doc)
            s.commit()
        rows2 = (await c.get("/api/admin/docs", headers=_h(t))).json()
        row2 = next(x for x in rows2 if x["id"] == p1)
        assert row2["status"] == "ready"
