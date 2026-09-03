"""自助修改密码（POST /api/admin/password）+ 厂商模式端点。"""
import httpx
import pytest

from docspace.config import settings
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


async def _login(c, username, password):
    r = await c.post("/api/admin/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


async def test_admin_change_password_ok(seeded):
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        r = await c.post("/api/admin/password",
                         json={"old_password": "admin123", "new_password": "NewPass2023!x"},
                         headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 200 and r.json()["ok"] is True
        # 旧密码失效、新密码可登录
        r1 = await c.post("/api/admin/login", json={"username": "admin", "password": "admin123"})
        assert r1.status_code == 401
        t2 = await _login(c, "admin", "NewPass2023!x")
        assert t2


async def test_wrong_current_password_rejected(seeded):
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        r = await c.post("/api/admin/password",
                         json={"old_password": "wrong-old", "new_password": "NewPass2023!x"},
                         headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 400
        assert "当前密码不正确" in r.json()["detail"]


async def test_weak_new_password_rejected(seeded):
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        r = await c.post("/api/admin/password",
                         json={"old_password": "admin123", "new_password": "admin123"},
                         headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 400
        assert "过弱" in r.json()["detail"]


async def test_vendor_can_change_own_password(seeded):
    async with _client() as c:
        t = await _login(c, "vendor_ops", "vendor123")
        r = await c.post("/api/admin/password",
                         json={"old_password": "vendor123", "new_password": "VendorNew2023!"},
                         headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 200
        t2 = await _login(c, "vendor_ops", "VendorNew2023!")
        assert t2


async def test_vendor_admin_derived_session_cannot_change(seeded):
    """vendor_admin 派生 token（user_id=-1，不落库）无独立账号，不可改密。"""
    async with _client() as c:
        vt = await _login(c, "vendor_ops", "vendor123")
        r = await c.get(f"/api/admin/vendor/enter?tenant_id={seeded['tenant_id']}",
                        headers={"Authorization": f"Bearer {vt}"})
        assert r.status_code == 200
        admin_t = r.json()["token"]
        r2 = await c.post("/api/admin/password",
                          json={"old_password": "x", "new_password": "NewPass2023!x"},
                          headers={"Authorization": f"Bearer {admin_t}"})
        assert r2.status_code == 400
        assert "无独立账号" in r2.json()["detail"]


async def test_vendor_mode_flag(seeded, monkeypatch):
    """/vendor/mode 反映配置，前端据此切换界面。"""
    async with _client() as c:
        t = await _login(c, "vendor_ops", "vendor123")
        h = {"Authorization": f"Bearer {t}"}
        # 默认（conftest 钉 true = 全权）
        r = await c.get("/api/admin/vendor/mode", headers=h)
        assert r.status_code == 200 and r.json()["vendor_full_access"] is True
        # 受限模式
        monkeypatch.setattr(settings, "vendor_full_access", False)
        r2 = await c.get("/api/admin/vendor/mode", headers=h)
        assert r2.json()["vendor_full_access"] is False
