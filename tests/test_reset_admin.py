"""scripts/reset_admin 弱口令治理：存量库超管迁移（改名 + 重置密码，幂等）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from docspace.admin_auth import hash_password, verify_password
from docspace.config import settings
from docspace.db import init_engine, get_engine, session_scope
from docspace.models import Base, User
from reset_admin import reset_admin


@pytest.fixture()
def db(tmp_path):
    """独立 sqlite 库（每次测试一个文件，避免模块级 engine 复用串库）。"""
    init_engine(f"sqlite:///{tmp_path}/reset.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        yield session


def _mk_user(session, username, role="admin", password="admin123"):
    u = User(tenant_id=None, username=username, role=role,
             password_hash=hash_password(password))
    session.add(u)
    session.flush()
    return u


def _use_new_creds(monkeypatch):
    """切换到配置里的新超管账号（默认值即 ry19 / Tzdx*%!2023，此处显式指定更稳）。"""
    monkeypatch.setattr(settings, "seed_admin_username", "ry19")
    monkeypatch.setattr(settings, "seed_admin_password", "Tzdx*%!2023")


def test_migrate_legacy_admin(db, monkeypatch, capsys):
    _use_new_creds(monkeypatch)
    legacy = _mk_user(db, "admin")  # 旧版 init_db 创建的弱口令超管

    rc = reset_admin(db)
    assert rc == 0
    db.expire_all()
    renamed = db.query(User).filter(User.username == "ry19").first()
    assert renamed is not None and renamed.role == "admin"
    assert db.query(User).filter(User.username == "admin").first() is None
    assert verify_password("Tzdx*%!2023", renamed.password_hash) is True
    assert verify_password("admin123", renamed.password_hash) is False
    assert "已改名" in capsys.readouterr().out

    # 幂等：再次执行只重置密码，不报错、不改名出错
    rc2 = reset_admin(db)
    assert rc2 == 0
    db.expire_all()
    assert db.query(User).filter(User.username == "ry19").count() == 1
    assert verify_password("Tzdx*%!2023",
                           db.query(User).filter(User.username == "ry19").first().password_hash)


def test_username_conflict_keeps_legacy_name(db, monkeypatch, capsys):
    """新用户名已被占用 → 保留原名仅重置密码，并输出告警。"""
    _use_new_creds(monkeypatch)
    legacy = _mk_user(db, "admin")
    _mk_user(db, "ry19")  # 占用方（如运维自建账号）

    rc = reset_admin(db)
    assert rc == 0
    db.expire_all()
    assert db.query(User).filter(User.username == "admin").first() is not None
    assert verify_password("Tzdx*%!2023", legacy.password_hash) is True
    assert "无法改名" in capsys.readouterr().out


def test_no_admin_returns_1(db, monkeypatch):
    _use_new_creds(monkeypatch)
    _mk_user(db, "tech1", role="user")
    assert reset_admin(db) == 1


def test_refuses_legacy_weak_password(db, monkeypatch, capsys):
    """配置仍是已被攻破的 admin123 时拒绝执行，防止「换了名字没换密码」。"""
    monkeypatch.setattr(settings, "seed_admin_username", "ry19")
    monkeypatch.setattr(settings, "seed_admin_password", "admin123")
    _mk_user(db, "admin")
    assert reset_admin(db) == 1
    assert "admin123" in capsys.readouterr().out
