import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base, Tenant
from docspace.seed import seed_demo


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        # 再建一个租户（模拟第二个客户）
        t2 = Tenant(name="第二客户")
        session.add(t2)
        session.commit()
        keys["tenant2_id"] = t2.id
    return keys


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _login(c, username="vendor_ops", password="vendor123"):
    r = await c.post("/api/admin/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return r.json()["token"]


async def test_vendor_instances(seeded):
    async with _client() as c:
        t = await _login(c)
        r = await c.get("/api/admin/vendor/instances",
                        headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 200
        names = [i["name"] for i in r.json()]
        assert "演示客户" in names and "第二客户" in names


async def test_vendor_cannot_access_customer_api(seeded):
    async with _client() as c:
        t = await _login(c)
        # 厂商未进入实例时访问客户 API → 403
        r = await c.get("/api/admin/users", headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 403


async def test_vendor_enter_instance(seeded):
    async with _client() as c:
        t = await _login(c)
        r = await c.get(f"/api/admin/vendor/enter?tenant_id={seeded['tenant_id']}",
                        headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 200
        data = r.json()
        assert data["token"] and data["tenant_id"] == seeded["tenant_id"]
        # 用实例 token 访问客户 API
        r2 = await c.get("/api/admin/users",
                         headers={"Authorization": f"Bearer {data['token']}"})
        assert r2.status_code == 200


async def test_vendor_usage(seeded):
    async with _client() as c:
        t = await _login(c)
        r = await c.get("/api/admin/vendor/usage",
                        headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 200
        assert len(r.json()["instances"]) >= 1
