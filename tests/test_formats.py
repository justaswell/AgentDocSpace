"""格式清单一致性（清单 2026-09 收敛）。

历史上同一份「支持哪些格式」的清单散落在 6 处，并已实际导致不一致：
services 不认 .tif 而 qualifications 认 → 用户上传 .tif 后文档永远停在 pending
且没有任何提示。本文件把这些约束钉死，防止再次漂移。
"""
from docspace import formats, qualifications
from docspace.pipeline import _HANDLERS
from docspace.services import _IMAGE_FORMATS, _IMAGE_MIME, TEXT_FORMATS
from docspace.vision import IMAGE_FORMATS


def test_lists_come_from_single_source():
    """各模块的清单必须就是 formats.py 的那一份（不是副本）。"""
    assert TEXT_FORMATS == formats.NATIVE_TEXT
    assert _IMAGE_FORMATS == formats.IMAGE_DOC
    assert qualifications._IMAGE_FORMATS == formats.IMAGE_DOC
    assert IMAGE_FORMATS == formats.IMAGE_DOC


def test_every_uploadable_format_has_a_parser():
    """可上传的格式必须都能被管线处理，否则会「收下却永远解析不出」。"""
    missing = (formats.UPLOADABLE - formats.NATIVE_TEXT) - set(_HANDLERS)
    assert missing == set(), f"这些格式可上传但没有解析器: {sorted(missing)}"


def test_tif_alias_no_longer_drifts():
    """.tif 与 .tiff 要么都支持、要么都不支持（曾出现一半认一半不认）。"""
    assert "tif" in formats.UPLOADABLE and "tiff" in formats.UPLOADABLE
    assert "tif" in _HANDLERS and "tiff" in _HANDLERS
    assert "tif" in _IMAGE_MIME and "tiff" in _IMAGE_MIME


def test_servable_is_bitmap_only():
    """可直出的白名单里不能出现矢量（浏览器会把 svg 当网页执行）。"""
    assert formats.SERVABLE == formats.BITMAP
    assert not (formats.SERVABLE & formats.VECTOR)


def test_vector_still_recognized_as_image():
    """矢量图必须仍在 _IMAGE_MIME 里——否则内嵌矢量图会被提取器直接跳过（功能丢失）。"""
    assert formats.VECTOR <= set(_IMAGE_MIME)


def test_svg_uploadable_but_always_rasterized():
    """按业务要求：svg 允许作为文档上传（矢量资质文件），但一律先转位图。"""
    assert "svg" in formats.UPLOADABLE
    assert "svg" in formats.NEEDS_RASTER
    assert "svg" not in formats.SERVABLE


def test_emf_wmf_not_uploadable_as_documents():
    """emf/wmf 仅支持作为文档内嵌图提取（浏览器无法显示，且无文本层）。"""
    assert formats.VECTOR - formats.UPLOADABLE_VECTOR == {"emf", "wmf"}
    assert "emf" not in formats.UPLOADABLE and "wmf" not in formats.UPLOADABLE


def test_native_text_not_in_pipeline():
    """txt/md 走原生直通，不进管线分发表。"""
    assert not (formats.NATIVE_TEXT & set(_HANDLERS))


def test_supported_hint_mentions_key_formats():
    hint = formats.supported_hint()
    for token in ("pdf", "docx", "xlsx", "svg", "txt"):
        assert token in hint
