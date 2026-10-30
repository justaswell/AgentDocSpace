"""真实 MySQL/MinIO 回归，复用现有超管，不创建或提升管理账户。"""

import json
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import BigInteger, inspect, select
from sqlalchemy.orm import Session
from test_knowledge_base_sync_remote import env as env
from test_knowledge_base_sync_remote import item, seed

from docspace import knowledge_base_sync as sync
from docspace.admin_auth import create_token, hash_password
from docspace.config import settings
from docspace.db import get_engine, session_scope
from docspace.department_permissions import visible_department_ids
from docspace.ids import MAX_SAFE_ID, next_id
from docspace.models import AdminSyncCredential, Base, User, UserDepartment
from docspace.sync_credentials import digest, ensure_sync_key, read_sync_key, resolve_sync_key


def _fork_ids(pipe):
    pipe.send([next_id() for _ in range(40)])
    pipe.close()


def test_list_contains_empty_libraries_and_original_directory_structure(env):
    document = seed(env, path="第一层/第二层/原文.md")
    top = seed(env, path="根目录.txt")
    response = env["client"].get("/api/sync/knowledge-bases")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    items = {row["id"]: row for row in response.json()["items"]}
    assert env["target"] in items and env["other"] in items and env["foreign"] not in items
    assert items[env["other"]]["document_count"] == 0 and items[env["other"]]["children"] == []
    target = items[env["target"]]
    assert target["document_count"] == 2 and target["name"].endswith("_target")
    directory = next(n for n in target["children"] if n["type"] == "directory")
    nested = directory["children"][0]["children"][0]
    assert nested["id"] == document and nested["path"] == "第一层/第二层/原文.md"
    assert any(n.get("id") == top for n in target["children"])
    assert all(isinstance(row["id"], int) and row["id"] <= MAX_SAFE_ID for row in items.values())


def test_department_scope_filters_list_clear_and_upload(env, monkeypatch):
    from docspace import knowledge_base_sync_api as api
    from docspace.models import Department

    # 用普通测试账号计算部门管理员策略，不在数据库中提升账号角色。
    with session_scope() as session:
        user = User(tenant_id=env["tenant"], username=env["prefix"], role="user")
        session.add(user)
        session.flush()
        uid = user.id
        session.add(UserDepartment(user_id=uid, department_id=env["target"]))
        session.commit()
    try:
        with session_scope() as session:
            allowed = visible_department_ids(session, env["tenant"], uid, "dept_admin")
            assert (
                env["target"] in allowed
                and env["other"] not in allowed
                and env["foreign"] not in allowed
            )
            shared = set(
                session.scalars(
                    select(Department.id).where(
                        Department.tenant_id == env["tenant"], Department.is_shared.is_(True)
                    )
                )
            )
            assert shared <= allowed
            qa = session.scalar(
                select(Department.id)
                .where(Department.tenant_id == env["tenant"], Department.is_qualification.is_(True))
                .limit(1)
            )
            assert qa in allowed
        scope = sync.SyncScope(env["tenant"], uid, frozenset(allowed))
        scoped_key = "a" * 64
        original = api.resolve_sync_key
        monkeypatch.setattr(
            api, "resolve_sync_key", lambda value: scope if value == scoped_key else original(value)
        )
        headers = {"Authorization": "Bearer " + scoped_key}
        response = env["client"].get("/api/sync/knowledge-bases", headers=headers)
        visible = {r["id"] for r in response.json()["items"]}
        assert (
            env["target"] in visible
            and env["other"] not in visible
            and env["foreign"] not in visible
        )
        for hidden in (env["other"], env["foreign"]):
            base = f"/api/sync/knowledge-bases/{hidden}"
            assert env["client"].post(base + "/clear", headers=headers).status_code == 404
            assert (
                env["client"]
                .post(
                    base + "/documents", headers=headers, json={"documents": [item().model_dump()]}
                )
                .status_code
                == 404
            )
        response = env["client"].post(
            f"/api/sync/knowledge-bases/{env['target']}/documents",
            headers=headers,
            json={"documents": [item().model_dump()]},
        )
        assert response.status_code == 200 and response.json()["uploaded"] == 1
        assert (
            env["client"]
            .post(f"/api/sync/knowledge-bases/{env['target']}/clear", headers=headers)
            .status_code
            == 200
        )
    finally:
        with session_scope() as session:
            from docspace.models import AuditLog

            session.query(AuditLog).filter(AuditLog.user_id == uid).delete()
            session.query(UserDepartment).filter(UserDepartment.user_id == uid).delete()
            session.query(User).filter(User.id == uid).delete()
            session.commit()


def test_derived_key_encrypted_and_ordinary_account_still_rejected(env):
    from remote_support import create_manager

    manager = create_manager(env)
    with session_scope() as session:
        user = session.get(User, manager["id"])
        row = session.scalar(
            select(AdminSyncCredential).where(AdminSyncCredential.user_id == user.id)
        )
        expected = digest(f"{user.id}:{user.password_hash}")
        assert row.key_hash == digest(expected) and expected not in row.ciphertext
        assert read_sync_key(session, user) == expected
        assert resolve_sync_key(expected).user_id == user.id
        ordinary = User(tenant_id=env["tenant"], username=env["prefix"] + "_ordinary", role="user")
        session.add(ordinary)
        session.flush()
        assert ensure_sync_key(session, ordinary) is None
        session.commit()


def test_existing_admin_key_formula_and_password_change_keeps_key(env):
    # 修改仅存在于回滚事务内，实际管理员的密码和密钥均保持原值。
    with Session(get_engine()) as session:
        user = session.get(User, env["admin_id"])
        before = read_sync_key(session, user)
        user.password_hash = hash_password("Changed!986734Other")
        session.flush()
        assert read_sync_key(session, user) == before
        session.rollback()
    assert resolve_sync_key(before).user_id == env["admin_id"]


def test_passwordless_admin_create_and_promotion_rejected_without_changes(env):
    headers = {
        "Authorization": "Bearer "
        + create_token(
            env["admin_id"], env["tenant"], "admin", settings.admin_secret, env["admin_version"]
        )
    }
    response = env["client"].post(
        "/api/admin/users", headers=headers, json={"username": env["prefix"], "role": "admin"}
    )
    assert response.status_code == 422
    with session_scope() as session:
        assert session.scalar(select(User).where(User.username == env["prefix"])) is None


def test_unified_ids_concurrent_processes_and_javascript_precision(env):
    engine = get_engine()
    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(lambda _: next_id(engine), range(500)))
    import subprocess
    import sys

    source = "from docspace.ids import next_id; import json; print(json.dumps([next_id() for _ in range(80)]))"
    processes = [
        subprocess.Popen([sys.executable, "-c", source], stdout=subprocess.PIPE, text=True)
        for _ in range(3)
    ]
    for process in processes:
        out, _ = process.communicate(timeout=30)
        assert process.returncode == 0
        ids += json.loads(out)
    import multiprocessing

    context = multiprocessing.get_context("fork")
    children = []
    for _ in range(2):
        parent, child = context.Pipe()
        process = context.Process(target=_fork_ids, args=(child,))
        process.start()
        child.close()
        children.append((process, parent))
    for process, pipe in children:
        assert pipe.poll(30)
        ids += pipe.recv()
        pipe.close()
        process.join(timeout=30)
        assert process.exitcode == 0
    assert len(set(ids)) == len(ids) and all(
        (1 << 32) < v <= MAX_SAFE_ID and int(float(v)) == v for v in ids
    )
    inspector = inspect(engine)
    for table in Base.metadata.tables.values():
        if table.name in ("id_generator_state", "id_migration_map"):
            continue
        columns = {c["name"]: c for c in inspector.get_columns(table.name)}
        for column in table.columns:
            if (
                column.name == "id"
                or column.foreign_keys
                or (table.name, column.name)
                in [("registration_requests", "department_id"), ("audit_logs", "object_id")]
            ):
                assert isinstance(columns[column.name]["type"], BigInteger)
                if column.name == "id":
                    assert not columns[column.name].get("autoincrement")


def test_snowflake_clock_rollback_keeps_allocations_unique(env, monkeypatch):
    from docspace import ids as algorithm

    monkeypatch.setattr(settings, "id_node_id", 63)
    engine = get_engine()
    before = [next_id(engine) for _ in range(64)]
    actual_time = algorithm.time.time()
    monkeypatch.setattr(algorithm.time, "time", lambda: actual_time - 3600)
    after = [next_id(engine) for _ in range(128)]
    assert min(after) > max(before) and len(set(before + after)) == 192


def test_restart_migration_is_idempotent_and_keys_unchanged(env):
    from scripts.upgrade import upgrade_engine

    with session_scope() as session:
        before = read_sync_key(session, session.get(User, env["admin_id"]))
    assert upgrade_engine(get_engine()) == "m21"
    with session_scope() as session:
        assert read_sync_key(session, session.get(User, env["admin_id"])) == before
    assert resolve_sync_key(before).tenant_id == env["tenant"]
