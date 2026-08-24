"""R3 OCR 测试（T12）：上传即 OCR（图片文档 + 扫描 PDF + 内嵌图）。

覆盖执行单 T12：
① 图片文档上传 → ready + source_type=ocr + 文字可搜（mock ocr_text 返回固定文本）
② 扫描 PDF 页范围正确（mock 每页不同文本，段落入所属页）
③ 内嵌图 OCR 段落入所属页 + search 命中编号
④ 单图失败段落标注「OCR 失败」、文档仍 ready
⑤ 视觉 API 未配置不影响 OCR 链路
"""
import io
import zipfile

import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Document, ReadableView
from docspace.seed import seed_demo
from docspace.services import ingest_document, read_doc
from docspace.search import search_docs


def _png_bytes(w=40, h=30, color=(30, 120, 200)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def _minimal_pdf(pages: list[bytes]) -> bytes:
    """构造最小可读 PDF：每页一个文本串（无内嵌图，测试 mock 提取）。"""
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for i, text in enumerate(pages):
        n = 1 + i * 4
        stream = b"BT /F1 12 Tf 72 720 Td (" + text + b") Tj ET"
        catalog = b"<< /Type /Catalog /Pages 2 0 R >>"
        kids = b" ".join(f"{3 + j * 4} 0 R".encode() for j in range(len(pages)))
        pages_obj = (b"<< /Type /Pages /Kids [" + kids + b"] /Count "
                     + str(len(pages)).encode() + b" >>")
        offsets.append(len(out))
        out += f"{n} 0 obj\n".encode() + catalog + b"\nendobj\n"
        offsets.append(len(out))
        out += f"{n + 1} 0 obj\n".encode() + pages_obj + b"\nendobj\n"
        offsets.append(len(out))
        out += (f"{n + 2} 0 obj\n<< /Type /Page /Parent 2 0 R "
                f"/MediaBox [0 0 612 792] /Contents {n + 3} 0 R >>\nendobj\n").encode()
        offsets.append(len(out))
        out += (f"{n + 3} 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode()
                + stream + b"\nendstream\nendobj\n")
    xref = len(out)
    out += f"xref\n0 {len(offsets) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (b"trailer\n<< /Size " + str(len(offsets) + 1).encode()
            + b" /Root 1 0 R >>\nstartxref\n" + str(xref).encode() + b"\n%%EOF\n")
    return bytes(out)


def _docx_with_media(media: list[tuple[str, bytes]]) -> bytes:
    """最小 docx：document.xml 一段文字 + media 目录若干 png（提取只扫 media）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Default Extension="png" ContentType="image/png"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   "</Relationships>")
        z.writestr("word/document.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   "<w:body><w:p><w:r><w:t>文档正文</w:t></w:r></w:p></w:body></w:document>")
        for name, data in media:
            z.writestr(f"word/media/{name}", data)
    return buf.getvalue()


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
    return keys


def _mock_ocr(monkeypatch, text: str | None = None, fail: bool = False):
    """mock ocr_text：text 固定返回；fail=True 抛异常；text=None 返回空串。"""
    import docspace.ocr as ocr_mod
    calls = {"n": 0}

    def fake(image_bytes: bytes) -> str:
        calls["n"] += 1
        if fail:
            raise RuntimeError("mock OCR 失败")
        return text if text is not None else ""

    monkeypatch.setattr(ocr_mod, "ocr_text", fake)
    return calls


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
        return search_docs(session, resolve_api_key(keys["tech_key"]), query)


# ---- ① 图片文档上传 → ready + source_type=ocr + 文字可搜 ----
def test_image_doc_ocr_ready(seeded, monkeypatch):
    _mock_ocr(monkeypatch, text="证书编号：CERT-2026-0001")
    doc_id = _upload(seeded, "资质.png", _png_bytes())
    with session_scope() as session:
        doc = session.get(Document, doc_id)
        assert doc.status == "ready"
        views = session.query(ReadableView).filter(
            ReadableView.document_id == doc.id).all()
        assert views and views[0].source_type == "ocr"
    r = _read(seeded, "技术部/资质.png", page=1)
    assert "CERT-2026-0001" in r["content"]
    assert r["source_type"] == "ocr"
    hits = _search(seeded, "CERT-2026-0001")
    assert any(h["path"] == "技术部/资质.png" for h in hits["matches"])


# ---- ② 扫描 PDF 页范围正确（mock 每页不同文本）----
def test_scanned_pdf_pages(seeded, monkeypatch):
    import docspace.services as services_mod
    ocr_map = {b"img-1": "第一页扫描文字", b"img-2": "第二页扫描文字"}

    def fake_ocr(image_bytes: bytes) -> str:
        return ocr_map.get(image_bytes, "")

    import docspace.ocr as ocr_mod
    monkeypatch.setattr(ocr_mod, "ocr_text", fake_ocr)

    # mock 内嵌图提取：2 页各 1 张图（真实页码 1/2）
    def fake_extract_pdf(data):
        return [(1, "png", b"img-1"), (2, "png", b"img-2")]

    monkeypatch.setattr(services_mod, "_extract_pdf_images", fake_extract_pdf)
    pdf = _minimal_pdf([b"", b""])  # 文本层为空（纯扫描件）
    doc_id = _upload(seeded, "扫描件.pdf", pdf)
    with session_scope() as session:
        assert session.get(Document, doc_id).status == "ready"
    r1 = _read(seeded, "技术部/扫描件.pdf", page=1)
    assert "第一页扫描文字" in r1["content"]
    r2 = _read(seeded, "技术部/扫描件.pdf", page=2)
    assert "第二页扫描文字" in r2["content"]
    assert "第一页扫描文字" not in r2["content"]


# ---- ③ 内嵌图 OCR 段落入所属页 + search 命中编号 ----
def test_embedded_ocr_paragraph_and_search(seeded, monkeypatch):
    _mock_ocr(monkeypatch, text="证书编号：CERT-2026-0001")
    docx = _docx_with_media([("image1.png", _png_bytes())])
    doc_id = _upload(seeded, "图文.docx", docx)
    with session_scope() as session:
        assert session.get(Document, doc_id).status == "ready"
    # OOXML 独立编号空间：文本 page=1，OCR 段落 page=2（text_page_count + index）
    r = _read(seeded, "技术部/图文.docx", page=2)
    assert "OCR 提取" in r["content"]
    assert "CERT-2026-0001" in r["content"]
    hits = _search(seeded, "CERT-2026-0001")
    assert any(h["path"] == "技术部/图文.docx" for h in hits["matches"])


# ---- ④ 单图失败段落标注「OCR 失败」、文档仍 ready ----
def test_embedded_ocr_failure_marked(seeded, monkeypatch):
    import docspace.ocr as ocr_mod
    calls = {"n": 0}

    def fake(image_bytes: bytes) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("mock 单图失败")
        return "第二张图文字"

    monkeypatch.setattr(ocr_mod, "ocr_text", fake)
    docx = _docx_with_media([("image1.png", _png_bytes()),
                             ("image2.png", _png_bytes())])
    doc_id = _upload(seeded, "混排.docx", docx)
    with session_scope() as session:
        assert session.get(Document, doc_id).status == "ready"  # 单图失败不阻断
    # OOXML 独立编号空间：文本 page=1，图1 page=2，图2 page=3
    r = _read(seeded, "技术部/混排.docx", page=2)
    assert "OCR 失败" in r["content"]
    r2 = _read(seeded, "技术部/混排.docx", page=3)
    assert "第二张图文字" in r2["content"]


# ---- ⑤ 视觉 API 未配置不影响 OCR（conftest 已清空 vision 配置）----
def test_ocr_without_vision_api(seeded, monkeypatch):
    from docspace.config import settings
    assert not settings.vision_api_key  # conftest 默认清空
    _mock_ocr(monkeypatch, text="无视觉也识别")
    doc_id = _upload(seeded, "纯图.png", _png_bytes())
    with session_scope() as session:
        doc = session.get(Document, doc_id)
        assert doc.status == "ready"
        views = session.query(ReadableView).filter(
            ReadableView.document_id == doc.id).all()
        assert views[0].source_type == "ocr"
    r = _read(seeded, "技术部/纯图.png", page=1)
    assert "无视觉也识别" in r["content"]


# ---- R4-3: OOXML 独立编号空间——OCR 段落不与文本页混合 ----
def test_ooxml_ocr_not_mixed_with_text_page(seeded, monkeypatch):
    """DOCX 文本页(page=1)不含 OCR 标记，OCR 段落在独立页(page>=2)。"""
    _mock_ocr(monkeypatch, text="证书编号：CERT-2026-0001")
    docx = _docx_with_media([("image1.png", _png_bytes())])
    doc_id = _upload(seeded, "图文分离.docx", docx)
    with session_scope() as session:
        assert session.get(Document, doc_id).status == "ready"
    # page=1 是纯文本页，不应包含 OCR 标记
    r1 = _read(seeded, "技术部/图文分离.docx", page=1)
    assert "文档正文" in r1["content"]
    assert "OCR 提取" not in r1["content"]
    assert "OCR 失败" not in r1["content"]
    # page=2 是 OCR 段落页
    r2 = _read(seeded, "技术部/图文分离.docx", page=2)
    assert "OCR 提取" in r2["content"]
    assert "CERT-2026-0001" in r2["content"]
