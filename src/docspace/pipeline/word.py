import io

from docspace.pipeline import PAGE_LINES, Extraction, Page


def extract(data: bytes) -> Extraction:
    import mammoth

    result = mammoth.convert_to_markdown(io.BytesIO(data))
    lines = (result.value or "").split("\n")
    pages: list[Page] = []
    for i in range(0, len(lines), PAGE_LINES):
        chunk = lines[i:i + PAGE_LINES]
        text = "\n".join(chunk).rstrip()
        if text:
            text += "\n"
        pages.append(Page(page=len(pages) + 1, text=text))
    return Extraction(pages=pages, source_type="extracted", confidence=1.0)
