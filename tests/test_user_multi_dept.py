"""Task 2: 普通用户多部门。"""
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Tenant, User, UserDepartment


def _seed(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        t = Tenant(name="测试客户")
        session.add(t)
        session.flush()
        tid = t.id
        for name in ("技术部", "市场部", "共享区"):
            session.add(Department(tenant_id=tid, name=name,
                                   is_shared=(name == "共享区")))
        admin = User(tenant_id=tid, username="admin", role="admin", status="active")
        session.add(admin)
        session.flush()
        session.commit()
        return {"tenant_id": tid, "admin_id": admin.id}


def _payload(tenant_id, uid, role="admin"):
    return {"tenant_id": tenant_id, "user_id": uid, "role": role}


def test_create_user_with_multi_departments(tmp_path):
    from docspace.admin import create_user
    from fastapi import HTTPException, Response

    s = _seed(tmp_path)
    try:
        create_user({"username": "张三", "role": "user",
                     "department_ids": [1, 2]}, Response(),
                    _payload(s["tenant_id"], s["admin_id"]))
    except HTTPException:
        pass
    with session_scope() as session:
        u = session.query(User).filter(User.username == "张三").first()
        depts = {ud.department_id for ud in session.query(UserDepartment)
                 .filter(UserDepartment.user_id == u.id).all()}
        assert depts == {1, 2}


def test_create_user_requires_at_least_one_department(tmp_path):
    from docspace.admin import create_user
    from fastapi import HTTPException, Response

    s = _seed(tmp_path)
    with pytest.raises(HTTPException) as e:
        create_user({"username": "李四", "role": "user", "department_ids": []},
                    Response(), _payload(s["tenant_id"], s["admin_id"]))
    assert e.value.status_code == 400
