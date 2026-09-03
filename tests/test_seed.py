from docspace.admin_auth import verify_password
from docspace.config import settings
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


def test_seed_demo_admin_reads_settings(tmp_path, monkeypatch):
    """超管账号由配置文件（settings.seed_admin_*）驱动，代码不再硬编码用户名/密码。"""
    monkeypatch.setattr(settings, "seed_admin_username", "boss")
    monkeypatch.setattr(settings, "seed_admin_password", "S3cret!Xy")
    init_engine(f"sqlite:///{tmp_path}/t2.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        assert "admin_key" in keys
        admin = session.query(User).filter(User.role == "admin").first()
        assert admin is not None
        assert admin.username == "boss"          # 用户名取自配置
        assert admin.username != "admin"          # 旧弱口令默认名不再出现
        assert verify_password("S3cret!Xy", admin.password_hash) is True
        assert verify_password("admin123", admin.password_hash) is False


def test_seed_demo_vendor_reads_settings(tmp_path, monkeypatch):
    """厂商账号同样由配置文件（settings.seed_vendor_*）驱动（tzdx / 明文存配置）。"""
    monkeypatch.setattr(settings, "seed_vendor_username", "ops")
    monkeypatch.setattr(settings, "seed_vendor_password", "Opx!2023Zx9")
    init_engine(f"sqlite:///{tmp_path}/t3.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        vendor = session.query(User).filter(User.role == "vendor").first()
        assert vendor is not None
        assert vendor.username == "ops"
        assert vendor.username != "vendor_ops"    # 旧弱口令默认名不再出现
        assert vendor.tenant_id is None
        assert verify_password("Opx!2023Zx9", vendor.password_hash) is True
        assert verify_password("vendor123", vendor.password_hash) is False
