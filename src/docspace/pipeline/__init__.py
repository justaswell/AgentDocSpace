"""M2 归一化管线：格式 → 页列表 → 可读视图。"""
import logging
from dataclasses import dataclass

from docspace import formats

_logger = logging.getLogger("docspace.qualification")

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


def extract(fmt: str, data: bytes, transcribe=None) -> Extraction | None:
    """按格式分发解析；返回 None 表示格式不受支持或解析失败（文档保持 pending）。

    transcribe 仅图片格式使用（M10 D3）：由 services 注入带 session 的 VLM
    转述回调 (data, mime) -> str | None；其余格式忽略该参数。
    """
    handler = _HANDLERS.get(fmt)
    if handler is None:
        return None
    try:
        return handler(fmt, data, transcribe)
    except Exception as e:
        # 解析失败不丢原文件：由 ingest 保持 pending/failed，异常不外抛
        _logger.warning("[管线] fmt=%s 解析失败: %s", fmt, e, exc_info=True)
        return None


def _pdf(fmt: str, data: bytes, transcribe=None) -> Extraction:
    from docspace.pipeline import pdf
    return pdf.extract(data)


def _word(fmt: str, data: bytes, transcribe=None) -> Extraction:
    from docspace.pipeline import word
    return word.extract(data)


def _ppt(fmt: str, data: bytes, transcribe=None) -> Extraction:
    from docspace.pipeline import ppt
    return ppt.extract(data)


def _excel(fmt: str, data: bytes, transcribe=None) -> Extraction:
    from docspace.pipeline import excel
    return excel.extract(data)


def _libreoffice(fmt: str, data: bytes, transcribe=None) -> Extraction:
    from docspace.pipeline import libreoffice
    return libreoffice.extract(data, fmt)


def _image(fmt: str, data: bytes, transcribe=None) -> Extraction | None:
    from docspace.pipeline import image
    return image.extract(fmt, data, transcribe)


# 分发表由 formats.py 的格式清单生成（清单唯一出处，避免两处手工维护漂移）：
# pdf→pdfplumber；docx/pptx/xlsx→各自解析器；doc/ppt/xls→LibreOffice 转换后同源解析；
# 位图 + svg→图片链路（svg 先转位图再 OCR，见 pipeline/image.py）。
_HANDLERS = {
    **{f: _pdf for f in formats.PDF},
    "docx": _word,
    "pptx": _ppt,
    "xlsx": _excel,
    **{f: _libreoffice for f in formats.LEGACY},
    **{f: _image for f in formats.IMAGE_DOC},
}
