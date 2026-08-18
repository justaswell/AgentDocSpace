"""RapidOCR 文字层（R3 改动 1）：本地 OCR，秒级，与 VLM 语义层分层。

- 模块级单例：首次调用加载模型（~100MB，数秒），之后进程内复用
- `ocr_text(image_bytes) -> str`：识别图片，多行按行序拼接（\n 分隔）
- 依赖缺失 / 模型加载失败 / 识别失败 → 抛异常；调用方走降级
  （文档 pending + 提示，与视觉未配置同构的降级路径）
- 无网络依赖、无 API 费用；视觉 API 未配置不影响本链路
"""

_engine = None


def _get_engine():
    """RapidOCR 引擎单例（延迟加载：首次调用才 import/加载模型）。"""
    global _engine
    if _engine is not None:
        return _engine
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as e:  # 依赖未安装
        raise RuntimeError(
            "RapidOCR 未安装（pip install rapidocr_onnxruntime），无法执行 OCR，"
            "文档保持 pending；可安装后重试或使用 describe 查看原图") from e
    try:
        _engine = RapidOCR()
    except Exception as e:  # 模型加载失败（文件损坏/系统库缺失等）
        raise RuntimeError(
            f"RapidOCR 模型加载失败（{type(e).__name__}: {e}），无法执行 OCR，"
            "文档保持 pending；可检查 libgomp 系统依赖后重试") from e
    return _engine


def ocr_text(image_bytes: bytes) -> str:
    """OCR 识别图片，返回按行序拼接的文本（行间 \n 分隔）。

    识别为空（无文字/纯图形）返回空字符串；依赖缺失/加载失败/推理异常
    抛异常（调用方降级，文档保持 pending 或段落标注失败）。
    """
    import io

    import numpy as np
    from PIL import Image

    engine = _get_engine()
    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    result, _ = engine(np.array(img))
    if not result:
        return ""
    lines = []
    for item in result:
        text = item[1]
        if text and str(text).strip():
            lines.append(str(text).strip())
    return "\n".join(lines)
