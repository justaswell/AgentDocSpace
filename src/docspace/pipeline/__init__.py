"""M2 归一化管线：格式 → 页列表 → 可读视图。"""
import logging
from dataclasses import dataclass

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


_HANDLERS = {
    "pdf": _pdf,
    "docx": _word,
    "pptx": _ppt,
    "xlsx": _excel,
    "doc": _libreoffice,
    "ppt": _libreoffice,
    "xls": _libreoffice,
    # M10 D3 图片文档：VLM 转述（transcribe 回调由 services 注入）
    "png": _image, "jpg": _image, "jpeg": _image,
    "webp": _image, "gif": _image, "bmp": _image, "tiff": _image,
}
