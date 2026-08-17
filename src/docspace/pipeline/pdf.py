import io

from docspace.pipeline import Extraction, Page


def extract(data: bytes) -> Extraction:
    import pdfplumber

    pages: list[Page] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            text = text.rstrip()
            if text:
                text += "\n"
            pages.append(Page(page=i, text=text))
    if not pages:
        raise ValueError("PDF 无页面")
    return Extraction(pages=pages, source_type="extracted", confidence=1.0)
