import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base
from docspace.seed import seed_demo


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        return seed_demo(session)


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def test_login_ok(seeded):
    async with _client() as c:
        r = await c.post("/api/admin/login", json={"username": "admin", "password": "admin123"})
        assert r.status_code == 200
        data = r.json()
        assert data["token"]
        assert data["user"]["role"] == "admin"


async def test_login_wrong_password(seeded):
    async with _client() as c:
        r = await c.post("/api/admin/login", json={"username": "admin", "password": "bad"})
        assert r.status_code == 401


async def test_login_unknown_user(seeded):
    async with _client() as c:
        r = await c.post("/api/admin/login", json={"username": "nobody", "password": "x"})
        assert r.status_code == 401


async def test_dashboard_requires_auth(seeded):
    async with _client() as c:
        r = await c.get("/api/admin/dashboard")
        assert r.status_code == 401


async def test_dashboard_ok(seeded):
    async with _client() as c:
        login = await c.post("/api/admin/login",
                             json={"username": "admin", "password": "admin123"})
        token = login.json()["token"]
        r = await c.get("/api/admin/dashboard",
                        headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        data = r.json()
        assert data["departments"] >= 3
        assert data["users"] >= 3  # 租户内用户 admin/legal1/tech1（vendor 不计入）
        assert "documents" in data
        assert "storage_bytes" in data
