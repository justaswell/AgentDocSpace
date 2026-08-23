from docspace.db import init_engine, get_engine, session_scope
from docspace.models import Base, Tenant, Department, User, UserDepartment
from docspace.seed import seed_demo
from docspace.security import hash_api_key


def test_seed_demo(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        assert session.query(Tenant).count() == 1
        assert session.query(Department).count() == 3  # 法务部/技术部/共享区
        assert session.query(User).count() == 4        # vendor/admin/legal/tech
        assert session.query(UserDepartment).count() == 4  # legal2 + tech2（admin D8 不绑定）
        # key 只存哈希
        user = session.query(User).filter(User.username == "legal1").first()
        assert user.api_key_hash != keys["legal_key"]
        assert user.api_key_hash == hash_api_key(keys["legal_key"])
        # vendor 无租户
        vendor = session.query(User).filter(User.role == "vendor").first()
        assert vendor.tenant_id is None
        # 共享区标记
        shared = session.query(Department).filter(Department.name == "共享区").first()
        assert shared.is_shared is True
