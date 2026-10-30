"""m20 停服迁移：备份、持久映射、复制原文/视图、改列及引用、恢复外键。

DDL 不能回滚，因此按阶段记录进度并支持重跑。旧对象和旧视图保留作回退，
不会删除共享桶的其他前缀。执行前必须停止所有写入进程。
"""

import json
import os
import shutil
from datetime import datetime
from pathlib import Path

from sqlalchemy import inspect, text

from docspace.config import settings
from docspace.credentials import cipher
from docspace.ids import next_id
from docspace.models import Base, IdGeneratorState, IdMigrationMap

LEGACY_MAX = (1 << 32) - 1
OBJECT_TABLES = {
    "user": "users",
    "tenant": "tenants",
    "department": "departments",
    "knowledge_base": "departments",
    "document": "documents",
    "registration_request": "registration_requests",
    "qa_pair": "qa_pairs",
    "qualification": "qualifications",
    "collect_task": "collect_tasks",
}


def _done(connection, version):
    return bool(
        connection.execute(
            text("SELECT version FROM schema_versions WHERE version=:v"), {"v": version}
        ).first()
    )


def _mark(connection, version):
    connection.execute(
        text("INSERT IGNORE INTO schema_versions (version) VALUES (:v)"), {"v": version}
    )


def _references(tables):
    refs = []
    for table in Base.metadata.tables.values():
        if table.name not in tables or table.name in ("id_generator_state", "id_migration_map"):
            continue
        for column in table.columns:
            if column.name not in tables[table.name]:
                continue
            if column.name == "id":
                refs.append((table.name, column.name, table.name, column.nullable))
            elif column.foreign_keys:
                target = next(iter(column.foreign_keys)).column.table.name
                refs.append((table.name, column.name, target, column.nullable))
    if "registration_requests" in tables:
        refs.append(("registration_requests", "department_id", "departments", False))
    if "audit_logs" in tables:
        refs.append(("audit_logs", "object_id", None, True))
    return refs


def _backup(engine):
    from scripts.backup_database import backup_database

    # 目录和 SQL 均含凭据，限制本机访问；旧 MinIO 对象在迁移中只复制、不删除。
    out = Path("backups") / ("before-m20-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    out.mkdir(parents=True, mode=0o700)
    backup_database(out / "database.sql", engine.url)
    if Path(".env").exists():
        shutil.copy2(".env", out / "config.env")
        os.chmod(out / "config.env", 0o600)
    if Path(settings.views_dir).exists():
        shutil.copytree(settings.views_dir, out / "views")
    return out


def migrate_ids(engine):
    if engine.dialect.name != "mysql":
        raise RuntimeError("m20 ID 迁移要求 MySQL")
    inspector = inspect(engine)
    if "tenants" not in inspector.get_table_names():
        return
    with engine.connect() as lock:
        acquired = lock.execute(
            text("SELECT GET_LOCK(CONCAT(DATABASE(), '_m20_ids'), 30)")
        ).scalar()
        lock.commit()
        if acquired != 1:
            raise RuntimeError("另一个 ID 迁移正在进行")
        try:
            _migrate_locked(engine)
        finally:
            lock.execute(text("SELECT RELEASE_LOCK(CONCAT(DATABASE(), '_m20_ids'))"))
            lock.commit()


def _migrate_locked(engine):
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS schema_versions (version VARCHAR(20) PRIMARY KEY, upgraded_at DATETIME DEFAULT CURRENT_TIMESTAMP)"
            )
        )
        if _done(conn, "m20_ids"):
            return
    inspector = inspect(engine)
    tables = {
        name: {c["name"]: c for c in inspector.get_columns(name)}
        for name in inspector.get_table_names()
    }
    refs = _references(tables)
    # 禁止丢失未知扩展表的外键。
    for name in tables:
        if name not in Base.metadata.tables and inspector.get_foreign_keys(name):
            raise RuntimeError(f"存在未纳入迁移的外键表：{name}")
    encryption = cipher()
    with engine.connect() as conn:
        credentials = (
            conn.execute(text("SELECT user_id, ciphertext FROM user_mcp_credentials"))
            .mappings()
            .all()
            if "user_mcp_credentials" in tables
            else []
        )
        for row in credentials:
            data = json.loads(encryption.decrypt(row["ciphertext"].encode()))
            if data["user_id"] != row["user_id"]:
                raise RuntimeError("MCP 密钥用户绑定不一致，停止迁移")
    out = _backup(engine)
    IdGeneratorState.__table__.create(engine, checkfirst=True)
    IdMigrationMap.__table__.create(engine, checkfirst=True)
    with engine.connect() as conn:
        mapping = {}
        for entity, old, new in conn.execute(
            text("SELECT entity, old_id, new_id FROM id_migration_map")
        ):
            mapping.setdefault(entity, {})[old] = new
        data_done = _done(conn, "m20_data")
        old_values = {}
        if not data_done:
            for table, column, entity, nullable in refs:
                if entity:
                    values = conn.execute(
                        text(
                            f"SELECT DISTINCT `{column}` FROM `{table}` WHERE `{column}` BETWEEN 1 AND :maximum"
                        ),
                        {"maximum": LEGACY_MAX},
                    ).scalars()
                    old_values.setdefault(entity, set()).update(values)
            for table in ("qa_pairs", "collect_tasks"):
                if table not in tables:
                    continue
                for raw in conn.execute(
                    text(f"SELECT doc_ids FROM `{table}` WHERE doc_ids IS NOT NULL")
                ).scalars():
                    values = json.loads(raw)
                    if not isinstance(values, list):
                        raise RuntimeError(f"{table}.doc_ids 不是数组")
                    old_values.setdefault("documents", set()).update(
                        int(v) for v in values if 0 < int(v) <= LEGACY_MAX
                    )
            if "audit_logs" in tables:
                for kind, value in conn.execute(
                    text(
                        "SELECT DISTINCT object_type, object_id FROM audit_logs WHERE object_id > 0 AND object_id <= :maximum"
                    ),
                    {"maximum": LEGACY_MAX},
                ):
                    if kind not in OBJECT_TABLES:
                        raise RuntimeError(f"未识别的审计对象类型：{kind}")
                    old_values.setdefault(OBJECT_TABLES[kind], set()).add(value)
    for entity, values in old_values.items():
        for old in sorted(values):
            if old not in mapping.setdefault(entity, {}):
                new = next_id(engine)
                with engine.begin() as conn:
                    conn.execute(
                        text(
                            "INSERT INTO id_migration_map (entity, old_id, new_id) VALUES (:e,:o,:n)"
                        ),
                        {"e": entity, "o": old, "n": new},
                    )
                mapping[entity][old] = new

    def convert(entity, value):
        return mapping.get(entity, {}).get(value, value)

    with engine.connect() as conn:
        files_done = _done(conn, "m20_files")
        docs = (
            conn.execute(text("SELECT id, tenant_id, status FROM documents")).mappings().all()
            if "documents" in tables
            else []
        )
        assets = (
            conn.execute(
                text("SELECT document_id, tenant_id, `index`, format FROM document_assets")
            )
            .mappings()
            .all()
            if "document_assets" in tables
            else []
        )
    if not files_done and not data_done:
        from docspace.storage import get_storage

        if settings.use_local_storage:
            raise RuntimeError("ID 迁移要求远端对象存储")
        storage = get_storage()
        copied = []
        for doc in docs:
            new_doc, new_tenant = (
                convert("documents", doc["id"]),
                convert("tenants", doc["tenant_id"]),
            )
            if (new_doc, new_tenant) != (doc["id"], doc["tenant_id"]):
                old_key, new_key = f"docs/{doc['id']}", f"docs/{new_doc}"
                content = storage.get(doc["tenant_id"], old_key)
                storage.put(new_tenant, new_key, content)
                if storage.get(new_tenant, new_key) != content:
                    raise RuntimeError("原文复制校验失败")
                copied.append(
                    {
                        "old_tenant": doc["tenant_id"],
                        "new_tenant": new_tenant,
                        "old_key": old_key,
                        "new_key": new_key,
                    }
                )
            old_view = Path(settings.views_dir) / f"doc-{doc['id']}.md"
            new_view = Path(settings.views_dir) / f"doc-{new_doc}.md"
            if old_view.exists() and old_view != new_view:
                shutil.copy2(old_view, new_view)
            elif doc["status"] == "ready" and not old_view.exists():
                raise RuntimeError(f"缺少文档 {doc['id']} 的可读视图，停止迁移")
        for asset in assets:
            old_doc, old_tenant = asset["document_id"], asset["tenant_id"]
            new_doc, new_tenant = convert("documents", old_doc), convert("tenants", old_tenant)
            if (old_doc, old_tenant) == (new_doc, new_tenant):
                continue
            suffix = f"{asset['index']:04d}.{asset['format']}"
            old_key, new_key = f"assets/{old_doc}/{suffix}", f"assets/{new_doc}/{suffix}"
            content = storage.get(old_tenant, old_key)
            storage.put(new_tenant, new_key, content)
            if storage.get(new_tenant, new_key) != content:
                raise RuntimeError("图片资产复制校验失败")
            copied.append(
                {
                    "old_tenant": old_tenant,
                    "new_tenant": new_tenant,
                    "old_key": old_key,
                    "new_key": new_key,
                }
            )
        (out / "object-copies.json").write_text(json.dumps(copied, indent=2))
        with engine.begin() as conn:
            _mark(conn, "m20_files")

    if not data_done:
        # 先移除外键才能统一改成 BIGINT；重跑时已移除的约束自然跳过。
        for name in tables:
            if name in Base.metadata.tables:
                for fk in inspect(engine).get_foreign_keys(name):
                    with engine.begin() as conn:
                        safe = fk["name"].replace("`", "``")
                        conn.execute(text(f"ALTER TABLE `{name}` DROP FOREIGN KEY `{safe}`"))
        for table in {r[0] for r in refs}:
            modifications = [
                f"MODIFY `{column}` BIGINT {'NULL' if nullable else 'NOT NULL'}"
                for t, column, entity, nullable in refs
                if t == table
            ]
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE `{table}` " + ", ".join(modifications)))
        with engine.begin() as conn:
            for table, column, entity, nullable in refs:
                updates = [{"o": old, "n": new} for old, new in mapping.get(entity, {}).items()]
                if updates:
                    conn.execute(
                        text(f"UPDATE `{table}` SET `{column}`=:n WHERE `{column}`=:o"), updates
                    )
            for table in ("qa_pairs", "collect_tasks"):
                if table not in tables:
                    continue
                for row_id, raw in conn.execute(
                    text(f"SELECT id, doc_ids FROM `{table}` WHERE doc_ids IS NOT NULL")
                ).all():
                    values = [convert("documents", int(v)) for v in json.loads(raw)]
                    conn.execute(
                        text(f"UPDATE `{table}` SET doc_ids=:v WHERE id=:i"),
                        {"v": json.dumps(values), "i": row_id},
                    )
            if "audit_logs" in tables:
                for kind, entity in OBJECT_TABLES.items():
                    updates = [
                        {"o": old, "n": new, "k": kind}
                        for old, new in mapping.get(entity, {}).items()
                    ]
                    if updates:
                        conn.execute(
                            text(
                                "UPDATE audit_logs SET object_id=:n WHERE object_type=:k AND object_id=:o"
                            ),
                            updates,
                        )
            for row in credentials:
                data = json.loads(encryption.decrypt(row["ciphertext"].encode()))
                data["user_id"] = convert("users", row["user_id"])
                encrypted = encryption.encrypt(json.dumps(data).encode()).decode()
                conn.execute(
                    text("UPDATE user_mcp_credentials SET ciphertext=:c WHERE user_id=:u"),
                    {"c": encrypted, "u": data["user_id"]},
                )
            _mark(conn, "m20_data")
    # 恢复所有已存在表的外键。MySQL 会检查已迁移数据，发现孤儿引用即失败。
    for table in Base.metadata.tables.values():
        if table.name not in tables:
            continue
        existing = {
            tuple(fk["constrained_columns"]) for fk in inspect(engine).get_foreign_keys(table.name)
        }
        for column in table.columns:
            if (
                column.name not in tables[table.name]
                or not column.foreign_keys
                or (column.name,) in existing
            ):
                continue
            target = next(iter(column.foreign_keys)).column
            name = f"fk_{table.name}_{column.name}"
            with engine.begin() as conn:
                conn.execute(
                    text(
                        f"ALTER TABLE `{table.name}` ADD CONSTRAINT `{name}` FOREIGN KEY (`{column.name}`) REFERENCES `{target.table.name}` (`{target.name}`)"
                    )
                )
    with engine.begin() as conn:
        _mark(conn, "m20_ids")
    print(f"ID 迁移完成，备份位于 {out}；旧对象/视图已保留。")


class IdMigrationService:
    """迁移命令协调器；运行时解析与配置写入是两个独立操作。"""

    def __init__(self, engine):
        self.engine = engine

    def migrate(self) -> None:
        migrate_ids(self.engine)

    def resolve_account_tenant(self, value: int | None) -> int | None:
        if not value or value > LEGACY_MAX:
            return value
        if "id_migration_map" not in inspect(self.engine).get_table_names():
            return value
        with self.engine.connect() as connection:
            mapped = connection.execute(
                text("SELECT new_id FROM id_migration_map WHERE entity='tenants' AND old_id=:i"),
                {"i": value},
            ).scalar()
        return mapped or value

    def update_local_configuration(self, path: Path = Path(".env")) -> None:
        """只由升级命令调用。原子替换文件，保留权限；只读配置由运行时映射兼容。"""
        import tempfile

        if not path.exists():
            return
        mode = path.stat().st_mode & 0o777
        if not mode & 0o222:
            print("配置文件只读，未改写；应用启动时将只读解析租户 ID 映射。")
            return
        lines = path.read_text().splitlines()
        changed = False
        for index, line in enumerate(lines):
            if line.startswith("DOCSPACE_ACCOUNT_TENANT_ID="):
                value = line.split("=", 1)[1].strip().strip("\"'")
                if not value.isdecimal():
                    continue
                mapped = self.resolve_account_tenant(int(value))
                if mapped != int(value):
                    lines[index] = f"DOCSPACE_ACCOUNT_TENANT_ID={mapped}"
                    changed = True
        if not changed:
            return
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                os.chmod(temporary, mode)
                stream.write("\n".join(lines) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            if temporary and temporary.exists():
                temporary.unlink()


def migrate_local_account_setting(engine):
    """兼容启动调用：仅更新进程内配置，绝不写入 .env。"""
    settings.account_tenant_id = IdMigrationService(engine).resolve_account_tenant(
        settings.account_tenant_id
    )
