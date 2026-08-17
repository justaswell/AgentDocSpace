import io

from docspace.pipeline import Extraction, Page


def extract(data: bytes) -> Extraction:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    pages: list[Page] = []
    for i, slide in enumerate(prs.slides, start=1):
        chunks: list[str] = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                t = shape.text_frame.text.strip()
                if t:
                    chunks.append(t)
            elif shape.has_table:
                for row in shape.table.rows:
                    cells = [c.text.strip() for c in row.cells]
                    chunks.append("| " + " | ".join(cells) + " |")
        text = "\n".join(chunks).rstrip()
        if text:
            text += "\n"
        pages.append(Page(page=i, text=text))
    if not pages:
        raise ValueError("PPT 无幻灯片")
    return Extraction(pages=pages, source_type="extracted", confidence=1.0)
