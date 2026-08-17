"""M2 归一化管线：格式 → 页列表 → 可读视图。"""
from dataclasses import dataclass

# 无自然页的格式（Word/Excel）按行数分页；PDF/PPT 用自身页结构
PAGE_LINES = 100


@dataclass
class Page:
    page: int
    text: str


@dataclass
class Extraction:
    pages: list[Page]
    source_type: str = "extracted"
    confidence: float = 1.0
    note: str | None = None


def extract(fmt: str, data: bytes) -> Extraction | None:
    """按格式分发解析；返回 None 表示格式不受支持或解析失败（文档保持 pending）。"""
    handler = _HANDLERS.get(fmt)
    if handler is None:
        return None
    try:
        return handler(fmt, data)
    except Exception:
        # 解析失败不丢原文件：由 ingest 保持 pending/failed，异常不外抛
        return None


def _pdf(fmt: str, data: bytes) -> Extraction:
    from docspace.pipeline import pdf
    return pdf.extract(data)


def _word(fmt: str, data: bytes) -> Extraction:
    from docspace.pipeline import word
    return word.extract(data)


def _ppt(fmt: str, data: bytes) -> Extraction:
    from docspace.pipeline import ppt
    return ppt.extract(data)


def _excel(fmt: str, data: bytes) -> Extraction:
    from docspace.pipeline import excel
    return excel.extract(data)


def _libreoffice(fmt: str, data: bytes) -> Extraction:
    from docspace.pipeline import libreoffice
    return libreoffice.extract(data, fmt)


_HANDLERS = {
    "pdf": _pdf,
    "docx": _word,
    "pptx": _ppt,
    "xlsx": _excel,
    "doc": _libreoffice,
    "ppt": _libreoffice,
    "xls": _libreoffice,
}
