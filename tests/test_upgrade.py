import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import pytest
from sqlalchemy import create_engine, inspect, text


@pytest.fixture()
def old_db(tmp_path):
    """构造 M1 时代的旧库：users/documents 无 M4 新列。"""
    engine = create_engine(f"sqlite:///{tmp_path}/old.db")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, tenant_id INTEGER, "
            "username VARCHAR(128), api_key_hash VARCHAR(64) NOT NULL, "
            "role VARCHAR(20), created_at DATETIME)"))
        conn.execute(text(
            "CREATE TABLE documents (id INTEGER PRIMARY KEY, tenant_id INTEGER, "
            "department_id INTEGER, path VARCHAR(512), original_name VARCHAR(256), "
            "format VARCHAR(16), size_bytes BIGINT, status VARCHAR(20), "
            "created_at DATETIME, updated_at DATETIME)"))
    return engine


def test_upgrade_adds_columns(old_db):
    from upgrade import upgrade_engine

    upgrade_engine(old_db)
    insp = inspect(old_db)
    user_cols = {c["name"] for c in insp.get_columns("users")}
    assert {"password_hash", "status"}.issubset(user_cols)
    doc_cols = {c["name"] for c in insp.get_columns("documents")}
    assert "is_exportable" in doc_cols
    assert "schema_versions" in insp.get_table_names()


def test_upgrade_idempotent(old_db):
    from upgrade import upgrade_engine

    upgrade_engine(old_db)
    with old_db.connect() as conn:
        first = conn.execute(text("SELECT COUNT(*) FROM schema_versions")).scalar()
    upgrade_engine(old_db)  # 第二次无副作用
    with old_db.connect() as conn:
        second = conn.execute(text("SELECT COUNT(*) FROM schema_versions")).scalar()
    assert first >= 1
    assert second == first  # 幂等：重复升级不新增版本记录
