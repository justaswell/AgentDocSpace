"""M10 find_qa 增强测试（T5）：match 附带引用文档图片 URL。

覆盖执行单 T5 三用例：
① 命中问答对（引用文档含资产）→ match 附带图片 url（GET 200）
② 引用文档无资产 → 空列表
③ 越权（不可见文档的问答对不命中，沿用既有 record_qa 权限语义）
"""
import io
from contextlib import asynccontextmanager

import httpx
import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.main import create_app
from docspace.models import Base, Department
from docspace.qa import find_qa, record_qa
from docspace.seed import seed_demo
from docspace.services import ingest_document


def _png_bytes(w=40, h=30) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def _mock_vision(monkeypatch):
    import docspace.vision as vision_mod
    from docspace.config import settings

    settings.vision_base_url = "http://mock/vision"
    settings.vision_api_key = "mock-key"

    def fake_post(*a, **kw):
        class Resp:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {"content": "证书转述"}}]}

            def raise_for_status(self):
                return None

        return Resp()

    monkeypatch.setattr(vision_mod.httpx, "post", fake_post)


@pytest.fixture()
def seeded(tmp_path, monkeypatch):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    _mock_vision(monkeypatch)
    _mock_ocr(monkeypatch)  # R3：上传即 OCR → ready + 资产登记
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        doc = ingest_document(session, keys["tenant_id"], tech.id, "证书.png",
                              "证书.png", _png_bytes())  # 上传即 OCR + 资产登记
        return {**keys, "doc_id": doc.id}


def _mock_ocr(monkeypatch):
    """R3：图片文档上传即 OCR（本地）。"""
    import docspace.ocr as ocr_mod

    def fake(image_bytes: bytes) -> str:
        return "证书编号：CERT-001"

    monkeypatch.setattr(ocr_mod, "ocr_text", fake)


def test_t5_match_includes_image_url(seeded):
    """① 命中问答对 → match 附带 images（引用文档有资产）。"""
    with session_scope() as session:
        record_qa(session, resolve_api_key(seeded["tech_key"]),
                  "这张证书是什么", [seeded["doc_id"]], "ISO 认证证书")
        r = find_qa(session, resolve_api_key(seeded["tech_key"]), "这张证书是什么")
    assert len(r["matches"]) == 1
    m = r["matches"][0]
    assert len(m["images"]) == 1
    url = m["images"][0]
    assert url.startswith("http") and "/assets/" in url and "token=" in url


async def test_t5_image_url_get_200(seeded):
    """①' 附带 URL 可访问（GET 200，无需 Bearer）。"""
    from docspace.mcp_server import reset_session_manager
    reset_session_manager()
    app = create_app()

    @asynccontextmanager
    async def _http():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                    transport=transport, base_url="http://localhost:8000") as c:
                yield c

    with session_scope() as session:
        record_qa(session, resolve_api_key(seeded["tech_key"]),
                  "这张证书是什么", [seeded["doc_id"]], "ISO 认证证书")
        r = find_qa(session, resolve_api_key(seeded["tech_key"]), "这张证书是什么")
        url = r["matches"][0]["images"][0]
    async with _http() as client:
        resp = await client.get(url)
    assert resp.status_code == 200
    assert resp.content  # 字节非空


def test_t5_no_assets_empty_images(seeded):
    """② 引用文档无资产（文本文档）→ images 空列表。"""
    with session_scope() as session:
        tech = session.query(Department).filter(Department.name == "技术部").first()
        md_doc = ingest_document(session, seeded["tenant_id"], tech.id,
                                 "说明.md", "说明.md", "文字内容".encode())
        record_qa(session, resolve_api_key(seeded["tech_key"]),
                  "说明讲了什么", [md_doc.id], "说明")
        r = find_qa(session, resolve_api_key(seeded["tech_key"]), "说明讲了什么")
    assert len(r["matches"]) == 1
    assert r["matches"][0]["images"] == []


def test_t5_permission_inherited(seeded):
    """③ 越权沿用：record_qa 引用不可见文档 → PermissionError（不落库不命中）。"""
    with session_scope() as session:
        legal = resolve_api_key(seeded["legal_key"])  # 法务部不可见技术部文档
        with pytest.raises(PermissionError):
            record_qa(session, legal, "问", [seeded["doc_id"]], "答")
