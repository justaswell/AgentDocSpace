"""M10/R3 上传链路测试（T3）：图片文档 OCR 化 + 深度解析（VLM）语义。

R3 修订后覆盖：
① 上传 png → OCR ready（source_type=ocr）+ 资产登记 + read 返回 OCR 文本
② OCR 依赖缺失 → 纯图文档 pending 降级（与视觉未配置同构）
③ search 命中 OCR 文本（图内文字可搜）
④ PDF 内嵌图 → OCR 段落进所属页 + search 命中图内文字
⑤ 单图 OCR 失败 → 段落标注「OCR 失败」、文档仍 ready
⑥ 内嵌图 OCR 段落不依赖视觉 API 配置（本地能力）
⑦ 图片文档上传即登记资产（index=1）
"""
import io

import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Document, DocumentAsset, ReadableView
from docspace.seed import seed_demo
from docspace.services import ingest_document, read_doc
from docspace.search import search_docs


def _png_bytes(w=40, h=30) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def _jpg_bytes(w=40, h=30) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (200, 30, 30)).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _mock_ocr(monkeypatch, text: str = "证书编号：ISO-9001-XYZ", fail: bool = False):
    """mock ocr_text：固定返回 text；fail=True 抛异常。"""
    import docspace.ocr as ocr_mod
    calls = {"n": 0}

    def fake(image_bytes: bytes) -> str:
        calls["n"] += 1
        if fail:
            raise RuntimeError("mock OCR 失败")
        return text

    monkeypatch.setattr(ocr_mod, "ocr_text", fake)
    return calls


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
    return keys


def _upload(keys, name: str, data: bytes) -> int:
    with session_scope() as session:
        tech = session.query(Department).filter(Department.name == "技术部").first()
        doc = ingest_document(session, keys["tenant_id"], tech.id, name, name, data)
        return doc.id


def _read(keys, path: str, page: int = 1) -> dict:
    with session_scope() as session:
        return read_doc(session, resolve_api_key(keys["tech_key"]), path, page=page)


def _search(keys, query: str) -> list:
    with session_scope() as session:
        r = search_docs(session, resolve_api_key(keys["tech_key"]), query)
        return r["matches"]


# ---- ① 图片文档上传即 OCR ----
def test_t3_image_doc_ocr_ready(seeded, monkeypatch):
    calls = _mock_ocr(monkeypatch)
    doc_id = _upload(seeded, "资质.png", _png_bytes())
    with session_scope() as session:
        doc = session.get(Document, doc_id)
        assert doc.status == "ready"
        assets = session.query(DocumentAsset).filter(
            DocumentAsset.document_id == doc_id).all()
        assert len(assets) == 1 and assets[0].index == 1  # ⑦ 资产已登记
        views = session.query(ReadableView).filter(
            ReadableView.document_id == doc_id).all()
        assert views[0].source_type == "ocr"
    r = _read(seeded, "技术部/资质.png")
    assert "ISO-9001-XYZ" in r["content"]
    assert r["source_type"] == "ocr"
    assert calls["n"] == 1  # 上传即 OCR 恰好 1 次调用（本地，不烧 VLM）


# ---- ② OCR 依赖缺失 → 纯图文档 pending（conftest 默认 mock 抛异常）----
def test_t3_ocr_unavailable_image_pending(seeded):
    doc_id = _upload(seeded, "资质.png", _png_bytes())
    with session_scope() as session:
        doc = session.get(Document, doc_id)
        assert doc.status == "pending"
        assert session.query(ReadableView).filter(
            ReadableView.document_id == doc_id).count() == 0
    r = _read(seeded, "技术部/资质.png")
    assert r["content"] == ""  # 未生成视图


# ---- ③ search 命中 OCR 文本（图内文字可搜）----
def test_t3_search_finds_ocr_text(seeded, monkeypatch):
    _mock_ocr(monkeypatch)
    _upload(seeded, "资质.png", _png_bytes())
    matches = _search(seeded, "ISO-9001-XYZ")
    assert len(matches) == 1
    assert matches[0]["path"] == "技术部/资质.png"
    assert matches[0]["source_type"] == "ocr"


# ---- ④ PDF 内嵌图 → OCR 段落进所属页 + search 命中图内文字 ----
def _pdf_with_image(jpg: bytes, pages=2) -> bytes:
    from fpdf import FPDF
    pdf = FPDF()
    pdf.set_font("helvetica", size=12)
    for p in range(pages):
        pdf.add_page()
        if p == 0:
            pdf.image(io.BytesIO(jpg), x=10, y=10, w=60)
        pdf.cell(0, 10, f"Page{p + 1}Text")  # fpdf 默认字体不支持中文
    return pdf.output()


def test_t3_pdf_embedded_ocr_paragraph(seeded, monkeypatch):
    calls = _mock_ocr(monkeypatch)
    doc_id = _upload(seeded, "带图.pdf", _pdf_with_image(_jpg_bytes()))
    with session_scope() as session:
        doc = session.get(Document, doc_id)
        assert doc.status == "ready"
    # read(第 1 页) 含 OCR 段落（图在第 1 页）
    r = _read(seeded, "技术部/带图.pdf", page=1)
    assert "![图片1]" in r["content"]
    assert "ISO-9001-XYZ" in r["content"]
    assert "OCR 提取" in r["content"]
    # read(第 2 页) 无 OCR 段落
    r2 = _read(seeded, "技术部/带图.pdf", page=2)
    assert "![图片" not in r2["content"]
    # search 命中图内文字（证书编号）
    matches = _search(seeded, "ISO-9001-XYZ")
    assert len(matches) == 1
    assert matches[0]["page"] == 1
    assert calls["n"] == 1  # 只 OCR 了 1 张图


# ---- ⑤ 单图 OCR 失败 → 段落标注「OCR 失败」、文档仍 ready ----
def test_t3_single_ocr_failure_doc_ready(seeded, monkeypatch):
    _mock_ocr(monkeypatch, fail=True)
    doc_id = _upload(seeded, "带图.pdf", _pdf_with_image(_jpg_bytes()))
    with session_scope() as session:
        doc = session.get(Document, doc_id)
        assert doc.status == "ready"  # 文本页可读，不降级
    r = _read(seeded, "技术部/带图.pdf", page=1)
    assert "OCR 失败" in r["content"]
    assert "describe" in r["content"]
    # 文本内容仍在
    assert "Page1Text" in r["content"]


# ---- ⑥ 内嵌图 OCR 段落不依赖视觉 API 配置（本地能力）----
def test_t3_embedded_ocr_no_vision_needed(seeded, monkeypatch):
    from docspace.config import settings
    settings.vision_api_key = ""  # conftest 已默认清空，此处显式声明
    _mock_ocr(monkeypatch)
    doc_id = _upload(seeded, "带图.pdf", _pdf_with_image(_jpg_bytes()))
    with session_scope() as session:
        doc = session.get(Document, doc_id)
        assert doc.status == "ready"
    r = _read(seeded, "技术部/带图.pdf", page=1)
    assert "OCR 提取" in r["content"]
    assert "ISO-9001-XYZ" in r["content"]
    assert "Page1Text" in r["content"]  # 文本可读


# ---- ⑦ 图片文档资产已登记（并入用例①，此处独立验证格式）----
def test_t3_image_doc_asset_registered(seeded, monkeypatch):
    _mock_ocr(monkeypatch)
    doc_id = _upload(seeded, "资质.png", _png_bytes())
    with session_scope() as session:
        asset = session.query(DocumentAsset).filter(
            DocumentAsset.document_id == doc_id).first()
        assert asset is not None and asset.index == 1
        assert asset.format == "png"
