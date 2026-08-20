"""图片格式文档（png/jpg/jpeg/webp/gif/bmp/tiff）：RapidOCR 本地识别 → 文本视图（R3）。

R3 修订：由 VLM 转述（M10 D3）改为本地 RapidOCR——免费、秒级、无网络依赖，
视觉 API 未配置不影响本链路。OCR 依赖缺失/加载失败/识别异常 → 返回 None →
文档保持 pending（D8 降级，与视觉未配置同构，原文件保留）。
transcribe 参数保留兼容（调用方不再注入；深度解析（VLM）走
services.transcribe_document / scripts.transcribe_images）。
"""
import logging

from docspace.pipeline import Extraction, Page

_logger = logging.getLogger("docspace.qualification")


def extract(fmt: str, data: bytes, transcribe=None) -> Extraction | None:
    """图片文档 OCR：RapidOCR 识别 → Extraction(source_type="ocr", confidence=1.0)。

    识别为空（纯图形无文字）也返回 Extraction（空文本视图），文档 ready。
    """
    from docspace.ocr import ocr_text

    try:
        text = ocr_text(data)
    except Exception as e:
        _logger.warning("[管线-图片] OCR失败: %s", e, exc_info=True)
        return None
    return Extraction(pages=[Page(1, text)], source_type="ocr", confidence=1.0)
