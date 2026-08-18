"""Task 3: 资质库部门可见性（admin/vendor/dept_admin 默认拥有；user 按分配）。"""
from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Tenant, User, UserDepartment
from docspace.security import hash_api_key


def _seed(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        t = Tenant(name="测试客户")
        session.add(t)
        session.flush()
        tid = t.id
        tech = Department(tenant_id=tid, name="技术部")
        qual = Department(tenant_id=tid, name="资质库", is_qualification=True)
        session.add_all([tech, qual])
        session.flush()
        dept_admin = User(tenant_id=tid, username="dadmin", role="dept_admin",
                          api_key_hash=hash_api_key("k1"), status="active")
        plain = User(tenant_id=tid, username="user1", role="user",
                     api_key_hash=hash_api_key("k2"), status="active")
        session.add_all([dept_admin, plain])
        session.flush()
        session.add(UserDepartment(user_id=dept_admin.id, department_id=tech.id))
        session.commit()
        return {"tid": tid, "tech": tech.id, "qual": qual.id}


def _dept_by_name(ids):
    from docspace.models import Department
    with session_scope() as session:
        names = {d.name for d in session.query(Department)
                 .filter(Department.id.in_(ids or [])).all()}
    return "资质库" in names


def test_dept_admin_sees_qualification_department(tmp_path):
    _seed(tmp_path)
    ctx = resolve_api_key("k1")
    assert ctx.role == "dept_admin"
    assert _dept_by_name(ctx.allowed_department_ids) is True


def test_plain_user_without_grant_does_not_see_qual(tmp_path):
    _seed(tmp_path)
    ctx = resolve_api_key("k2")
    assert _dept_by_name(ctx.allowed_department_ids) is False
