import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base, Department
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


async def test_list_departments_with_doc_count(seeded):
    async with _client() as c:
        t = await _login(c)
        r = await c.get("/api/admin/departments", headers=_h(t))
        assert r.status_code == 200
        rows = {d["name"]: d for d in r.json()}
        assert set(rows) == {"法务部", "技术部", "共享区"}
        assert rows["技术部"]["doc_count"] == 1
        assert rows["法务部"]["doc_count"] == 0
        assert rows["共享区"]["is_shared"] is True


async def test_create_duplicate_department_409(seeded):
    async with _client() as c:
        t = await _login(c)
        r = await c.post("/api/admin/departments", json={"name": "新部门"}, headers=_h(t))
        assert r.status_code == 200
        r2 = await c.post("/api/admin/departments", json={"name": "新部门"}, headers=_h(t))
        assert r2.status_code == 409


async def test_delete_department_conflict_and_ok(seeded):
    async with _client() as c:
        t = await _login(c)
        with session_scope() as s:
            tech = s.query(Department).filter(Department.name == "技术部").first()
            tech_id = tech.id
        r = await c.delete(f"/api/admin/departments/{tech_id}", headers=_h(t))
        assert r.status_code == 409  # 部门下还有文档
        r2 = await c.post("/api/admin/departments", json={"name": "空部门"}, headers=_h(t))
        dept_id = r2.json()["id"]
        r3 = await c.delete(f"/api/admin/departments/{dept_id}", headers=_h(t))
        assert r3.status_code == 200


async def test_vendor_needs_enter_instance(seeded):
    async with _client() as c:
        t = await _login(c, "vendor_ops", "vendor123")
        r = await c.get("/api/admin/departments", headers=_h(t))
        assert r.status_code == 403
