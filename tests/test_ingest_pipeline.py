import io
import zipfile

import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, ReadableView
from docspace.seed import seed_demo
from docspace.services import ingest_document, read_doc, stat_doc


@pytest.fixture()
def keys(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        return seed_demo(session)


def _minimal_pdf() -> bytes:
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    text = b"PDF Report Content"
    n = 1
    stream = b"BT /F1 12 Tf 72 720 Td (" + text + b") Tj ET"
    offsets.append(len(out))
    out += b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
    offsets.append(len(out))
    out += b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
    offsets.append(len(out))
    out += b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >>\nendobj\n"
    offsets.append(len(out))
    out += f"4 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(offsets) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += b"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n" + str(xref).encode() + b"\n%%EOF\n"
    return bytes(out)


def _minimal_docx() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   "</Relationships>")
        paras = "<w:p><w:r><w:t>Word 文档说明</w:t></w:r></w:p>"
        z.writestr("word/document.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   f"<w:body>{paras}</w:body></w:document>")
    return buf.getvalue()


def _minimal_pptx() -> bytes:
    from pptx import Presentation
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "方案汇报"
    slide.placeholders[1].text = "要点一"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _minimal_xlsx() -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "预算"
    ws.append(["科目", "金额"])
    ws.append(["差旅", "1000"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.mark.parametrize("rel_path,full_path,data_factory", [
    ("报告.pdf", "技术部/报告.pdf", _minimal_pdf),
    ("说明.docx", "技术部/说明.docx", _minimal_docx),
    ("汇报.pptx", "技术部/汇报.pptx", _minimal_pptx),
    ("预算.xlsx", "技术部/预算.xlsx", _minimal_xlsx),
])
def test_ingest_supported_format(keys, rel_path, full_path, data_factory):
    with session_scope() as session:
        tech = session.query(Department).filter(Department.name == "技术部").first()
        doc = ingest_document(session, keys["tenant_id"], tech.id, rel_path,
                              rel_path.split("/")[-1], data_factory())
        assert doc.status == "ready"
        views = session.query(ReadableView).filter(ReadableView.document_id == doc.id).all()
        assert views and all(v.source_type == "extracted" for v in views)
        info = stat_doc(session, resolve_api_key(keys["tech_key"]), full_path)
        assert info["status"] == "ready"
        assert info["source_type"] == "extracted"
        result = read_doc(session, resolve_api_key(keys["tech_key"]), full_path)
        assert result["content"]
        assert result["source_type"] == "extracted"


def test_ingest_unknown_format_rejected(keys):
    """清单 2026-09：不支持的格式在上传入口**直接拒绝**。

    原行为是「收下 + 写对象存储 + 永远停在 pending」，用户只看到一直没就绪、
    不知道原因；现改为抛 ValueError（由上传接口转成该文件的 error 条目）。
    """
    from docspace.models import Document

    with session_scope() as session:
        tech = session.query(Department).filter(Department.name == "技术部").first()
        with pytest.raises(ValueError, match="不支持的格式"):
            ingest_document(session, keys["tenant_id"], tech.id, "weird.xyz",
                            "weird.xyz", b"data")
        # 拒绝要彻底：不落库（对象存储同理，写入发生在白名单校验之后）
        assert session.query(Document).filter(Document.path == "weird.xyz").count() == 0
