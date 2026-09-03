from sqlalchemy.orm import Session

from docspace.admin_auth import hash_password
from docspace.config import settings
from docspace.models import Department, Tenant, User, UserDepartment
from docspace.security import generate_api_key, hash_api_key


def seed_demo(session: Session) -> dict:
    """创建演示租户与用户，返回明文 API key（只打印一次）。"""
    tenant = Tenant(name="演示客户")
    session.add(tenant)
    session.flush()

    legal = Department(tenant_id=tenant.id, name="法务部")
    tech = Department(tenant_id=tenant.id, name="技术部")
    shared = Department(tenant_id=tenant.id, name="共享区", is_shared=True)
    session.add_all([legal, tech, shared])
    session.flush()

    def mk_user(username: str, role: str, depts: list[Department],
                tenant_id: int | None = tenant.id, password: str | None = None) -> str:
        key = generate_api_key()
        user = User(tenant_id=tenant_id, username=username,
                    api_key_hash=hash_api_key(key), role=role,
                    password_hash=hash_password(password) if password else None)
        session.add(user)
        session.flush()
        for d in depts:
            session.add(UserDepartment(user_id=user.id, department_id=d.id))
        return key

    # D8：超管恒为全部门，不绑定 UserDepartment
    # 超管账号密码收敛到配置文件（settings.seed_admin_*，env 可覆盖），不再硬编码
    admin_key = mk_user(settings.seed_admin_username, "admin", [],
                        password=settings.seed_admin_password)
    legal_key = mk_user("legal1", "user", [legal, shared], password="legal123")
    tech_key = mk_user("tech1", "user", [tech, shared], password="tech123")
    # 厂商账号收敛到配置文件（settings.seed_vendor_*，明文存配置，env 可覆盖）
    vendor_key = mk_user(settings.seed_vendor_username, "vendor", [],
                         tenant_id=None, password=settings.seed_vendor_password)

    session.commit()
    return {
        "tenant_id": tenant.id,
        "admin_key": admin_key,
        "legal_key": legal_key,
        "tech_key": tech_key,
        "vendor_key": vendor_key,
    }
