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
