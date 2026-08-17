from docspace.pipeline import extract


def _minimal_pdf(pages: list[bytes]) -> bytes:
    """构造最小可读 PDF：每页一个文本串。"""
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


def test_pdf_two_pages():
    data = _minimal_pdf([b"Hello Page One", b"Second Page Content"])
    result = extract("pdf", data)
    assert result is not None
    assert [p.page for p in result.pages] == [1, 2]
    assert "Hello Page One" in result.pages[0].text
    assert "Second Page Content" in result.pages[1].text
    assert result.source_type == "extracted"
    assert result.confidence == 1.0


def test_pdf_bad_data():
    assert extract("pdf", b"%PDF-not-valid") is None  # 解析失败由框架转 None
