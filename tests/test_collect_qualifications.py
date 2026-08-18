"""M8 资质归集测试（方案 2026-08-18-image-extraction-test-design 4.3 用例 T9–T11）。

T9 资质识别 ｜ T10 非资质过滤 ｜ T11 跨文档合并去重（另含缓存复用与无视觉配置兜底）。
视觉 API 走 mock（monkeypatch httpx.post，队列式应答），复用 VisionCache 语义仍生效。
"""
import io

import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department
from docspace.seed import seed_demo
from docspace.services import collect_qualifications, ingest_document


def _cert_png(text1="CERTIFICATE", text2="QUALITY MANAGEMENT") -> bytes:
    """假资质证书图：白底 + 边框 + 文字（文字版式证书）。"""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (400, 280), "white")
    d = ImageDraw.Draw(img)
    d.rectangle([5, 5, 395, 275], outline="black", width=3)
    d.text((150, 60), text1, fill="black")
    d.text((120, 120), text2, fill="black")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _photo_png() -> bytes:
    """普通插图（非资质）：彩色圆形图案。"""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (200, 150), (240, 240, 240))
    d = ImageDraw.Draw(img)
    d.ellipse([30, 20, 170, 130], fill=(250, 180, 60))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _docx_with_one_image(img: bytes) -> bytes:
    """最小 docx：一段文字 + 一张图。"""
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Default Extension="png" ContentType="image/png"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   "</Relationships>")
        z.writestr("word/_rels/document.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/>'
                   "</Relationships>")
        drawing = ('<w:p><w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
                   '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                   '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                   '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                   '<pic:blipFill><a:blip r:embed="rIdImg1"/></pic:blipFill>'
                   "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>")
        body = ('<w:p><w:r><w:t>资质材料</w:t></w:r></w:p>' + drawing)
        z.writestr("word/document.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                   f"<w:body>{body}</w:body></w:document>")
        z.writestr("word/media/image1.png", img)
    return buf.getvalue()


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
    return keys


def _upload(keys, name: str, data: bytes) -> None:
    with session_scope() as session:
        tech = session.query(Department).filter(Department.name == "技术部").first()
        ingest_document(session, keys["tenant_id"], tech.id, name, name, data)


def _mock_vision(monkeypatch, answers: list[dict]):
    """队列式 mock：每次视觉调用依次返回 answers 中的一个 JSON 回答。"""
    import docspace.vision as vision_mod
    from docspace.config import settings

    settings.vision_base_url = "http://mock/vision"
    settings.vision_api_key = "mock-key"
    settings.vision_model = "mock-model"
    calls = {"n": 0}

    def fake_post(*a, **kw):
        calls["n"] += 1
        answer = __import__("json").dumps(answers[min(calls["n"] - 1, len(answers) - 1)])

        class Resp:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {"content": answer}}]}

            def raise_for_status(self):
                return None

        return Resp()

    monkeypatch.setattr(vision_mod.httpx, "post", fake_post)
    return calls


# ---- T9 资质识别 ----
def test_t9_qualification_detected(seeded, monkeypatch):
    calls = _mock_vision(monkeypatch, [{
        "is_qualification": True,
        "name": "ISO9001 质量管理体系认证",
        "org": "中国质量认证中心",
        "valid_until": "2027-12-31",
    }])
    _upload(seeded, "资质证书.docx", _docx_with_one_image(_cert_png()))
    with session_scope() as session:
        r = collect_qualifications(session, resolve_api_key(seeded["tech_key"]),
                                   department="技术部")
    assert len(r["qualifications"]) == 1
    q = r["qualifications"][0]
    assert q["name"] == "ISO9001 质量管理体系认证"
    assert q["org"] == "中国质量认证中心"
    assert q["valid_until"] == "2027-12-31"
    assert q["document"] == "技术部/资质证书.docx"  # 来源标注，供复核（P5 谨慎规则）
    assert q["asset_index"] == 1
    assert q["sources"] == ["技术部/资质证书.docx"]
    assert q["images"] and q["images"][0].startswith("http")  # M10：资质附带签名 URL
    # R3：上传走本地 OCR（不烧 VLM），归集判断消耗 1 次 VLM
    assert calls["n"] == 1
    # 二次归集：VisionCache 命中，不再调用视觉 API
    with session_scope() as session:
        r2 = collect_qualifications(session, resolve_api_key(seeded["tech_key"]),
                                    department="技术部")
    assert len(r2["qualifications"]) == 1
    assert calls["n"] == 1  # 二次归集：VisionCache 命中，不再调用视觉 API


# ---- T10 非资质过滤 ----
def test_t10_photo_filtered(seeded, monkeypatch):
    _mock_vision(monkeypatch, [{"is_qualification": False}])
    _upload(seeded, "团建照片.docx", _docx_with_one_image(_photo_png()))
    with session_scope() as session:
        r = collect_qualifications(session, resolve_api_key(seeded["tech_key"]),
                                   department="技术部")
    assert r["qualifications"] == []
    assert r["judged_images"] == 1


# ---- T11 跨文档合并去重 ----
def test_t11_merge_across_docs(seeded, monkeypatch):
    iso = {"is_qualification": True, "name": "ISO9001 质量管理体系认证",
           "org": "中国质量认证中心", "valid_until": "2027-12-31"}
    license_ = {"is_qualification": True, "name": "安全生产许可证",
                "org": "省应急管理厅", "valid_until": ""}
    # M10 D3：3 次上传转述各消耗 1 次调用，故队列给 6 项（转述 3 + 归集判断 3）
    _mock_vision(monkeypatch, [iso, iso, license_, iso, iso, license_])
    _upload(seeded, "标书A.docx", _docx_with_one_image(_cert_png()))
    _upload(seeded, "标书B.docx", _docx_with_one_image(_cert_png("CERTIFICATE", "ISO")))
    _upload(seeded, "资质目录.docx", _docx_with_one_image(_cert_png("LICENSE", "SAFETY")))
    with session_scope() as session:
        r = collect_qualifications(session, resolve_api_key(seeded["tech_key"]))
    assert len(r["qualifications"]) == 2  # ISO 合并为 1 条 + 许可证 1 条
    iso_q = next(q for q in r["qualifications"] if q["name"] == "ISO9001 质量管理体系认证")
    assert iso_q["sources"] == ["技术部/标书A.docx", "技术部/标书B.docx"]
    lic_q = next(q for q in r["qualifications"] if q["name"] == "安全生产许可证")
    assert lic_q["sources"] == ["技术部/资质目录.docx"]


# ---- 兜底：视觉 API 未配置 ----
def test_no_vision_config(seeded):
    from docspace.config import settings
    settings.vision_api_key = ""
    _upload(seeded, "资质证书.docx", _docx_with_one_image(_cert_png()))
    with session_scope() as session:
        r = collect_qualifications(session, resolve_api_key(seeded["tech_key"]),
                                   department="技术部")
    assert r["qualifications"] == []
    assert r["note"] and "未配置" in r["note"]


# ---- 权限：不可见部门 ----
def test_collect_permission(seeded):
    _upload(seeded, "资质证书.docx", _docx_with_one_image(_cert_png()))
    with session_scope() as session:
        with pytest.raises(PermissionError):
            collect_qualifications(session, resolve_api_key(seeded["legal_key"]),
                                   department="技术部")
