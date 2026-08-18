"""用户管理改造测试（方案 2026-08-18-user-management-design 第 5 节 T1–T9）。

T1 删除用户 ｜ T2 删除后重建同名 ｜ T3 dept_admin 多部门 MCP 可见性
T4 dept_admin 后台收窄 ｜ T5 超管回归 ｜ T6 新建校验 ｜ T7 user 登录拒绝
T8 停用断 MCP（漏洞修复回归）｜ T9 vendor 不受影响
"""
import httpx
import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base, Department, Document, User, UserDepartment
from docspace.seed import seed_demo
from docspace.services import ingest_document, list_docs


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        legal = session.query(Department).filter(Department.name == "法务部").first()
        ingest_document(session, keys["tenant_id"], tech.id, "技术方案.md", "技术方案.md",
                        "# 技术方案\n内容".encode())
        ingest_document(session, keys["tenant_id"], legal.id, "合同.md", "合同.md",
                        "# 合同\n内容".encode())
        return keys


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _login(c, username="admin", password="admin123"):
    r = await c.post("/api/admin/login", json={"username": username, "password": password})
    return r


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _dept_ids(session, *names: str) -> list[int]:
    ids = []
    for n in names:
        ids.append(session.query(Department).filter(Department.name == n).first().id)
    return ids


async def _create_user(c, token, username, role, dept_ids, generate_key=False):
    r = await c.post("/api/admin/users",
                     json={"username": username, "role": role,
                           "department_ids": dept_ids, "generate_key": generate_key},
                     headers=_h(token))
    return r


# ---- T1 删除用户：列表消失 / 登录拒绝 / MCP key 失效 ----
async def test_t1_delete_user(seeded):
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        assert t.status_code == 200
        token = t.json()["token"]
        # 删除 seed 的 legal1（有密码 + 有 key）
        with session_scope() as s:
            uid = s.query(User).filter(User.username == "legal1").first().id
        assert resolve_api_key(seeded["legal_key"]) is not None
        r = await c.delete(f"/api/admin/users/{uid}", headers=_h(token))
        assert r.status_code == 200
        # 列表消失
        rows = (await c.get("/api/admin/users", headers=_h(token))).json()
        assert all(u["username"] != "legal1" for u in rows)
        # 后台登录拒绝（已删账号视为不存在）
        r2 = await _login(c, "legal1", "legal123")
        assert r2.status_code == 401
        # MCP key 失效
        assert resolve_api_key(seeded["legal_key"]) is None
        # 用户名已释放为 {username}__deleted_{id}
        with session_scope() as s:
            u = s.query(User).filter(User.id == uid).first()
            assert u.is_deleted is True and u.api_key_hash is None
            assert u.username == f"legal1__deleted_{uid}"


# ---- T2 删除后重建同名 ----
async def test_t2_recreate_same_name(seeded):
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        token = t.json()["token"]
        with session_scope() as s:
            uid = s.query(User).filter(User.username == "legal1").first().id
            tech_id = s.query(Department).filter(Department.name == "技术部").first().id
        assert (await c.delete(f"/api/admin/users/{uid}", headers=_h(token))).status_code == 200
        r = await _create_user(c, token, "legal1", "user", [tech_id])
        assert r.status_code == 200
        rows = (await c.get("/api/admin/users", headers=_h(token))).json()
        assert any(u["username"] == "legal1" for u in rows)


# ---- T3 dept_admin 多部门：MCP 仅可见指定部门 + 共享区，越权 PermissionError ----
async def test_t3_dept_admin_mcp_scope(seeded):
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        token = t.json()["token"]
        with session_scope() as s:
            tech_id, shared_id = _dept_ids(s, "技术部", "共享区")
        r = await _create_user(c, token, "dept_boss", "dept_admin",
                               [tech_id], generate_key=True)
        assert r.status_code == 200
        key = r.json()["key"]
        ctx = resolve_api_key(key)
        assert ctx is not None and ctx.role == "dept_admin"
        assert ctx.allowed_department_ids == sorted([tech_id, shared_id])
        # MCP list 顶层：只见 技术部 + 共享区
        from docspace.db import session_scope as ss
        with ss() as s:
            top = list_docs(s, ctx)
        assert top["directories"] == ["共享区", "技术部"]
        # 越权读法务部 → PermissionError
        with ss() as s:
            with pytest.raises(PermissionError):
                from docspace.services import read_doc
                read_doc(s, ctx, "法务部/合同.md")


# ---- T4 dept_admin 后台：文档/部门/用户列表收窄 + 上传越权 403 ----
async def test_t4_dept_admin_admin_scope(seeded):
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        token = t.json()["token"]
        with session_scope() as s:
            tech_id, shared_id = _dept_ids(s, "技术部", "共享区")
        await _create_user(c, token, "dept_boss", "dept_admin", [tech_id],
                           generate_key=True)
        # dept_admin 可登录后台（D5）
        r2 = await _login(c, "dept_boss", None)  # 无密码，应 401——需先设密码
        assert r2.status_code == 401
        with session_scope() as s:
            u = s.query(User).filter(User.username == "dept_boss").first()
            from docspace.admin_auth import hash_password
            u.password_hash = hash_password("boss123")
            s.commit()
        t2 = await _login(c, "dept_boss", "boss123")
        assert t2.status_code == 200
        token2 = t2.json()["token"]
        # 文档列表：仅技术部（法务部的合同.md 不可见）
        docs = (await c.get("/api/admin/docs", headers=_h(token2))).json()
        paths = [d["path"] for d in docs]
        assert "技术方案.md" in paths and "合同.md" not in paths
        # dept 参数过滤：dept_admin 指定自己部门 → 该部门文档；指定不可见部门 → 403
        r_f = await c.get("/api/admin/docs?dept=技术部", headers=_h(token2))
        assert r_f.status_code == 200
        assert "技术方案.md" in [d["path"] for d in r_f.json()]
        r_403 = await c.get("/api/admin/docs?dept=法务部", headers=_h(token2))
        assert r_403.status_code == 403
        # 部门列表：仅技术部 + 共享区
        depts = (await c.get("/api/admin/departments", headers=_h(token2))).json()
        assert sorted(d["name"] for d in depts) == ["共享区", "技术部"]
        # 用户列表：只见与可见部门有交集的用户（tech1 是技术部+共享区 → 可见；legal1 是法务部+共享区 → 共享区交集 → 也可见）
        users = (await c.get("/api/admin/users", headers=_h(token2))).json()
        names = {u["username"] for u in users}
        assert "tech1" in names  # 技术部交集
        assert "admin" in names  # admin 恒全量（其 UserDepartment 与技术部有交集）
        # 上传到法务部 → 403；上传到技术部 → 200
        files = {"file": ("x.md", "# x".encode(), "text/markdown")}
        r403 = await c.post("/api/admin/upload", files=files,
                            data={"dept": "法务部"}, headers=_h(token2))
        assert r403.status_code == 403
        r200 = await c.post("/api/admin/upload", files=files,
                            data={"dept": "技术部", "path": "x.md"}, headers=_h(token2))
        assert r200.status_code == 200


# ---- T5 超管 admin：全部门回归 + 新建不存 UserDepartment ----
async def test_t5_admin_full_scope(seeded):
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        token = t.json()["token"]
        # 全部门可见（技术方案 + 合同都在）
        docs = (await c.get("/api/admin/docs", headers=_h(token))).json()
        assert {d["path"] for d in docs} >= {"技术方案.md", "合同.md"}
        # dept 参数过滤（admin）：技术部 → 只见技术方案；部门不存在 → 404
        r_f = await c.get("/api/admin/docs?dept=技术部", headers=_h(token))
        assert r_f.status_code == 200
        assert [d["path"] for d in r_f.json()] == ["技术方案.md"]
        r_404 = await c.get("/api/admin/docs?dept=不存在的部门", headers=_h(token))
        assert r_404.status_code == 404
        # 新建 admin：忽略 department_ids，不存 UserDepartment（D8）
        with session_scope() as s:
            tech_id = s.query(Department).filter(Department.name == "技术部").first().id
        r = await _create_user(c, token, "boss2", "admin", [tech_id])
        assert r.status_code == 200
        with session_scope() as s:
            u = s.query(User).filter(User.username == "boss2").first()
            assert u.role == "admin"
            assert s.query(UserDepartment).filter(
                UserDepartment.user_id == u.id).count() == 0
        # admin 视角用户列表须包含无部门关联的新超管（D8 不存 UserDepartment 的回归）
        rows = (await c.get("/api/admin/users", headers=_h(token))).json()
        assert any(u["username"] == "boss2" for u in rows)
        # admin MCP 全部门
        ctx = resolve_api_key(seeded["admin_key"])
        assert ctx.role == "admin"
        with session_scope() as s:
            all_dept_ids = {d.id for d in s.query(Department)
                            .filter(Department.tenant_id == seeded["tenant_id"]).all()}
        assert set(ctx.allowed_department_ids) == all_dept_ids


# ---- T6 新建校验：dept_admin 无部门 / user 无部门或多部门 → 400 ----
async def test_t6_create_validation(seeded):
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        token = t.json()["token"]
        with session_scope() as s:
            tech_id, legal_id = _dept_ids(s, "技术部", "法务部")
        r1 = await _create_user(c, token, "d1", "dept_admin", [])
        assert r1.status_code == 400
        r2 = await _create_user(c, token, "u1", "user", [])
        assert r2.status_code == 400
        r3 = await _create_user(c, token, "u2", "user", [tech_id, legal_id])
        assert r3.status_code == 200  # R4：普通用户放开为多部门（≥1）
        r4 = await _create_user(c, token, "d2", "dept_admin", [tech_id])
        assert r4.status_code == 200
        r5 = await _create_user(c, token, "x1", "super", [tech_id])
        assert r5.status_code == 400
        # 共享区自动对所有用户可见，不可作为「所属部门」显式指定（前后端双保险）
        with session_scope() as s:
            shared_id = s.query(Department).filter(Department.name == "共享区").first().id
        r6 = await _create_user(c, token, "u3", "user", [shared_id])
        assert r6.status_code == 400
        r7 = await _create_user(c, token, "d3", "dept_admin", [shared_id])
        assert r7.status_code == 400
        r8 = await _create_user(c, token, "d4", "dept_admin", [tech_id, shared_id])
        assert r8.status_code == 400


# ---- T7 普通用户登录后台 → 403 ----
async def test_t7_user_login_forbidden(seeded):
    async with _client() as c:
        r = await _login(c, "tech1", "tech123")
        assert r.status_code == 403
        assert "API key" in r.json()["detail"]
        # MCP 通道不受影响
        assert resolve_api_key(seeded["tech_key"]) is not None


# ---- T8 停用用户：登录拒绝 + MCP key 失效（D7 漏洞修复回归）----
async def test_t8_disabled_breaks_mcp(seeded):
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        token = t.json()["token"]
        with session_scope() as s:
            uid = s.query(User).filter(User.username == "tech1").first().id
        assert resolve_api_key(seeded["tech_key"]) is not None
        r = await c.patch(f"/api/admin/users/{uid}", json={"status": "disabled"},
                          headers=_h(token))
        assert r.status_code == 200
        r2 = await _login(c, "tech1", "tech123")
        assert r2.status_code == 403
        assert resolve_api_key(seeded["tech_key"]) is None  # 停用断 MCP（漏洞修复）


# ---- T9 vendor 不受影响（跨租户全量回归）----
async def test_t9_vendor_unaffected(seeded):
    async with _client() as c:
        r = await _login(c, "vendor_ops", "vendor123")
        assert r.status_code == 200
        token = r.json()["token"]
        tid = seeded["tenant_id"]
        r2 = await c.get(f"/api/admin/vendor/enter?tenant_id={tid}", headers=_h(token))
        assert r2.status_code == 200
        t2 = r2.json()["token"]
        docs = (await c.get("/api/admin/docs", headers=_h(t2))).json()
        assert {d["path"] for d in docs} >= {"技术方案.md", "合同.md"}
        # MCP vendor 跨租户全量
        ctx = resolve_api_key(seeded["vendor_key"])
        assert ctx.allowed_department_ids is None


# ---- 安全回归：dept_admin 不可提权/越权（security review 修复）----
async def _mk_dept_admin(c, token) -> tuple[str, int]:
    """建 dept_admin（管技术部）并设密码，返回 (token, uid)。"""
    with session_scope() as s:
        tech_id = s.query(Department).filter(Department.name == "技术部").first().id
    r = await _create_user(c, token, "dept_boss", "dept_admin", [tech_id])
    assert r.status_code == 200
    with session_scope() as s:
        u = s.query(User).filter(User.username == "dept_boss").first()
        from docspace.admin_auth import hash_password
        u.password_hash = hash_password("boss123")
        s.commit()
        uid = u.id
    t = await _login(c, "dept_boss", "boss123")
    assert t.status_code == 200
    return t.json()["token"], uid


async def test_security_dept_admin_cannot_promote(seeded):
    """dept_admin 不能创建超管、不能改他人角色、不能给 admin 发 key。"""
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        token = t.json()["token"]
        t2, uid = await _mk_dept_admin(c, token)
        with session_scope() as s:
            tech_id = s.query(Department).filter(Department.name == "技术部").first().id
            admin_uid = s.query(User).filter(User.username == "admin").first().id
        # 建 admin → 403
        r = await _create_user(c, t2, "evil_admin", "admin", [tech_id])
        assert r.status_code == 403
        # 改 admin 角色 → 403
        r2 = await c.patch(f"/api/admin/users/{admin_uid}", json={"role": "user"},
                           headers=_h(t2))
        assert r2.status_code == 403
        # 给 admin 生成密钥 → 403
        r3 = await c.post(f"/api/admin/users/{admin_uid}/key", headers=_h(t2))
        assert r3.status_code == 403
        # 删除 admin → 403
        r4 = await c.delete(f"/api/admin/users/{admin_uid}", headers=_h(t2))
        assert r4.status_code == 403
        # 不能操作自己
        r5 = await c.delete(f"/api/admin/users/{uid}", headers=_h(t2))
        assert r5.status_code == 400


async def test_security_dept_admin_doc_scope(seeded):
    """dept_admin 不能改/删/下载其他部门文档（doc_id 枚举防御）。"""
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        token = t.json()["token"]
        t2, _ = await _mk_dept_admin(c, token)
        with session_scope() as s:
            legal_doc = s.query(Document).filter(Document.path == "合同.md").first()
            legal_id = legal_doc.id
        # patch 法务部文档 → 403
        r = await c.patch(f"/api/admin/docs/{legal_id}", json={"is_exportable": True},
                          headers=_h(t2))
        assert r.status_code == 403
        # 删除 → 403
        r2 = await c.delete(f"/api/admin/docs/{legal_id}", headers=_h(t2))
        assert r2.status_code == 403
        # 下载 → 403
        r3 = await c.get(f"/api/admin/docs/{legal_id}/download", headers=_h(t2))
        assert r3.status_code == 403
        # 自己部门文档正常
        with session_scope() as s:
            tech_doc = s.query(Document).filter(Document.path == "技术方案.md").first()
            tech_id = tech_doc.id
        r4 = await c.patch(f"/api/admin/docs/{tech_id}", json={"is_exportable": True},
                           headers=_h(t2))
        assert r4.status_code == 200


async def test_security_deleted_token_invalid(seeded):
    """逻辑删除后，被删账号的旧 JWT 立即失效（_auth_header 查库校验）。"""
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        token = t.json()["token"]
        t2, uid = await _mk_dept_admin(c, token)
        r = await c.get("/api/admin/me", headers=_h(t2))
        assert r.status_code == 200
        # admin 删除 dept_boss → 其旧 token 立即 401
        r2 = await c.delete(f"/api/admin/users/{uid}", headers=_h(token))
        assert r2.status_code == 200
        r3 = await c.get("/api/admin/me", headers=_h(t2))
        assert r3.status_code == 401
