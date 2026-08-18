"""M10 部门/用户分页测试（T7）：/departments /users 可选分页。

覆盖执行单 T7 三用例：
① departments 分页（total 正确；不传参数全量兼容旧调用）
② users 分页（total 正确；dept_admin 收窄 + 分页共存：不可见用户不计入 total）
③ 部门下拉等旧调用不受影响（不传分页参数仍全量数组）
"""
import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base, Department, User, UserDepartment
from docspace.seed import seed_demo


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tenant_id = keys["tenant_id"]
        # 造 25 个部门（3 个 seed + 22 个）
        for i in range(1, 23):
            session.add(Department(tenant_id=tenant_id, name=f"部门{i:02d}"))
        # 造 25 个用户（4 个 seed + 21 个），全部挂技术部
        tech = session.query(Department).filter(Department.name == "技术部").first()
        for i in range(1, 22):
            u = User(tenant_id=tenant_id, username=f"user{i:02d}",
                     role="user", status="active")
            session.add(u)
            session.flush()
            session.add(UserDepartment(user_id=u.id, department_id=tech.id))
        # dept_admin：仅技术部可见
        da = User(tenant_id=tenant_id, username="da1", role="dept_admin",
                  status="active")
        session.add(da)
        session.flush()
        session.add(UserDepartment(user_id=da.id, department_id=tech.id))
        session.commit()
        return keys


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _login(c, username="admin", password="admin123"):
    r = await c.post("/api/admin/login",
                     json={"username": username, "password": password})
    assert r.status_code == 200
    return r.json()["token"]


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def test_t7_departments_pagination(seeded):
    """① departments 分页：total 正确；不传参数全量数组（旧调用兼容）。"""
    async with _client() as c:
        t = await _login(c)
        # 不传分页参数 → 全量数组（部门下拉/WIKI 旧调用不受影响）
        r = await c.get("/api/admin/departments", headers=_h(t))
        assert r.status_code == 200
        all_depts = r.json()
        assert isinstance(all_depts, list) and len(all_depts) == 25
        # 传分页参数 → {"total", "items"}，默认 page_size=15
        r2 = await c.get("/api/admin/departments",
                         params={"page": 1}, headers=_h(t))
        body = r2.json()
        assert body["total"] == 25
        assert len(body["items"]) == 15
        assert body["page"] == 1 and body["page_size"] == 15
        # 第 2 页 10 条
        r3 = await c.get("/api/admin/departments",
                         params={"page": 2}, headers=_h(t))
        assert len(r3.json()["items"]) == 10
        # page_size 生效
        r4 = await c.get("/api/admin/departments",
                         params={"page": 1, "page_size": 20}, headers=_h(t))
        assert len(r4.json()["items"]) == 20


async def test_t7_users_pagination(seeded):
    """② users 分页：total 正确（25 = 4 seed + 21 新增）。"""
    async with _client() as c:
        t = await _login(c)
        r = await c.get("/api/admin/users", params={"page": 1}, headers=_h(t))
        body = r.json()
        assert body["total"] == 25  # admin/legal1/tech1 + user01..21 + da1（vendor 无租户不算）
        assert len(body["items"]) == 15
        r2 = await c.get("/api/admin/users", params={"page": 2}, headers=_h(t))
        assert len(r2.json()["items"]) == 10  # 25 - 15


async def test_t7_dept_admin_narrowed_before_pagination(seeded):
    """②' dept_admin 收窄先于分页：不可见用户不计入 total，分页不越过可见边界。"""
    from docspace.admin_auth import hash_password
    with session_scope() as s:
        u = s.query(User).filter(User.username == "da1").first()
        u.password_hash = hash_password("da123")
        s.commit()
    async with _client() as c:
        t = await _login(c, "da1", "da123")
        # dept_admin 可见用户 = 与可见部门（技术部 + 共享区）有交集的用户：
        # admin/legal1/tech1 均挂共享区（seed）→ 可见；vendor_ops 无部门 → 不可见
        r = await c.get("/api/admin/users", headers=_h(t))
        all_users = r.json()
        assert len(all_users) == 25  # admin/legal1/tech1 + user01..21 + da1
        usernames = {u["username"] for u in all_users}
        assert "vendor_ops" not in usernames  # 无部门交集 → 收窄剔除
        assert "admin" in usernames  # 共享区交集（D9 既有语义）
        # 分页：total 与全量一致（先过滤再切片）
        r2 = await c.get("/api/admin/users", params={"page": 1}, headers=_h(t))
        body = r2.json()
        assert body["total"] == 25
        assert len(body["items"]) == 15
        # 不传分页参数仍全量（旧调用兼容）
        r3 = await c.get("/api/admin/departments", headers=_h(t))
        dept_names = {d["name"] for d in r3.json()}
        assert dept_names == {"技术部", "共享区"}  # 指定部门 + 共享区（dept_admin 规则）
