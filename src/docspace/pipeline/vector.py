"""矢量图 → 位图（PNG）：统一转换点 + 安全兜底。

为什么必须转：svg/emf/wmf 是「文本式矢量图」，浏览器把它当网页执行——SVG 里可以
内嵌脚本。一旦这类文件被当作图片资产存下来并通过 /assets/ 签名链接直出（该前缀
免登录，只靠 HMAC token），人直接在浏览器打开链接时脚本就以应用同源执行，
可读走 localStorage 里的后台 JWT。转成 PNG 后浏览器只会当图片渲染，风险从根上消失。

原始上传文件不受影响：对象存储里的原文档始终逐字节保留（可下载），
本模块只作用于「提取出来给浏览器看 / 给模型识别」的那一份。

尺寸策略（清单 2026-09）：**与原始声明尺寸一致，不缩放**。SVG 尺寸取值优先级：
    width/height（pt/pc/mm/cm/in 会换算成像素）→ viewBox 宽高 → 兜底 1024×1024。
声明尺寸非法（≤0 或单边 > MAX_SIDE）视为坏图 → 返回 None（调用方丢弃该图）。

转换后端：svg 优先 cairosvg（可精确指定输出像素尺寸），失败回落 LibreOffice；
emf/wmf 只能用 LibreOffice。两者都不可用 / 转换失败 / 输出不是合法 PNG → None。
"""
import logging
import math
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

_logger = logging.getLogger("docspace.qualification")

# 单边像素上限：超过视为坏图（防止 width="99999999" 这类声明把内存打爆）
MAX_SIDE = 10000
# 解析前输入上限（矢量图正常不超过几 MB）
MAX_INPUT_BYTES = 10 * 1024 * 1024
# 转换产物上限（原尺寸位图可能很大，超过则丢弃）
MAX_OUTPUT_BYTES = 20 * 1024 * 1024
# 读不到任何尺寸声明时的兜底尺寸
FALLBACK_SIZE = (1024, 1024)

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"

# SVG 长度单位 → 像素（按 CSS 96dpi 换算）
_UNIT_PX = {
    "": 1.0, "px": 1.0,
    "pt": 96.0 / 72.0, "pc": 16.0,
    "mm": 96.0 / 25.4, "cm": 96.0 / 2.54, "in": 96.0,
    "q": 96.0 / 101.6,
}

_SVG_TAG_RE = re.compile(rb"<svg\b[^>]*>", re.IGNORECASE | re.DOTALL)
_ATTR_RE = {
    "width": re.compile(rb'\bwidth\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE),
    "height": re.compile(rb'\bheight\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE),
    "viewBox": re.compile(rb'\bviewbox\s*=\s*["\']([^"\']+)["\']', re.IGNORECASE),
}
_LEN_RE = re.compile(
    r"^\s*([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e[+-]?[0-9]+)?)\s*([a-z%]*)\s*$",
    re.IGNORECASE)
# 实体声明（<!ENTITY）是「十亿笑声」类实体炸弹的载荷本体，正常导出工具不会产出 → 直接判坏图
_ENTITY_RE = re.compile(rb"<!ENTITY", re.IGNORECASE)
# DOCTYPE 声明：Illustrator/Inkscape 导出普遍带 `<!DOCTYPE svg PUBLIC ...>`，
# 直接拒绝会误杀正常文件，所以只**剥离**（SVG 不依赖 DTD 即可渲染），
# 这样无论用哪个后端都不可能去抓外部 DTD。
_DOCTYPE_RE = re.compile(rb"<!DOCTYPE[^>]*>", re.IGNORECASE | re.DOTALL)


def sanitize_svg(data: bytes) -> bytes | None:
    """转换前的输入净化：剥离 DOCTYPE，含 ENTITY 声明则判为坏图（返回 None）。"""
    if _ENTITY_RE.search(data):
        return None
    return _DOCTYPE_RE.sub(b"", data)


def _to_px(raw: bytes) -> float | None:
    """把 SVG 长度值换算成像素；百分比/非法值返回 None。"""
    m = _LEN_RE.match(raw.decode("ascii", errors="ignore"))
    if not m:
        return None
    value, unit = float(m.group(1)), m.group(2).lower()
    if unit == "%" or unit not in _UNIT_PX:
        return None
    return value * _UNIT_PX[unit]


def svg_declared_size(data: bytes) -> tuple[int, int] | None:
    """读 SVG 声明的像素尺寸（不做 XML 解析，纯属性扫描，避免解析器攻击面）。

    width/height 齐全 → 直接换算；只有 viewBox → 用 viewBox 宽高；
    width/height 缺失但其一存在且有 viewBox → 按 viewBox 宽高比补齐。
    非有限值、非正尺寸返回 (0, 0)，与「无尺寸声明」的 None 区分。
    """
    m = _SVG_TAG_RE.search(data[:65536])
    if not m:
        return None
    tag = m.group(0)

    w = _to_px(_ATTR_RE["width"].search(tag).group(1)) if _ATTR_RE["width"].search(tag) else None
    h = _to_px(_ATTR_RE["height"].search(tag).group(1)) if _ATTR_RE["height"].search(tag) else None
    if any(v is not None and (not math.isfinite(v) or v <= 0) for v in (w, h)):
        return (0, 0)

    vb = None
    mvb = _ATTR_RE["viewBox"].search(tag)
    if mvb:
        parts = re.split(r"[\s,]+", mvb.group(1).decode("ascii", errors="ignore").strip())
        if len(parts) == 4:
            try:
                nums = [float(p) for p in parts]
            except ValueError:
                nums = []
            if len(nums) == 4:
                if not all(math.isfinite(v) for v in nums) or nums[2] <= 0 or nums[3] <= 0:
                    return (0, 0)
                vb = (nums[2], nums[3])

    if w and h:
        size = (w, h)
    elif vb and (w or h):
        ratio = vb[0] / vb[1]
        if not math.isfinite(ratio) or ratio <= 0:
            return (0, 0)
        size = (w, w / ratio) if w else (h * ratio, h)
    elif vb:
        size = vb
    else:
        return None
    if not all(math.isfinite(v) and 0 < v <= MAX_SIDE for v in size):
        return (0, 0)
    return int(round(size[0])), int(round(size[1]))


def _size_ok(size: tuple[int, int]) -> bool:
    w, h = size
    return 0 < w <= MAX_SIDE and 0 < h <= MAX_SIDE


def _is_png(data: bytes | None) -> bool:
    return bool(data) and data.startswith(_PNG_MAGIC)


def soffice_available() -> bool:
    return shutil.which("soffice") is not None


def cairosvg_available() -> bool:
    try:
        import cairosvg  # noqa: F401
    except Exception:
        return False
    return True


def _via_cairosvg(data: bytes, size: tuple[int, int]) -> bytes | None:
    try:
        import cairosvg
    except Exception:
        return None
    try:
        return cairosvg.svg2png(bytestring=data, output_width=size[0], output_height=size[1])
    except Exception as e:
        _logger.warning("[矢量转换] cairosvg 失败（%s×%s）: %s", size[0], size[1], e)
        return None


def _png_filter_options(size: tuple[int, int] | None) -> str:
    """LibreOffice --convert-to 的 PNG 滤镜参数（指定输出像素尺寸）。"""
    if not size:
        return "png"
    opts = (f'{{"PixelWidth":{{"type":"long","value":{size[0]}}},'
            f'"PixelHeight":{{"type":"long","value":{size[1]}}}}}')
    return f'png:draw_png_Export:{opts}'


def _via_libreoffice(data: bytes, fmt: str, size: tuple[int, int] | None) -> bytes | None:
    """LibreOffice 无头转换 → PNG。先试带尺寸参数，失败再试默认尺寸。"""
    if not soffice_available():
        return None
    for convert_to in ([_png_filter_options(size), "png"] if size else ["png"]):
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmpdir = Path(tmp)
                src = tmpdir / f"input.{fmt}"
                src.write_bytes(data)
                # UserInstallation 指向临时目录：HOME 只读/无 HOME 环境必须显式指定可写目录
                subprocess.run(
                    ["soffice", f"-env:UserInstallation=file://{tmpdir}/lo_profile",
                     "--headless", "--convert-to", convert_to,
                     "--outdir", str(tmpdir), str(src)],
                    check=True, capture_output=True, timeout=120,
                )
                out = tmpdir / "input.png"
                if out.exists():
                    got = out.read_bytes()
                    if _is_png(got):
                        return got
        except Exception as e:
            _logger.warning("[矢量转换] LibreOffice 转换失败（fmt=%s convert-to=%s）: %s",
                            fmt, convert_to, e)
    return None


def to_png(fmt: str, data: bytes) -> bytes | None:
    """矢量图 → PNG 字节；转不出来返回 None（调用方丢弃该图）。

    位图直接原样返回（调用方通常不会传位图进来，这里只为接口完整）。
    """
    fmt = (fmt or "").lower()
    if fmt in ("png", "jpg", "jpeg", "webp", "gif", "bmp", "tiff", "tif"):
        return data
    if fmt not in ("svg", "emf", "wmf"):
        return None
    if not data:
        return None
    if len(data) > MAX_INPUT_BYTES:
        _logger.warning("[矢量转换] 输入过大（%d 字节 > %d）→ 丢弃", len(data), MAX_INPUT_BYTES)
        return None

    size: tuple[int, int] | None = None
    if fmt == "svg":
        clean = sanitize_svg(data)
        if clean is None:
            _logger.warning("[矢量转换] SVG 含 ENTITY 声明 → 丢弃（防实体炸弹）")
            return None
        data = clean
        declared = svg_declared_size(data)
        if declared is None:
            _logger.warning("[矢量转换] SVG 无尺寸声明 → 用兜底尺寸 %s×%s", *FALLBACK_SIZE)
            size = FALLBACK_SIZE
        elif not _size_ok(declared):
            _logger.warning("[矢量转换] SVG 声明尺寸非法 %s×%s → 丢弃（上限 %d）",
                            declared[0], declared[1], MAX_SIDE)
            return None
        else:
            size = declared
        png = _via_cairosvg(data, size) or _via_libreoffice(data, fmt, size)
    else:  # emf / wmf：只有 LibreOffice 能转
        png = _via_libreoffice(data, fmt, None)

    if not _is_png(png):
        _logger.warning("[矢量转换] fmt=%s 无可用后端或产物非法 → 丢弃", fmt)
        return None
    if len(png) > MAX_OUTPUT_BYTES:
        _logger.warning("[矢量转换] 产物过大（%d 字节）→ 丢弃", len(png))
        return None
    return png


def png_size(data: bytes) -> tuple[int, int] | None:
    """读 PNG 的 IHDR 宽高（供测试与日志用）。"""
    if not _is_png(data) or len(data) < 24:
        return None
    w, h = struct.unpack(">II", data[16:24])
    return int(w), int(h)
