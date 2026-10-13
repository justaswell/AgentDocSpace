import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, VisionCache
from docspace.seed import seed_demo
from docspace.services import ingest_document
from docspace.vision import describe_page


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        ingest_document(session, keys["tenant_id"], tech.id, "扫描件.png", "扫描件.png",
                        b"\x89PNG-fake-image")
    return keys


def _mock_vision(monkeypatch, answer="这是扫描件内容"):
    import docspace.vision as vision_mod
    from docspace.config import settings

    settings.vision_base_url = "http://mock/vision"
    settings.vision_api_key = "mock-key"
    settings.vision_model = "mock-model"

    def fake_post(*a, **kw):
        class Resp:
            status_code = 200
            json_data = {"choices": [{"message": {"content": answer}}]}

            def json(self):
                return self.json_data

            def raise_for_status(self):
                return None

        return Resp()

    monkeypatch.setattr(vision_mod.httpx, "post", fake_post)


def test_describe_no_key(seeded):
    from docspace.config import settings
    settings.vision_api_key = ""
    with session_scope() as session:
        r = describe_page(session, resolve_api_key(seeded["tech_key"]),
                          "技术部/扫描件.png", 1, "图上写了什么")
    assert "error" in r


def test_describe_calls_vision_and_caches(seeded, monkeypatch):
    _mock_vision(monkeypatch)
    with session_scope() as session:
        r1 = describe_page(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/扫描件.png", 1, "图上写了什么")
        assert r1["source_type"] == "vision"
        assert r1["cached"] is False
        assert "扫描件内容" in r1["answer"]
        r2 = describe_page(session, resolve_api_key(seeded["tech_key"]),
                           "技术部/扫描件.png", 1, "图上写了什么")
        assert r2["cached"] is True  # 命中缓存不再调用
        assert session.query(VisionCache).count() == 1


def test_describe_forbidden(seeded, monkeypatch):
    _mock_vision(monkeypatch)
    with session_scope() as session:
        with pytest.raises(PermissionError):
            describe_page(session, resolve_api_key(seeded["legal_key"]),
                          "技术部/扫描件.png", 1, "x")


@pytest.mark.parametrize("fmt,mime", [("svg", "image/png"), ("tif", "image/tiff"),
                                     ("jpeg", "image/jpeg")])
def test_describe_image_format_and_payload(seeded, monkeypatch, fmt, mime):
    import base64
    import docspace.vision as vision_mod
    from docspace.pipeline import vector
    from docspace.storage import get_storage

    _mock_vision(monkeypatch)
    raw = b'<svg width="10" height="10"/>' if fmt == "svg" else b"test-image"
    png = b"\x89PNG\r\n\x1a\nconverted-image"
    monkeypatch.setattr(vector, "to_png", lambda f, data: png)
    requests = []
    original_post = vision_mod.httpx.post

    def capture(*args, **kwargs):
        requests.append(kwargs["json"])
        return original_post(*args, **kwargs)

    monkeypatch.setattr(vision_mod.httpx, "post", capture)
    with session_scope() as session:
        tech = session.query(Department).filter(Department.name == "技术部").first()
        doc = ingest_document(session, seeded["tenant_id"], tech.id,
                              f"资质.{fmt}", f"资质.{fmt}", raw)
        result = describe_page(session, resolve_api_key(seeded["tech_key"]),
                               f"技术部/资质.{fmt}", 1, "识别文字")
        assert result["source_type"] == "vision"
        assert get_storage().get(doc.tenant_id, f"docs/{doc.id}") == raw
    url = requests[0]["messages"][0]["content"][1]["image_url"]["url"]
    payload = png if fmt == "svg" else raw
    assert url == f"data:{mime};base64,{base64.b64encode(payload).decode()}"


def test_describe_svg_conversion_failure(seeded, monkeypatch):
    from docspace.pipeline import vector

    _mock_vision(monkeypatch)
    monkeypatch.setattr(vector, "to_png", lambda *args: None)
    with session_scope() as session:
        tech = session.query(Department).filter(Department.name == "技术部").first()
        ingest_document(session, seeded["tenant_id"], tech.id, "坏图.svg", "坏图.svg", b"bad")
        result = describe_page(session, resolve_api_key(seeded["tech_key"]),
                               "技术部/坏图.svg", 1, "识别文字")
        assert "无法转换" in result["error"]
