"""格式总清单（唯一事实来源）。

本模块是「支持哪些格式」的唯一出处：上传校验、解析分发、图片资产、资源直出
白名单、前端提示都从这里取。

为什么要有这个模块：历史上同一份清单散落在 6 处（services.TEXT_FORMATS /
services._IMAGE_FORMATS / pipeline._HANDLERS / qualifications._IMAGE_FORMATS /
admin 深度解析白名单 / services.extract_images 分支），已经导致过一次实际不一致
——`services` 不认 `.tif` 而 `qualifications` 认，用户上传 `.tif` 后文档永远停在
pending 且没有任何提示。清单收敛到本文件后，新增格式只需改一处。

术语：
- 位图（BITMAP）：纯像素，浏览器只会当图片渲染 → 可以通过 /assets/ 直出
- 矢量（VECTOR）：文本式矢量图，浏览器会当「网页」执行其脚本 → **禁止直出**，
  必须转成位图后再入库（见 pipeline/vector.py）
"""

# 原生文本：不进解析管线，视图文件 = 原始文本（services._ingest_native_text）
NATIVE_TEXT = {"txt", "md"}

# 位图：可安全直出（/assets/ 白名单 = 本集合）
BITMAP = {"png", "jpg", "jpeg", "webp", "gif", "bmp", "tiff", "tif"}

# 矢量：可携带脚本，禁止直出，一律先转位图
VECTOR = {"svg", "emf", "wmf"}

# 允许作为「文档」上传的矢量格式。
# svg 放开（清单 2026-09：管理后台需要支持上传矢量资质文件）；
# emf/wmf 是 Windows 图元文件，浏览器无法显示且无文本层，仅支持作为文档内嵌图被提取。
UPLOADABLE_VECTOR = {"svg"}

# 需要光栅化（矢量 → PNG）才能给浏览器 / OCR / 视觉模型使用
NEEDS_RASTER = VECTOR

# OOXML：zip 容器，直接解析（docx→mammoth / pptx→python-pptx / xlsx→openpyxl）
OOXML = {"docx", "pptx", "xlsx"}

# 老格式：经 LibreOffice 无头转换后走同源解析器
LEGACY = {"doc", "ppt", "xls"}

PDF = {"pdf"}

# 图片文档：文档本身就是一张图（含 svg 矢量文档）
IMAGE_DOC = BITMAP | UPLOADABLE_VECTOR

# 允许作为文档上传的全部格式（上传校验白名单）
UPLOADABLE = NATIVE_TEXT | IMAGE_DOC | OOXML | LEGACY | PDF

# 允许通过 /assets/ 直出的格式（位图；矢量转换后以 png 入库，因此不会出现在这里）
SERVABLE = BITMAP


def of(path: str) -> str:
    """从路径/文件名取小写扩展名（无扩展名返回空串）。"""
    return path.rsplit(".", 1)[-1].lower() if "." in path else ""


def supported_hint() -> str:
    """给用户看的支持格式说明（报错文案复用）。"""
    return ("pdf / Word(docx, doc) / Excel(xlsx, xls) / PPT(pptx, ppt) / "
            "文本(txt, md) / 图片(png, jpg, jpeg, webp, gif, bmp, tiff, tif, svg)")
