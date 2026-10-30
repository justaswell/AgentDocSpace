"""升级：幂等建表/补列 + schema_versions 版本记录。

用法: python -m scripts.upgrade
重复执行无副作用（列存在跳过、版本已记录跳过）。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

CURRENT_VERSION = "m21"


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
    from docspace.id_migration import IdMigrationService, migrate_local_account_setting
    from docspace.ids import next_id
    from docspace.models import Base

    migration = IdMigrationService(engine)
    migration.migrate()  # 新 BIGINT 外键表创建前，先迁移存量 ID

    Base.metadata.create_all(engine)  # 新表（幂等）
    insp = inspect(engine)
    added = []
    _ensure_column(engine, insp, "users", "auth_version", "INTEGER NOT NULL DEFAULT 0")
    if _ensure_column(engine, insp, "users", "password_hash", "TEXT NULL"):
        added.append("users.password_hash")
    if _ensure_column(engine, insp, "users", "status", "VARCHAR(20) NOT NULL DEFAULT 'active'"):
        added.append("users.status")
    if _ensure_column(engine, insp, "documents", "is_exportable", "BOOLEAN NOT NULL DEFAULT 0"):
        added.append("documents.is_exportable")
    if _ensure_column(engine, insp, "users", "is_deleted", "BOOLEAN NOT NULL DEFAULT 0"):
        added.append("users.is_deleted")
    if _ensure_column(
        engine, insp, "departments", "is_qualification", "BOOLEAN NOT NULL DEFAULT 0"
    ):
        added.append("departments.is_qualification")
    # 每租户幂等创建资质库部门（存量租户；新租户由 ensure_qualification_department 懒创建）
    with engine.begin() as conn:
        for (tid,) in conn.execute(text("SELECT id FROM tenants")).fetchall():
            exists = conn.execute(
                text("SELECT COUNT(*) FROM departments WHERE tenant_id=:t AND is_qualification=1"),
                {"t": tid},
            ).scalar()
            if not exists:
                conn.execute(
                    text(
                        "INSERT INTO departments (id, tenant_id, name, is_shared, is_qualification) "
                        "VALUES (:i, :t, '资质库', 0, 1)"
                    ),
                    {"i": next_id(engine), "t": tid},
                )
    if _ensure_column(engine, insp, "qualifications", "description", "VARCHAR(512) NULL"):
        added.append("qualifications.description")
    if _ensure_column(engine, insp, "qualifications", "edited_fields", "VARCHAR(256) NULL"):
        added.append("qualifications.edited_fields")
    if _ensure_column(engine, insp, "qualifications", "details", "TEXT NULL"):
        added.append("qualifications.details")
    # M15：清理 admin 残留的 UserDepartment（seed.py 旧版曾绑定，导致部门无法删除）
    # SQLite 不支持 DELETE ... JOIN，用子查询兼容
    with engine.begin() as conn:
        conn.execute(
            text(
                "DELETE FROM user_departments WHERE user_id IN "
                "(SELECT id FROM users WHERE role = 'admin')"
            )
        )
    # MySQL：api_key_hash 允许 NULL（吊销密钥用）；SQLite 不支持 MODIFY，跳过
    if engine.dialect.name == "mysql":
        with engine.begin() as conn:
            conn.execute(text("ALTER TABLE users MODIFY api_key_hash VARCHAR(64) NULL"))
    # M16：qualifications 唯一约束从 (document_id, page, seq) 改为 (document_id, name, category)
    # MySQL 需删旧约束/索引 + 建新索引；SQLite create_all 已建新约束，无需额外处理
    if engine.dialect.name == "mysql":
        with engine.begin() as conn:
            # 幂等检查：新索引已存在则跳过整个 M16 块
            idx_exists = conn.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.STATISTICS "
                    "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'qualifications' "
                    "AND INDEX_NAME = 'uq_qual_doc_name_cat'"
                )
            ).scalar()
            if not idx_exists:
                # 删除旧的唯一约束/索引（名称可能不固定，从 information_schema 查）
                old_constraints = conn.execute(
                    text(
                        "SELECT CONSTRAINT_NAME FROM information_schema.TABLE_CONSTRAINTS "
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'qualifications' "
                        "AND CONSTRAINT_TYPE = 'UNIQUE' AND CONSTRAINT_NAME != 'uq_qual_doc_name_cat'"
                    )
                ).fetchall()
                for (cname,) in old_constraints:
                    try:
                        conn.execute(text(f"ALTER TABLE qualifications DROP INDEX `{cname}`"))
                    except Exception:
                        pass  # FK 依赖的索引无法删除，跳过
                # 去重：保留每组 (document_id, name, category) id 最大的记录
                # MySQL 1093 限制：DELETE 子查询不能直接引用目标表，需嵌套一层
                conn.execute(
                    text(
                        "DELETE FROM qualifications WHERE id NOT IN ("
                        "SELECT id FROM ("
                        "SELECT MAX(id) AS id FROM qualifications "
                        "GROUP BY document_id, name, category) AS t)"
                    )
                )
                # 建新唯一索引（上面已做 idx_exists 幂等检查）
                conn.execute(
                    text(
                        "CREATE UNIQUE INDEX uq_qual_doc_name_cat "
                        "ON qualifications (document_id, name, category)"
                    )
                )
    elif engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            # 先去重（与 MySQL 分支保持一致）
            conn.execute(
                text(
                    "DELETE FROM qualifications WHERE id NOT IN ("
                    "SELECT MAX(id) FROM qualifications "
                    "GROUP BY document_id, name, category)"
                )
            )
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_qual_doc_name_cat "
                    "ON qualifications (document_id, name, category)"
                )
            )
    # M17: 归集进度细化——文档级 + 图片级
    if _ensure_column(engine, insp, "collect_tasks", "total_images", "INTEGER NOT NULL DEFAULT 0"):
        added.append("collect_tasks.total_images")
    if _ensure_column(engine, insp, "collect_tasks", "done_images", "INTEGER NOT NULL DEFAULT 0"):
        added.append("collect_tasks.done_images")
    # M18: QA embedding — qa_pairs.embedding (TEXT NULL, JSON-serialized float array)
    if _ensure_column(engine, insp, "qa_pairs", "embedding", "TEXT NULL"):
        added.append("qa_pairs.embedding")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_versions ("
                "version VARCHAR(20) PRIMARY KEY, upgraded_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
            )
        )
    from docspace.credentials import rotate_legacy_keys

    rotate_legacy_keys(engine)
    from docspace.sync_credentials import initialize_sync_keys

    initialize_sync_keys(engine)
    migrate_local_account_setting(engine)
    migration.update_local_configuration()
    with engine.begin() as conn:
        exists = conn.execute(
            text("SELECT COUNT(*) FROM schema_versions WHERE version=:v"), {"v": CURRENT_VERSION}
        ).scalar()
        if not exists:
            conn.execute(
                text("INSERT INTO schema_versions (version) VALUES (:v)"), {"v": CURRENT_VERSION}
            )
    return CURRENT_VERSION


def main() -> None:
    from docspace.db import init_engine

    init_engine()
    version = upgrade_engine()
    print(f"升级完成，当前版本: {version}")


if __name__ == "__main__":
    sys.exit(main())
