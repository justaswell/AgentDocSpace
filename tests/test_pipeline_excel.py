import io

from openpyxl import Workbook

from docspace.pipeline import extract


def _minimal_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "人员表"
    ws.append(["姓名", "部门"])
    ws.append(["张三", "技术部"])
    ws2 = wb.create_sheet("项目")
    ws2.append(["项目", "状态"])
    ws2.append(["A", "进行中"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_xlsx_sheets_as_pages():
    result = extract("xlsx", _minimal_xlsx())
    assert result is not None
    assert len(result.pages) == 2
    assert "人员表" in result.pages[0].text
    assert "| 姓名 | 部门 |" in result.pages[0].text
    assert "| 张三 | 技术部 |" in result.pages[0].text
    assert result.source_type == "extracted"


def test_xlsx_bad_data():
    assert extract("xlsx", b"not xlsx") is None
