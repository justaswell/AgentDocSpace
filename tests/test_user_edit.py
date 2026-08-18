"""R2 改动 10 测试（T9）：用户编辑（patch_user 扩展）+ 部门删除校验。

覆盖执行单 T9：
① patch_user 改名成功 / 重名 409
② 改部门（UserDepartment 先删后插差异更新）
③ dept_admin 指定不可见部门 403
④ 普通用户 0/2 个部门 400
⑤ 共享区指定 400
⑥ 删部门有用户 409（带数量）/ 无用户成功
⑦ 删除后用户列表无孤儿部门 id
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
    return keys


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _login(c, username="admin", password="admin123"):
    r = await c.post("/api/admin/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _dept_ids(session, *names: str) -> list[int]:
    return [session.query(Department).filter(Department.name == n).first().id for n in names]


def _user_dept_ids(uid: int) -> list[int]:
    with session_scope() as s:
        return [ud.department_id for ud in s.query(UserDepartment)
                .filter(UserDepartment.user_id == uid).all()]


async def _create_user(c, token, username, role, dept_ids):
    r = await c.post("/api/admin/users",
                     json={"username": username, "role": role,
                           "department_ids": dept_ids},
                     headers=_h(token))
    return r


# ---- ① 改名成功 / 重名 409 ----
async def test_patch_username_ok_and_duplicate(seeded):
    async with _client() as c:
        token = await _login(c)
        with session_scope() as s:
            uid = s.query(User).filter(User.username == "legal1").first().id
        # 改名成功
        r = await c.patch(f"/api/admin/users/{uid}",
                          json={"username": "legal_new"}, headers=_h(token))
        assert r.status_code == 200
        assert r.json()["username"] == "legal_new"
        with session_scope() as s:
            assert s.get(User, uid).username == "legal_new"
        # 重名 409（改成别的已存在用户的名字）
        r2 = await c.patch(f"/api/admin/users/{uid}",
                           json={"username": "tech1"}, headers=_h(token))
        assert r2.status_code == 409
        assert "已存在" in r2.json()["detail"]
        # 改名失败后原名字未被破坏
        with session_scope() as s:
            assert s.get(User, uid).username == "legal_new"


# ---- ② 改部门：UserDepartment 先删后插（数量/成员差异更新） ----
async def test_patch_departments_replace(seeded):
    async with _client() as c:
        token = await _login(c)
        with session_scope() as s:
            uid = s.query(User).filter(User.username == "legal1").first().id
            tech_id, legal_id, shared_id = _dept_ids(s, "技术部", "法务部", "共享区")
        assert _user_dept_ids(uid) == [legal_id, shared_id]  # seed：法务 + 共享
        # 普通用户改到技术部（恰 1 个；共享区自动可见不入存储）
        r = await c.patch(f"/api/admin/users/{uid}",
                          json={"department_ids": [tech_id]}, headers=_h(token))
        assert r.status_code == 200
        assert _user_dept_ids(uid) == [tech_id]
        # 不传 department_ids 时部门不变（只改名）
        r2 = await c.patch(f"/api/admin/users/{uid}",
                           json={"username": "legal1"}, headers=_h(token))
        assert r2.status_code == 200
        assert _user_dept_ids(uid) == [tech_id]
        # 改角色为 dept_admin（多部门）→ 部门全量替换
        r3 = await c.patch(f"/api/admin/users/{uid}",
                           json={"role": "dept_admin",
                                 "department_ids": [tech_id, legal_id]},
                           headers=_h(token))
        assert r3.status_code == 200
        assert sorted(_user_dept_ids(uid)) == sorted([tech_id, legal_id])
        # admin 不接收/不存储 UserDepartment（改角色为超管 → 关联清空）
        r4 = await c.patch(f"/api/admin/users/{uid}",
                           json={"role": "admin"}, headers=_h(token))
        assert r4.status_code == 200
        assert _user_dept_ids(uid) == []


# ---- ③ dept_admin 指定不可见部门 403 ----
async def test_dept_admin_cannot_assign_invisible(seeded):
    async with _client() as c:
        token = await _login(c)
        with session_scope() as s:
            tech_id = s.query(Department).filter(Department.name == "技术部").first().id
        # 建 dept_admin（只管理技术部）+ 将 legal1 移到技术部
        r = await _create_user(c, token, "dept_boss", "dept_admin", [tech_id])
        assert r.status_code == 200
        with session_scope() as s:
            boss_id = s.query(User).filter(User.username == "dept_boss").first().id
            uid = s.query(User).filter(User.username == "legal1").first().id
            legal_id = s.query(Department).filter(Department.name == "法务部").first().id
        # 直接签发 dept_admin 视角 token（seed 用户无密码，等价登录态）
        from docspace.admin_auth import create_token
        from docspace.config import settings
        boss_payload = create_token(boss_id, seeded["tenant_id"], "dept_admin",
                                    settings.admin_secret)
        # dept_admin 编辑技术部内用户到法务部（不可见）→ 403
        r2 = await c.patch(f"/api/admin/users/{uid}",
                           json={"department_ids": [legal_id]},
                           headers=_h(boss_payload))
        assert r2.status_code == 403
        assert "无权" in r2.json()["detail"]
        # dept_admin 编辑技术部内用户到技术部（可见）→ 200
        r3 = await c.patch(f"/api/admin/users/{uid}",
                           json={"department_ids": [tech_id]},
                           headers=_h(boss_payload))
        assert r3.status_code == 200


# ---- ④ 普通用户 0 个部门 400；多部门合法 ----
async def test_user_requires_at_least_one_dept(seeded):
    async with _client() as c:
        token = await _login(c)
        with session_scope() as s:
            uid = s.query(User).filter(User.username == "legal1").first().id
            tech_id = s.query(Department).filter(Department.name == "技术部").first().id
        r0 = await c.patch(f"/api/admin/users/{uid}",
                           json={"department_ids": []}, headers=_h(token))
        assert r0.status_code == 400
        r2 = await c.patch(f"/api/admin/users/{uid}",
                           json={"department_ids": [tech_id, 999999]},
                           headers=_h(token))
        assert r2.status_code == 403  # 含不可见部门（999999 不在操作者可见集）→ 403


# ---- ⑤ 共享区指定 400 ----
async def test_shared_dept_not_selectable(seeded):
    async with _client() as c:
        token = await _login(c)
        with session_scope() as s:
            uid = s.query(User).filter(User.username == "legal1").first().id
            shared_id = s.query(Department).filter(Department.name == "共享区").first().id
        r = await c.patch(f"/api/admin/users/{uid}",
                          json={"department_ids": [shared_id]}, headers=_h(token))
        assert r.status_code == 400
        assert "共享区" in r.json()["detail"]


# ---- ⑥ 删部门：有用户 409（带数量）/ 无用户成功 ----
async def test_delete_department_with_users_conflict(seeded):
    async with _client() as c:
        token = await _login(c)
        with session_scope() as s:
            legal_id, tech_id = _dept_ids(s, "法务部", "技术部")
        # 法务部下有用户（legal1）→ 409 且带数量
        r = await c.delete(f"/api/admin/departments/{legal_id}", headers=_h(token))
        assert r.status_code == 409
        detail = r.json()["detail"]
        assert "用户" in detail and "个" in detail  # 数量文案（admin + legal1 = 2）
        # 新建无用户部门 → 删除成功
        r2 = await c.post("/api/admin/departments",
                          json={"name": "空部门"}, headers=_h(token))
        assert r2.status_code == 200
        empty_id = r2.json()["id"]
        r3 = await c.delete(f"/api/admin/departments/{empty_id}", headers=_h(token))
        assert r3.status_code == 200


# ---- ⑦ 删除后用户列表无孤儿 id（部门删除后 UserDepartment 不残留） ----
async def test_no_orphan_department_ids(seeded):
    async with _client() as c:
        token = await _login(c)
        # 新建「临时部」，把 legal1、tech1 移入
        r = await c.post("/api/admin/departments",
                         json={"name": "临时部"}, headers=_h(token))
        assert r.status_code == 200
        tmp_id = r.json()["id"]
        with session_scope() as s:
            uid = s.query(User).filter(User.username == "legal1").first().id
            tech1_id = s.query(User).filter(User.username == "tech1").first().id
            legal_id = s.query(Department).filter(Department.name == "法务部").first().id
        for t in (uid, tech1_id):
            r2 = await c.patch(f"/api/admin/users/{t}",
                               json={"department_ids": [tmp_id]}, headers=_h(token))
            assert r2.status_code == 200
        # 有用户占用 → 409；移走后删除成功
        r3 = await c.delete(f"/api/admin/departments/{tmp_id}", headers=_h(token))
        assert r3.status_code == 409
        for t in (uid, tech1_id):
            r4 = await c.patch(f"/api/admin/users/{t}",
                               json={"department_ids": [legal_id]}, headers=_h(token))
            assert r4.status_code == 200
        r5 = await c.delete(f"/api/admin/departments/{tmp_id}", headers=_h(token))
        assert r5.status_code == 200
        # 用户列表无孤儿 id：每个用户的 department_ids 都不含已删部门
        rows = (await c.get("/api/admin/users", headers=_h(token))).json()
        assert rows  # 平铺数组（不传 page）
        for u in rows:
            assert tmp_id not in (u["department_ids"] or [])
        # 库内 UserDepartment 无残留行
        with session_scope() as s:
            orphan = s.query(UserDepartment).filter(
                UserDepartment.department_id == tmp_id).count()
            assert orphan == 0


# ---- 角色权限沿用：dept_admin 改角色 403 ----
async def test_dept_admin_cannot_change_role(seeded):
    async with _client() as c:
        token = await _login(c)
        with session_scope() as s:
            tech_id = s.query(Department).filter(Department.name == "技术部").first().id
        # 建 dept_admin + user，均无密码；直接签发 dept_admin JWT
        r = await _create_user(c, token, "boss2", "dept_admin", [tech_id])
        assert r.status_code == 200
        with session_scope() as s:
            boss_id = s.query(User).filter(User.username == "boss2").first().id
            tech1_id = s.query(User).filter(User.username == "tech1").first().id
        from docspace.admin_auth import create_token
        from docspace.config import settings
        boss_token = create_token(boss_id, seeded["tenant_id"], "dept_admin",
                                  settings.admin_secret)
        # dept_admin 改普通用户角色 → 403
        r2 = await c.patch(f"/api/admin/users/{tech1_id}",
                           json={"role": "dept_admin"}, headers=_h(boss_token))
        assert r2.status_code == 403
        # dept_admin 改姓名/部门（可见范围内）→ 200
        r3 = await c.patch(f"/api/admin/users/{tech1_id}",
                           json={"username": "tech1b"}, headers=_h(boss_token))
        assert r3.status_code == 200
