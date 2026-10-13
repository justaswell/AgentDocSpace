"""矢量图 → 位图（pipeline/vector.py + services._rasterize_asset）安全回归。

为什么这批代码存在：svg/emf/wmf 可能携带脚本，浏览器把 svg 当网页执行；
/api 免登录的 /assets/ 签名链接一旦被直接打开就是同源 XSS（可读走 localStorage
里的后台 JWT）。因此资产库只落位图、/assets/ 只服务位图。

本机没有 cairosvg（需 libcairo2）也没有 LibreOffice，所以：
- 尺寸解析、净化、丢弃策略、入库收敛点等**自有逻辑**用假后端完整覆盖；
- 真实渲染一条标 skipif，留给装了依赖的环境（交付镜像 / CI）跑。
"""
import io
import sys
import types

import pytest
from PIL import Image

from docspace.pipeline import vector


def _png(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (10, 20, 30)).save(buf, "PNG")
    return buf.getvalue()


def _svg(attrs: str) -> bytes:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" {attrs}>'
            f'<rect x="0" y="0" width="10" height="10" fill="#0a0"/></svg>').encode()


@pytest.fixture()
def fake_cairo(monkeypatch):
    """把 cairosvg 换成可记录参数的假实现（本机装不了真库）。"""
    calls: list[tuple[int | None, int | None]] = []
    mod = types.ModuleType("cairosvg")

    def svg2png(bytestring=None, output_width=None, output_height=None):
        calls.append((output_width, output_height))
        return _png(output_width, output_height)

    mod.svg2png = svg2png
    monkeypatch.setitem(sys.modules, "cairosvg", mod)
    return calls


@pytest.fixture()
def no_backend(monkeypatch):
    """模拟转换后端全缺（本机真实状态）。"""
    monkeypatch.setitem(sys.modules, "cairosvg", None)
    monkeypatch.setattr(vector, "soffice_available", lambda: False)


# ---------- 尺寸解析（保证「和原图一样大小」） ----------

def test_size_px():
    assert vector.svg_declared_size(_svg('width="800" height="600"')) == (800, 600)


def test_size_units_converted_to_px():
    # pt: 96/72；mm: 96/25.4
    assert vector.svg_declared_size(_svg('width="72pt" height="72pt"')) == (96, 96)
    assert vector.svg_declared_size(_svg('width="100mm" height="50mm"')) == (378, 189)


def test_size_from_viewbox_when_no_width_height():
    assert vector.svg_declared_size(_svg('viewBox="0 0 640 480"')) == (640, 480)


def test_size_one_side_missing_uses_viewbox_ratio():
    assert vector.svg_declared_size(_svg('width="320" viewBox="0 0 640 480"')) == (320, 240)


def test_size_missing_returns_none():
    assert vector.svg_declared_size(_svg('')) is None


def test_size_rejects_percentage_and_zero():
    assert vector.svg_declared_size(_svg('width="100%" height="100%" viewBox="0 0 0 0"')) == (0, 0)


@pytest.mark.parametrize("attrs", [
    'viewBox="0 0 inf 10"', 'viewBox="0 0 1e309 10"',
    'viewBox="nan 0 10 10"', 'viewBox="0 0 10 1e-320" width="100"',
    'width="0" height="10"', 'width="-1" height="10"',
    'width="1e309" height="10"', 'width="' + '9' * 400 + '" height="10"',
])
def test_invalid_size_discarded_before_render(attrs, monkeypatch):
    def unexpected(*args):
        pytest.fail("非法尺寸不得进入转换后端")

    monkeypatch.setattr(vector, "_via_cairosvg", unexpected)
    monkeypatch.setattr(vector, "_via_libreoffice", unexpected)
    assert vector.to_png("svg", _svg(attrs)) is None


def test_scientific_notation_size():
    assert vector.svg_declared_size(_svg('width="1e2" height="2e2"')) == (100, 200)


# ---------- 输入净化 ----------

def test_entity_bomb_is_rejected():
    evil = b'<!DOCTYPE svg [<!ENTITY a "aaaa">]><svg width="10" height="10">&a;</svg>'
    assert vector.sanitize_svg(evil) is None


def test_doctype_is_stripped_not_rejected():
    """Illustrator/Inkscape 导出普遍带 PUBLIC DOCTYPE——剥离而不是拒收，避免误杀正常文件。"""
    legit = (b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
             b'"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">' +
             _svg('width="10" height="10"'))
    clean = vector.sanitize_svg(legit)
    assert clean is not None
    assert b"<!DOCTYPE" not in clean
    assert b"<svg" in clean and b"</svg>" in clean


# ---------- 转换与丢弃策略 ----------

def test_conversion_preserves_declared_size(fake_cairo):
    png = vector.to_png("svg", _svg('width="1024" height="768"'))
    assert png is not None
    assert fake_cairo == [(1024, 768)]          # 传给渲染器的就是原尺寸，不缩放
    assert vector.png_size(png) == (1024, 768)


def test_discard_when_no_backend(no_backend):
    assert vector.to_png("svg", _svg('width="10" height="10"')) is None


def test_discard_when_size_illegal(fake_cairo):
    """声明尺寸超过护栏 → 丢弃（不是缩小），符合「转失败就丢弃」的决策。"""
    assert vector.to_png("svg", _svg(f'width="{vector.MAX_SIDE + 1}" height="10"')) is None
    assert fake_cairo == []                     # 不该白跑一次渲染


def test_discard_when_input_too_large(no_backend):
    big = b"<svg " + b"x" * (vector.MAX_INPUT_BYTES + 1)
    assert vector.to_png("svg", big) is None


def test_backend_failure_is_discarded(monkeypatch):
    """后端抛异常 → 返回 None（调用方丢弃），不向上冒泡。"""
    mod = types.ModuleType("cairosvg")

    def boom(**kwargs):
        raise RuntimeError("render failed")

    mod.svg2png = boom
    monkeypatch.setitem(sys.modules, "cairosvg", mod)
    monkeypatch.setattr(vector, "soffice_available", lambda: False)
    assert vector.to_png("svg", _svg('width="10" height="10"')) is None


def test_bitmap_passthrough_untouched():
    raw = _png(7, 5)
    assert vector.to_png("png", raw) is raw      # 位图逐字节不改（原图提取语义）


def test_unknown_format_discarded():
    assert vector.to_png("xyz", b"whatever") is None


# ---------- 真实渲染（需依赖，本机跳过） ----------

@pytest.mark.skipif(not (vector.cairosvg_available() or vector.soffice_available()),
                    reason="本机无矢量渲染后端（需 libcairo2+cairosvg 或 LibreOffice）")
def test_real_conversion_keeps_declared_size():
    svg = (b'<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200">'
           b'<rect width="320" height="200" fill="#0a0"/></svg>')
    png = vector.to_png("svg", svg)
    assert png is not None, "有后端却转换失败"
    assert vector.png_size(png) == (320, 200)
