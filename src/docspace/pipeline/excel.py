import io

from docspace.pipeline import Extraction, Page


def extract(data: bytes) -> Extraction:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    pages: list[Page] = []
    try:
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                continue
            lines = [f"## 工作表: {ws.title}", ""]
            header = rows[0]
            lines.append("| " + " | ".join(str(c) if c is not None else "" for c in header) + " |")
            lines.append("| " + " | ".join("---" for _ in header) + " |")
            for row in rows[1:]:
                lines.append("| " + " | ".join(str(c) if c is not None else "" for c in row) + " |")
            text = "\n".join(lines).rstrip() + "\n"
            pages.append(Page(page=len(pages) + 1, text=text))
    finally:
        wb.close()
    if not pages:
        raise ValueError("Excel 无工作表")
    return Extraction(pages=pages, source_type="extracted", confidence=1.0)
