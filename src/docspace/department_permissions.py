"""后台、MCP 和外部同步共用的部门范围计算。"""

from sqlalchemy import select

from docspace.models import Department, UserDepartment


def visible_department_ids(session, tenant_id, user_id, role) -> set[int]:
    departments = session.scalars(select(Department).where(Department.tenant_id == tenant_id)).all()
    if role == "admin":
        return {d.id for d in departments}
    assigned = set(
        session.scalars(
            select(UserDepartment.department_id).where(UserDepartment.user_id == user_id)
        )
    )
    visible = {d.id for d in departments if d.id in assigned or d.is_shared}
    if role == "dept_admin":
        qualification = next((d for d in departments if d.is_qualification), None)
        if qualification:
            visible.add(qualification.id)
    return visible


def managed_department_ids(session, tenant_id: int, user_id: int, role: str) -> set[int]:
    """账户管理/注册审核使用明确授权，不能继承共享知识库的隐式可见权限。"""
    query = select(Department.id).where(
        Department.tenant_id == tenant_id,
        Department.is_shared.is_(False),
        Department.is_qualification.is_(False),
    )
    if role == "admin":
        return set(session.scalars(query))
    if role != "dept_admin":
        return set()
    query = query.join(UserDepartment, UserDepartment.department_id == Department.id).where(
        UserDepartment.user_id == user_id
    )
    return set(session.scalars(query))
