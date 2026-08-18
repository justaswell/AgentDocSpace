"""M8 原图提取测试（方案 2026-08-18-image-extraction-test-design 4.2 用例 T1–T8）。

T1 图片文档直取 ｜ T2 PDF 内嵌图 ｜ T3 docx 图文混排 ｜ T4 pptx/xlsx
T5 老格式 doc ｜ T6 边界（无图/损坏/超限截断）｜ T7 上下文顺序 ｜ T8 权限
"""
import hashlib
import io
import zipfile

import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Document, DocumentAsset
from docspace.seed import seed_demo
from docspace.services import extract_images, ingest_document
from docspace.storage import get_storage


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _png_bytes(w=40, h=30, color=(30, 120, 200)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "PNG")
    return buf.getvalue()


def _jpg_bytes(w=40, h=30, color=(200, 30, 30)) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, "JPEG", quality=90)
    return buf.getvalue()


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
    return keys


def _upload(keys, name: str, data: bytes) -> int:
    """上传到 技术部（user 可见部门），返回 doc.id。"""
    with session_scope() as session:
        tech = session.query(Department).filter(Department.name == "技术部").first()
        doc = ingest_document(session, keys["tenant_id"], tech.id, name, name, data)
        return doc.id


def _asset_rows(doc_id: int) -> list[DocumentAsset]:
    with session_scope() as session:
        return (session.query(DocumentAsset)
                .filter(DocumentAsset.document_id == doc_id)
                .order_by(DocumentAsset.index).all())


def _minimal_docx_with_media(media: dict[str, bytes], rels: list[tuple[str, str]] | None = None
                             ) -> bytes:
    """最小 docx：document.xml 引用 rels 里的图片（drawing），media 文件原样打包。"""
    buf = io.BytesIO()
    rels_xml = ""
    for i, (rid, target) in enumerate(rels or [], 1):
        rels_xml += (f'<Relationship Id="{rid}" '
                     f'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" '
                     f'Target="{target}"/>')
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
        z.writestr("word/_rels/document.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   f"{rels_xml}</Relationships>")
        drawing = ('<w:p><w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
                   '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                   '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                   '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                   '<pic:blipFill><a:blip r:embed="RID"/></pic:blipFill>'
                   "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>")
        paras = ['<w:p><w:r><w:t>第一段文字</w:t></w:r></w:p>',
                 drawing.replace("RID", "rIdImg1"),
                 '<w:p><w:r><w:t>第二段文字</w:t></w:r></w:p>',
                 drawing.replace("RID", "rIdImg2")]
        body = "".join(paras)
        z.writestr("word/document.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                   f"<w:body>{body}</w:body></w:document>")
        for name, data in media.items():
            z.writestr(f"word/media/{name}", data)
    return buf.getvalue()


# ---- T1 图片文档直取 ----
@pytest.mark.parametrize("fmt,data", [
    ("png", _png_bytes()),
    ("jpg", _jpg_bytes()),
    ("webp", b"RIFF-fake-webp-content"),
])
def test_t1_image_doc_direct(seeded, fmt, data):
    doc_id = _upload(seeded, f"证书.{fmt}", data)
    with session_scope() as session:
        r = extract_images(session, resolve_api_key(seeded["tech_key"]),
                           f"技术部/证书.{fmt}")
    assert len(r["images"]) == 1
    img = r["images"][0]
    assert img["index"] == 1 and img["page"] == 1
    assert img["format"] == fmt and img["mime"].startswith("image/")
    # M10 D1：url 为签名访问 URL（10 分钟时效），非 None
    assert img["url"] and img["url"].startswith("http") and "token=" in img["url"]
    assert _md5(get_storage().get(seeded["tenant_id"],
                                  f"assets/{doc_id}/0001.{fmt}")) == _md5(data)
    rows = _asset_rows(doc_id)
    assert len(rows) == 1 and rows[0].page == 1


# ---- T2 PDF 内嵌图 ----
def _pdf_with_images(jpg: bytes, per_page=1, pages=2) -> bytes:
    from fpdf import FPDF
    pdf = FPDF()
    for p in range(pages):
        pdf.add_page()
        for k in range(per_page):
            pdf.image(io.BytesIO(jpg), x=10 + k * 70, y=10, w=60)
    return pdf.output()


def test_t2_pdf_embedded_images(seeded):
    jpg = _jpg_bytes()
    data = _pdf_with_images(jpg, per_page=1, pages=2)
    doc_id = _upload(seeded, "合同扫描.pdf", data)
    with session_scope() as session:
        r = extract_images(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/合同扫描.pdf")
    assert r["truncated"] is False and r["note"] is None
    assert len(r["images"]) == 2
    assert [i["page"] for i in r["images"]] == [1, 2]  # 真实页码
    for i, img in enumerate(r["images"], 1):
        assert img["format"] == "jpg"
        stored = get_storage().get(seeded["tenant_id"], f"assets/{doc_id}/{i:04d}.jpg")
        assert _md5(stored) == _md5(jpg)  # JPEG 字节级无损


def test_t2_pdf_no_images(seeded):
    from docspace.pipeline import pdf as _  # noqa: F401  构造无图 PDF
    minimal = bytearray(b"%PDF-1.4\n")
    stream = b"BT /F1 12 Tf 72 720 Td (no images) Tj ET"
    offsets = []
    for i in range(1):
        n = 1 + i * 4
        catalog = b"<< /Type /Catalog /Pages 2 0 R >>"
        pages_obj = b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>"
        offsets.append(len(minimal))
        minimal += f"{n} 0 obj\n".encode() + catalog + b"\nendobj\n"
        offsets.append(len(minimal))
        minimal += f"{n + 1} 0 obj\n".encode() + pages_obj + b"\nendobj\n"
        offsets.append(len(minimal))
        minimal += (f"{n + 2} 0 obj\n<< /Type /Page /Parent 2 0 R "
                    f"/MediaBox [0 0 612 792] /Contents {n + 3} 0 R >>\nendobj\n").encode()
        offsets.append(len(minimal))
        minimal += (f"{n + 3} 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode()
                    + stream + b"\nendstream\nendobj\n")
    xref = len(minimal)
    minimal += f"xref\n0 {len(offsets) + 1}\n".encode()
    minimal += b"0000000000 65535 f \n"
    for off in offsets:
        minimal += f"{off:010d} 00000 n \n".encode()
    minimal += (b"trailer\n<< /Size " + str(len(offsets) + 1).encode()
                + b" /Root 1 0 R >>\nstartxref\n" + str(xref).encode() + b"\n%%EOF\n")
    _upload(seeded, "无图.pdf", bytes(minimal))
    with session_scope() as session:
        r = extract_images(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/无图.pdf")
    assert r["images"] == [] and r["truncated"] is False
    assert "未提取到内嵌图片" in r["note"]


# ---- T3 docx 图文混排 ----
def test_t3_docx_images(seeded):
    img1, img2 = _png_bytes(color=(10, 200, 10)), _png_bytes(color=(200, 10, 200))
    data = _minimal_docx_with_media(
        {"image1.png": img1, "image2.png": img2},
        rels=[("rIdImg1", "media/image1.png"), ("rIdImg2", "media/image2.png")])
    doc_id = _upload(seeded, "技术方案.docx", data)
    with session_scope() as session:
        r = extract_images(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/技术方案.docx")
    assert len(r["images"]) == 2
    for i, img in enumerate(r["images"], 1):
        assert img["format"] == "png" and img["page"] == i
        assert _md5(get_storage().get(seeded["tenant_id"],
                                      f"assets/{doc_id}/{i:04d}.png")) == _md5(
            img1 if i == 1 else img2)


# ---- T4 pptx / xlsx ----
def test_t4_pptx_images(seeded):
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    # 两张不同内容的图（python-pptx 按内容哈希去重，相同图只存一份 media）
    for color in [(200, 10, 10), (10, 200, 10)]:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.shapes.add_picture(io.BytesIO(_png_bytes(color=color)),
                                 Inches(1), Inches(1))
    buf = io.BytesIO()
    prs.save(buf)
    _upload(seeded, "汇报.pptx", buf.getvalue())
    with session_scope() as session:
        r = extract_images(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/汇报.pptx")
    assert len(r["images"]) == 2
    assert all(i["format"] == "png" for i in r["images"])


def test_t4_xlsx_images(seeded):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    from openpyxl.drawing.image import Image as XLImage
    png = io.BytesIO(_png_bytes())
    ws.add_image(XLImage(png), "B2")
    buf = io.BytesIO()
    wb.save(buf)
    _upload(seeded, "台账.xlsx", buf.getvalue())
    with session_scope() as session:
        r = extract_images(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/台账.xlsx")
    assert len(r["images"]) == 1 and r["images"][0]["format"] == "png"


# ---- T5 老格式 doc（LibreOffice 构造真实 .doc）----
def test_t5_legacy_doc(seeded):
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    if shutil.which("soffice") is None:
        pytest.skip("未安装 LibreOffice，无法构造/转换老格式 doc")
    docx = _minimal_docx_with_media(
        {"image1.png": _png_bytes(color=(1, 1, 200))},
        rels=[("rIdImg1", "media/image1.png")])
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "in.docx").write_bytes(docx)
        subprocess.run(
            ["soffice", f"-env:UserInstallation=file://{tmp / 'profile'}",
             "--headless", "--convert-to", "doc", "--outdir", str(tmp),
             str(tmp / "in.docx")],
            check=True, capture_output=True, timeout=120)
        doc_bytes = (tmp / "in.doc").read_bytes()
    assert doc_bytes[:8] != b"PK\x03\x04"  # 确认是老格式 OLE2 而非 zip
    doc_id = _upload(seeded, "老合同.doc", doc_bytes)
    with session_scope() as session:
        r = extract_images(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/老合同.doc")
    assert len(r["images"]) == 1
    assert r["images"][0]["format"] == "png"
    assert _md5(get_storage().get(seeded["tenant_id"],
                                  f"assets/{doc_id}/0001.png")) == _md5(
        _png_bytes(color=(1, 1, 200)))


# ---- T6 边界 ----
def test_t6_no_images_docx(seeded):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<w:document/>")
    _upload(seeded, "纯文字.docx", buf.getvalue())
    with session_scope() as session:
        r = extract_images(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/纯文字.docx")
    assert r["images"] == [] and r["truncated"] is False
    assert "未提取到内嵌图片" in r["note"]


def test_t6_corrupt_docx_doc_unchanged(seeded):
    doc_id = _upload(seeded, "损坏.docx", b"this is not a zip file")
    with session_scope() as session:
        with pytest.raises(Exception):
            extract_images(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/损坏.docx")
        doc = session.get(Document, doc_id)
        assert doc.status == "pending"  # 提取失败不改变文档状态
        assert session.query(DocumentAsset).count() == 0  # 无脏元数据


def test_t6_truncate_by_count(seeded, monkeypatch):
    import docspace.services as svc
    monkeypatch.setattr(svc, "MAX_ASSETS", 1)
    data = _minimal_docx_with_media(
        {"image1.png": _png_bytes(), "image2.png": _png_bytes()},
        rels=[("rIdImg1", "media/image1.png"), ("rIdImg2", "media/image2.png")])
    doc_id = _upload(seeded, "多图.docx", data)
    with session_scope() as session:
        r = extract_images(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/多图.docx")
    assert r["truncated"] is True and len(r["images"]) == 1
    assert "截断" in r["note"]
    assert len(_asset_rows(doc_id)) == 1


def test_t6_truncate_by_bytes(seeded, monkeypatch):
    import docspace.services as svc
    # 单张 PNG（400x300 ≈ 数百字节）即超 100B 总限 → 截断为 0 张并标注
    monkeypatch.setattr(svc, "MAX_ASSET_BYTES", 100)
    data = _minimal_docx_with_media(
        {"image1.png": _png_bytes(400, 300), "image2.png": _png_bytes(400, 300)},
        rels=[("rIdImg1", "media/image1.png"), ("rIdImg2", "media/image2.png")])
    doc_id = _upload(seeded, "大图.docx", data)
    with session_scope() as session:
        r = extract_images(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/大图.docx")
    assert r["truncated"] is True and r["images"] == []
    assert "截断" in r["note"]
    assert _asset_rows(doc_id) == []  # 无任何资产落盘


def test_t6_reextract_rebuilds(seeded):
    """重复提取重建：先 2 张；文档内容更新后（对象存储原文件变更）再提取 → 资产同步为新内容。"""
    data = _minimal_docx_with_media(
        {"image1.png": _png_bytes(color=(1, 1, 200)), "image2.png": _png_bytes(color=(2, 2, 200))},
        rels=[("rIdImg1", "media/image1.png"), ("rIdImg2", "media/image2.png")])
    doc_id = _upload(seeded, "版本.docx", data)
    with session_scope() as session:
        user = resolve_api_key(seeded["tech_key"])
        assert len(extract_images(session, user, "技术部/版本.docx")["images"]) == 2
    # 模拟文档更新：同 path 内容被替换（对象存储 docs/{id} 换成 1 张图的版本）
    data2 = _minimal_docx_with_media(
        {"image9.png": _png_bytes(color=(9, 9, 200))},
        rels=[("rIdImg1", "media/image9.png")])
    with session_scope() as session:
        tech = session.query(Department).filter(Department.name == "技术部").first()
        doc = session.query(Document).filter(
            Document.department_id == tech.id, Document.path == "版本.docx").first()
        doc.size_bytes = len(data2)
        get_storage().put(seeded["tenant_id"], f"docs/{doc.id}", data2)
        session.commit()
        r = extract_images(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/版本.docx")
    assert len(r["images"]) == 1 and r["images"][0]["format"] == "png"
    assert len(_asset_rows(doc_id)) == 1  # 旧资产已重建，无残留


# ---- T7 上下文：两段文字夹一张图，提取顺序与原文位置对应 ----
def test_t7_order_matches_document(seeded):
    img_a, img_b = _png_bytes(color=(9, 9, 9)), _png_bytes(color=(8, 8, 8))
    # document.xml：文字 → image1 → 文字 → image2（media 数字顺序 = 文中出现顺序）
    data = _minimal_docx_with_media(
        {"image1.png": img_a, "image2.png": img_b},
        rels=[("rIdImg1", "media/image1.png"), ("rIdImg2", "media/image2.png")])
    _upload(seeded, "图文上下文.docx", data)
    with session_scope() as session:
        r = extract_images(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/图文上下文.docx")
    assert [i["page"] for i in r["images"]] == [1, 2]  # 与文档内顺序对应
    with session_scope() as session:
        from docspace.models import Document as D
        tech = session.query(Department).filter(Department.name == "技术部").first()
        d = session.query(D).filter(D.department_id == tech.id).first()
        rows = (session.query(DocumentAsset)
                .filter(DocumentAsset.document_id == d.id)
                .order_by(DocumentAsset.index).all())
    assert [x.page for x in rows] == [1, 2]
    assert _md5(get_storage().get(seeded["tenant_id"],
                                  f"assets/{d.id}/0001.png")) == _md5(img_a)
    assert _md5(get_storage().get(seeded["tenant_id"],
                                  f"assets/{d.id}/0002.png")) == _md5(img_b)


# ---- T8 权限 ----
def test_t8_permission(seeded):
    _upload(seeded, "技术机密.png", _png_bytes())
    with session_scope() as session:
        with pytest.raises(PermissionError):
            extract_images(session, resolve_api_key(seeded["legal_key"]),
                           "技术部/技术机密.png")
