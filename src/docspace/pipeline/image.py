"""图片格式文档（png/jpg/jpeg/webp/gif/bmp/tiff/tif/svg）：RapidOCR 本地识别 → 文本视图（R3）。

R3 修订：由 VLM 转述（M10 D3）改为本地 RapidOCR——免费、秒级、无网络依赖，
视觉 API 未配置不影响本链路。OCR 依赖缺失/加载失败/识别异常 → 返回 None →
文档保持 pending（D8 降级，与视觉未配置同构，原文件保留）。

矢量文档（svg，清单 2026-09 起支持上传）：先按声明尺寸转位图
（pipeline/vector.py）再走同一条 OCR 链路——矢量图直接喂 OCR 必然失败。
转不出来 → 返回 None（由 services 判为 failed，原文件仍可下载）。
transcribe 参数保留兼容（调用方不再注入；深度解析（VLM）走
services.transcribe_document / scripts.transcribe_images）。
"""
import logging

from docspace import formats
from docspace.pipeline import Extraction, Page

_logger = logging.getLogger("docspace.qualification")


def extract(fmt: str, data: bytes, transcribe=None) -> Extraction | None:
    """图片文档 OCR：RapidOCR 识别 → Extraction(source_type="ocr", confidence=1.0)。

    识别为空（纯图形无文字）也返回 Extraction（空文本视图），文档 ready。
    矢量图（svg）：先转位图（原尺寸 PNG）再识别。
    """
    from docspace.ocr import ocr_text

    if fmt in formats.NEEDS_RASTER:
        from docspace.pipeline.vector import to_png

        png = to_png(fmt, data)
        if png is None:
            _logger.warning("[管线-图片] 矢量图转位图失败（fmt=%s）→ 放弃该文档", fmt)
            return None
        data = png
    try:
        text = ocr_text(data)
    except Exception as e:
        _logger.warning("[管线-图片] OCR失败: %s", e, exc_info=True)
        return None
    return Extraction(pages=[Page(1, text)], source_type="ocr", confidence=1.0)
