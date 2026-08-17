import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import AuditLog, Base, Department, Document
from docspace.seed import seed_demo
from docspace.services import ingest_document


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        ingest_document(session, keys["tenant_id"], tech.id, "方案.md", "方案.md",
                        "# 方案\n内容".encode())
        return keys


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _login(c, username="admin", password="admin123"):
    r = await c.post("/api/admin/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return r.json()["token"]


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def test_download_source_file_and_audit(seeded):
    async with _client() as c:
        t = await _login(c)
        with session_scope() as s:
            doc = s.query(Document).first()
            doc_id = doc.id
        r = await c.get(f"/api/admin/docs/{doc_id}/download", headers=_h(t))
        assert r.status_code == 200
        assert r.content == "# 方案\n内容".encode()  # 与 ingest 时一致，且不受 is_exportable 影响（默认 False）
        assert r.headers["content-disposition"].startswith("attachment")
        assert "filename*=UTF-8''" in r.headers["content-disposition"]
        # 审计留痕
        with session_scope() as s:
            rows = (s.query(AuditLog).filter(AuditLog.action == "download",
                                             AuditLog.object_id == doc_id).all())
            assert len(rows) == 1
            assert rows[0].detail == "方案.md" and rows[0].result == "ok"


async def test_download_unauthorized(seeded):
    async with _client() as c:
        r = await c.get("/api/admin/docs/1/download")
        assert r.status_code == 401


async def test_download_not_found(seeded):
    async with _client() as c:
        t = await _login(c)
        r = await c.get("/api/admin/docs/9999/download", headers=_h(t))
        assert r.status_code == 404
