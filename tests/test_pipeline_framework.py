from docspace.pipeline import Extraction, extract


def test_unsupported_format_returns_none():
    assert extract("xyz", b"whatever") is None


def test_txt_not_handled_by_pipeline():
    # txt/md 走 M1 的 native_text 路径，pipeline 不接管
    assert extract("txt", b"hello") is None
    assert extract("md", b"# hi") is None


def test_known_format_dispatches():
    # pdf/docx/pptx/xlsx 已注册分发；子模块未实现前返回 None 不抛错
    for fmt in ("pdf", "docx", "pptx", "xlsx"):
        assert extract(fmt, b"") is None
