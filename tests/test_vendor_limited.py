"""厂商受限代管模式（vendor_full_access=false，默认）：仅可开通企业 + 查看文档目录。

覆盖：进入实例被拒、新建企业并开通初始超管（含弱口令/重名校验）、
目录端点只回元数据、客户域端点（view/download）仍 403、厂商 MCP key 失效。
全权模式（=true）行为由既有用例覆盖（conftest 默认钉死 true）。
"""
import httpx
import pytest

from docspace.admin_auth import password_strength_error
from docspace.auth import resolve_api_key
from docspace.config import settings
from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base, Department, Document
from docspace.seed import seed_demo


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tid = keys["tenant_id"]
        dept = session.query(Department).filter(
            Department.tenant_id == tid, Department.name == "技术部").first()
        d = Document(tenant_id=tid, department_id=dept.id,
                     path="项目/机密方案.md", original_name="机密方案.md",
                     format="md", size_bytes=2048, status="ready")
        session.add(d)
        session.commit()
        keys["doc_id"] = d.id
        keys["tech_dept_id"] = dept.id
    return keys


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _login(c, username="vendor_ops", password="vendor123"):
    r = await c.post("/api/admin/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _limited(monkeypatch):
    """切换到受限代管模式（覆盖 conftest 的全权默认）。"""
    monkeypatch.setattr(settings, "vendor_full_access", False)


# ---------- 弱口令校验（独立于厂商模式的通用规则） ----------


def test_password_strength_rules():
    assert password_strength_error("Tzdx*%!2023") is None          # 默认超管密码合规
    assert password_strength_error("Str0ng!Pw2023") is None
    assert password_strength_error("") is not None                 # 空
    assert password_strength_error("short1a") is not None          # 长度不足
    assert password_strength_error("abcdefghij") is not None       # 无数字
    assert password_strength_error("1234567890a") is not None      # 命中黑名单子串 123456
    assert password_strength_error("admin123!x") is not None       # admin123 弱口令
    assert password_strength_error("vendor12345") is not None      # vendor123 弱口令


# ---------- 受限模式：进入实例被拒 ----------


async def test_enter_blocked_in_limited_mode(seeded, monkeypatch):
    _limited(monkeypatch)
    async with _client() as c:
        t = await _login(c)
        r = await c.get(f"/api/admin/vendor/enter?tenant_id={seeded['tenant_id']}",
                        headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 403
        assert "受限代管模式" in r.json()["detail"]


# ---------- 受限模式：新建企业并开通初始超管 ----------


async def test_create_tenant_and_admin(seeded, monkeypatch):
    _limited(monkeypatch)
    async with _client() as c:
        t = await _login(c)
        r = await c.post("/api/admin/vendor/tenants",
                         json={"name": "新企业",
                               "admin_username": "boss",
                               "admin_password": "Str0ng!Pw2023"},
                         headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["name"] == "新企业"
        assert data["admin"]["username"] == "boss"
        assert "password" not in str(data)  # 不回显明文密码
        # 初始超管可登录并在自己企业内全权管理（含用户列表）
        bt = await _login(c, "boss", "Str0ng!Pw2023")
        r2 = await c.get("/api/admin/users", headers={"Authorization": f"Bearer {bt}"})
        assert r2.status_code == 200
        assert any(u["username"] == "boss" for u in r2.json())


async def test_create_tenant_weak_password_rejected(seeded, monkeypatch):
    _limited(monkeypatch)
    async with _client() as c:
        t = await _login(c)
        r = await c.post("/api/admin/vendor/tenants",
                         json={"name": "坏企业",
                               "admin_username": "boss2",
                               "admin_password": "admin123"},
                         headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 400
        assert "过弱" in r.json()["detail"]


async def test_create_tenant_duplicate_name(seeded, monkeypatch):
    _limited(monkeypatch)
    async with _client() as c:
        t = await _login(c)
        r = await c.post("/api/admin/vendor/tenants",
                         json={"name": "演示客户",
                               "admin_username": "boss3",
                               "admin_password": "Str0ng!Pw2023"},
                         headers={"Authorization": f"Bearer {t}"})
        assert r.status_code == 409


# ---------- 受限模式：只能看目录（元数据），不能看详情/下载 ----------


async def test_vendor_directory_metadata_only(seeded, monkeypatch):
    _limited(monkeypatch)
    async with _client() as c:
        t = await _login(c)
        h = {"Authorization": f"Bearer {t}"}
        # 部门目录
        r = await c.get(f"/api/admin/vendor/tenants/{seeded['tenant_id']}/departments",
                        headers=h)
        assert r.status_code == 200
        names = [d["name"] for d in r.json()]
        assert "技术部" in names and "共享区" in names
        # 文档目录：只回元数据
        r2 = await c.get(f"/api/admin/vendor/tenants/{seeded['tenant_id']}/docs",
                         headers=h)
        assert r2.status_code == 200
        rows = r2.json()
        assert any(doc["path"] == "项目/机密方案.md" for doc in rows)
        item = next(doc for doc in rows if doc["path"] == "项目/机密方案.md")
        assert item["format"] == "md" and item["size_bytes"] == 2048
        # 元数据列表不得携带内容/下载/缩略图字段
        assert "content" not in item and "thumb_url" not in item and "url" not in item
        # 客户域“看详情/下载”端点：厂商未进入实例 → 403
        r3 = await c.get(f"/api/admin/docs/{seeded['doc_id']}/view", headers=h)
        assert r3.status_code == 403
        r4 = await c.get(f"/api/admin/docs/{seeded['doc_id']}/download", headers=h)
        assert r4.status_code == 403
        # 越界访问不存在的企业 → 404
        r5 = await c.get("/api/admin/vendor/tenants/99999/docs", headers=h)
        assert r5.status_code == 404


# ---------- 受限模式：厂商不提供 MCP（key 失效） ----------


def test_vendor_mcp_key_dead_in_limited_mode(seeded, monkeypatch):
    _limited(monkeypatch)
    assert resolve_api_key(seeded["vendor_key"]) is None
