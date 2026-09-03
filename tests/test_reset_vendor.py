"""scripts/reset_vendor：存量库厂商账号迁移（vendor_ops → tzdx + 重置密码，幂等）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from docspace.admin_auth import hash_password, verify_password
from docspace.config import settings
from docspace.db import init_engine, get_engine, session_scope
from docspace.models import Base, User
from reset_vendor import reset_vendor


@pytest.fixture()
def db(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/reset_vendor.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        yield session


def _mk_vendor(session, username="vendor_ops", password="vendor123"):
    u = User(tenant_id=None, username=username, role="vendor",
             password_hash=hash_password(password))
    session.add(u)
    session.flush()
    return u


def _use_new_creds(monkeypatch):
    """切到配置里的新厂商账号（默认 tzdx / TzDx&**facai66）。"""
    monkeypatch.setattr(settings, "seed_vendor_username", "tzdx")
    monkeypatch.setattr(settings, "seed_vendor_password", "TzDx&**facai66")


def test_migrate_legacy_vendor(db, monkeypatch, capsys):
    _use_new_creds(monkeypatch)
    legacy = _mk_vendor(db, "vendor_ops", "vendor123")

    rc = reset_vendor(db)
    assert rc == 0
    db.expire_all()
    renamed = db.query(User).filter(User.username == "tzdx").first()
    assert renamed is not None and renamed.role == "vendor"
    assert db.query(User).filter(User.username == "vendor_ops").first() is None
    assert verify_password("TzDx&**facai66", renamed.password_hash) is True
    assert verify_password("vendor123", renamed.password_hash) is False
    assert "已改名" in capsys.readouterr().out

    # 幂等：重跑只重置密码
    assert reset_vendor(db) == 0
    db.expire_all()
    assert db.query(User).filter(User.username == "tzdx").count() == 1


def test_username_conflict_keeps_legacy_name(db, monkeypatch, capsys):
    _use_new_creds(monkeypatch)
    legacy = _mk_vendor(db, "vendor_ops", "vendor123")
    _mk_vendor(db, "tzdx", "OldPw2023x")

    assert reset_vendor(db) == 0
    db.expire_all()
    assert db.query(User).filter(User.username == "vendor_ops").first() is not None
    assert verify_password("TzDx&**facai66", legacy.password_hash) is True
    assert "无法改名" in capsys.readouterr().out


def test_no_vendor_returns_1(db, monkeypatch):
    _use_new_creds(monkeypatch)
    assert reset_vendor(db) == 1


def test_refuses_weak_vendor_password(db, monkeypatch, capsys):
    """配置仍是弱口令 vendor123 时拒绝执行，防止换名不换弱密码。"""
    monkeypatch.setattr(settings, "seed_vendor_username", "tzdx")
    monkeypatch.setattr(settings, "seed_vendor_password", "vendor123")
    _mk_vendor(db, "vendor_ops", "vendor123")
    assert reset_vendor(db) == 1
    assert "过弱" in capsys.readouterr().out
