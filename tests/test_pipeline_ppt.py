import io

from pptx import Presentation

from docspace.pipeline import extract


def _minimal_pptx() -> bytes:
    prs = Presentation()
    slide1 = prs.slides.add_slide(prs.slide_layouts[1])  # 标题+内容
    slide1.shapes.title.text = "第一页标题"
    slide1.placeholders[1].text = "第一页正文"
    slide2 = prs.slides.add_slide(prs.slide_layouts[1])
    slide2.shapes.title.text = "第二页标题"
    slide2.placeholders[1].text = "第二页正文"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def test_pptx_pages():
    result = extract("pptx", _minimal_pptx())
    assert result is not None
    assert len(result.pages) == 2
    assert "第一页标题" in result.pages[0].text
    assert "第二页正文" in result.pages[1].text
    assert result.source_type == "extracted"


def test_pptx_bad_data():
    assert extract("pptx", b"not pptx") is None
