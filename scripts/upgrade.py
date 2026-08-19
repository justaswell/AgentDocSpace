"""升级：幂等建表/补列 + schema_versions 版本记录。

用法: python -m scripts.upgrade
重复执行无副作用（列存在跳过、版本已记录跳过）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

CURRENT_VERSION = "m11"


def _ensure_column(engine: Engine, insp, table: str, column: str, ddl: str) -> bool:
    if column in {c["name"] for c in insp.get_columns(table)}:
        return False
    with engine.begin() as conn:
        conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
    return True


def upgrade_engine(engine: Engine | None = None) -> str:
    """迁移到 CURRENT_VERSION；返回当前版本。"""
    if engine is None:
        from docspace.db import get_engine
        engine = get_engine()
    from docspace.models import Base

    Base.metadata.create_all(engine)  # 新表（幂等）
    insp = inspect(engine)
    added = []
    if _ensure_column(engine, insp, "users", "password_hash", "TEXT NULL"):
        added.append("users.password_hash")
    if _ensure_column(engine, insp, "users", "status",
                      "VARCHAR(20) NOT NULL DEFAULT 'active'"):
        added.append("users.status")
    if _ensure_column(engine, insp, "documents", "is_exportable",
                      "BOOLEAN NOT NULL DEFAULT 0"):
        added.append("documents.is_exportable")
    if _ensure_column(engine, insp, "users", "is_deleted",
                      "BOOLEAN NOT NULL DEFAULT 0"):
        added.append("users.is_deleted")
    if _ensure_column(engine, insp, "departments", "is_qualification",
                      "BOOLEAN NOT NULL DEFAULT 0"):
        added.append("departments.is_qualification")
    # 每租户幂等创建资质库部门（存量租户；新租户由 ensure_qualification_department 懒创建）
    with engine.begin() as conn:
        for (tid,) in conn.execute(text("SELECT id FROM tenants")).fetchall():
            exists = conn.execute(text(
                "SELECT COUNT(*) FROM departments WHERE tenant_id=:t AND is_qualification=1"),
                {"t": tid}).scalar()
            if not exists:
                conn.execute(text(
                    "INSERT INTO departments (tenant_id, name, is_shared, is_qualification) "
                    "VALUES (:t, '资质库', 0, 1)"), {"t": tid})
    # MySQL：api_key_hash 允许 NULL（吊销密钥用）；SQLite 不支持 MODIFY，跳过
    if engine.dialect.name == "mysql":
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE users MODIFY api_key_hash VARCHAR(64) NULL"))
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE IF NOT EXISTS schema_versions ("
            "version VARCHAR(20) PRIMARY KEY, upgraded_at DATETIME DEFAULT CURRENT_TIMESTAMP)"))
        exists = conn.execute(
            text("SELECT COUNT(*) FROM schema_versions WHERE version=:v"),
            {"v": CURRENT_VERSION}).scalar()
        if not exists:
            conn.execute(text("INSERT INTO schema_versions (version) VALUES (:v)"),
                         {"v": CURRENT_VERSION})
    return CURRENT_VERSION


def main() -> None:
    from docspace.db import init_engine

    init_engine()
    version = upgrade_engine()
    print(f"升级完成，当前版本: {version}")


if __name__ == "__main__":
    sys.exit(main())
