"""开户、审核及管理员凭据生命周期：真实服务、隔离部门、精确清理。"""

import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from remote_support import MANAGER_PASSWORD, administrator_headers, create_manager
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from test_knowledge_base_sync_remote import env as env

from docspace import account_service as accounts
from docspace.admin_auth import hash_password
from docspace.config import settings
from docspace.credentials import cipher
from docspace.db import get_engine, session_scope
from docspace.id_migration import IdMigrationService, migrate_local_account_setting
from docspace.models import (
    AdminSyncCredential,
    RegistrationRequest,
    SelfServiceAccount,
    User,
    UserDepartment,
)
from docspace.sync_credentials import SyncCredentialService, digest, read_sync_key, resolve_sync_key


@pytest.fixture(autouse=True)
def enable_registration(monkeypatch):
    monkeypatch.setattr(settings, "account_registration_enabled", True)


def application(env, suffix="one", department=None):
    email = env["prefix"] + "_" + suffix + "@example.com"
    phone = "+1999" + str(uuid.uuid4().int % 10**8).zfill(8)
    return accounts.register(email, phone, "Acorn!Request98730", department or env["target"])


def review_url(request):
    return "/api/admin/registration-requests/" + str(request["id"])


def test_account_creation_has_two_exclusive_paths(env):
    manager = create_manager(env)
    body = {
        "username": env["prefix"] + "_new",
        "password": MANAGER_PASSWORD,
        "department_ids": [env["target"]],
    }
    for role in ("user", "admin"):
        assert (
            env["client"]
            .post(
                "/api/admin/users", headers=administrator_headers(env), json={**body, "role": role}
            )
            .status_code
            == 422
        )
    assert (
        env["client"]
        .post("/api/admin/users", headers=manager["headers"], json={**body, "role": "dept_admin"})
        .status_code
        == 403
    )
    request = application(env)
    approved = env["client"].post(
        review_url(request) + "/approve",
        headers=manager["headers"],
        json={"department_id": env["target"]},
    )
    assert approved.status_code == 200
    uid = approved.json()["user_id"]
    with session_scope() as session:
        assert session.get(User, uid).role == "user"
        assert session.get(SelfServiceAccount, uid) is not None
        assert (
            session.scalar(select(AdminSyncCredential).where(AdminSyncCredential.user_id == uid))
            is None
        )
    for uid, role in ((uid, "dept_admin"), (manager["id"], "user"), (manager["id"], "admin")):
        assert (
            env["client"]
            .patch(
                f"/api/admin/users/{uid}", headers=administrator_headers(env), json={"role": role}
            )
            .status_code
            == 403
        )


def test_department_review_filters_counts_details_and_target_changes(env):
    manager = create_manager(env)
    own = application(env, "own")
    other = application(env, "other", env["other"])
    client, headers = env["client"], manager["headers"]
    assert client.get("/api/admin/registration-requests/capabilities", headers=headers).json()[
        "can_review"
    ]
    listed = client.get("/api/admin/registration-requests", headers=headers).json()
    assert listed["pending"] == listed["total"] == 1
    assert [r["id"] for r in listed["items"]] == [own["id"]]
    assert client.get(review_url(own), headers=headers).status_code == 200
    assert client.get(review_url(other), headers=headers).status_code == 404
    assert client.get("/api/admin/registration-requests/departments", headers=headers).json() == [
        {"id": env["target"], "name": env["prefix"] + "_target"}
    ]
    assert (
        client.post(
            review_url(own) + "/approve", headers=headers, json={"department_id": env["other"]}
        ).status_code
        == 403
    )
    assert (
        client.post(
            review_url(other) + "/approve", headers=headers, json={"department_id": env["target"]}
        ).status_code
        == 404
    )
    assert (
        client.post(
            review_url(other) + "/reject", headers=headers, json={"reason": "不应有权拒绝"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            review_url(own) + "/reject", headers=headers, json={"reason": "请核实部门"}
        ).status_code
        == 200
    )
    with session_scope() as session:
        assert session.get(RegistrationRequest, other["id"]).status == "pending"
        assert session.get(RegistrationRequest, own["id"]).reviewed_by == manager["id"]
    assert (
        client.post(
            review_url(other) + "/approve",
            headers=administrator_headers(env),
            json={"department_id": env["other"]},
        ).status_code
        == 200
    )


def test_department_grant_revocation_applies_to_review_and_script_key(env):
    manager = create_manager(env)
    request = application(env)
    with session_scope() as session:
        key = read_sync_key(session, session.get(User, manager["id"]))
    assert env["target"] in resolve_sync_key(key).allowed_department_ids
    response = env["client"].patch(
        f"/api/admin/users/{manager['id']}",
        headers=administrator_headers(env),
        json={"department_ids": [env["other"]]},
    )
    assert response.status_code == 200
    assert env["client"].get(review_url(request), headers=manager["headers"]).status_code == 404
    response = env["client"].post(
        review_url(request) + "/approve",
        headers=manager["headers"],
        json={"department_id": env["other"]},
    )
    assert response.status_code == 404
    scope = resolve_sync_key(key)
    assert (
        env["other"] in scope.allowed_department_ids
        and env["target"] not in scope.allowed_department_ids
    )
    assert (
        env["client"]
        .post(
            f"/api/sync/knowledge-bases/{env['target']}/clear",
            headers={"Authorization": "Bearer " + key},
        )
        .status_code
        == 404
    )


def test_competing_superadmin_and_department_approval_create_one_account(env):
    manager = create_manager(env)
    request = application(env)

    def approve(headers):
        return (
            env["client"]
            .post(
                review_url(request) + "/approve",
                headers=headers,
                json={"department_id": env["target"]},
            )
            .status_code
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(approve, [manager["headers"], administrator_headers(env)]))
    assert sorted(statuses) == [200, 409]
    with session_scope() as session:
        assert (
            session.query(SelfServiceAccount)
            .filter(SelfServiceAccount.email == request["email"])
            .count()
            == 1
        )


def test_manager_password_change_revokes_jwt_but_keeps_recoverable_script_key(env):
    manager = create_manager(env)
    with session_scope() as session:
        user = session.get(User, manager["id"])
        original = read_sync_key(session, user)
        assert original == digest(f"{user.id}:{user.password_hash}")
    new_password = "New!Acorn73926"
    changed = env["client"].post(
        "/api/admin/password",
        headers=manager["headers"],
        json={"old_password": MANAGER_PASSWORD, "new_password": new_password},
    )
    assert changed.status_code == 200
    assert env["client"].get("/api/admin/me", headers=manager["headers"]).status_code == 401
    assert (
        env["client"]
        .post(
            "/api/admin/login", json={"username": manager["username"], "password": MANAGER_PASSWORD}
        )
        .status_code
        == 401
    )
    login = env["client"].post(
        "/api/admin/login", json={"username": manager["username"], "password": new_password}
    )
    assert login.status_code == 200
    headers = {"Authorization": "Bearer " + login.json()["token"]}
    assert env["client"].get("/api/admin/sync-key", headers=headers).json()["key"] == original
    service = SyncCredentialService(session_scope, cipher)
    with session_scope() as session:
        assert service.read(session, session.get(User, manager["id"])) == original
    assert service.resolve(original).user_id == manager["id"]
    assert (
        env["client"]
        .get("/api/sync/knowledge-bases", headers={"Authorization": "Bearer " + original})
        .status_code
        == 200
    )
    with pytest.raises(accounts.AccountError):
        accounts.login(manager["username"], new_password)


def test_superadmin_resets_manager_password_and_cannot_reset_ordinary_password(env):
    manager = create_manager(env)
    with session_scope() as session:
        key = read_sync_key(session, session.get(User, manager["id"]))
    response = env["client"].patch(
        f"/api/admin/users/{manager['id']}",
        headers=administrator_headers(env),
        json={"password": "Reset!Acorn46920"},
    )
    assert response.status_code == 200
    assert env["client"].get("/api/admin/me", headers=manager["headers"]).status_code == 401
    assert resolve_sync_key(key).user_id == manager["id"]
    request = application(env)
    result = env["client"].post(
        review_url(request) + "/approve",
        headers=administrator_headers(env),
        json={"department_id": env["target"]},
    )
    uid = result.json()["user_id"]
    cookie = accounts.login(request["email"], "Acorn!Request98730")
    response = env["client"].patch(
        f"/api/admin/users/{uid}",
        headers=administrator_headers(env),
        json={"password": "Reset!Acorn46920"},
    )
    assert response.status_code == 403
    assert (
        accounts.authenticate_application(request["email"], "Acorn!Request98730")["user_id"] == uid
    )
    with session_scope() as session:
        assert accounts.session_user(session, cookie).id == uid
    assert (
        env["client"]
        .post(
            "/api/admin/login",
            json={"username": "member_unknown", "password": "Acorn!Request98730"},
        )
        .status_code
        == 401
    )


def test_disable_reenable_does_not_resurrect_old_jwt_or_rotate_script_key(env):
    manager = create_manager(env)
    with session_scope() as session:
        key = read_sync_key(session, session.get(User, manager["id"]))
    path = f"/api/admin/users/{manager['id']}"
    assert (
        env["client"]
        .patch(path, headers=administrator_headers(env), json={"status": "disabled"})
        .status_code
        == 200
    )
    assert resolve_sync_key(key) is None
    assert env["client"].get("/api/admin/me", headers=manager["headers"]).status_code == 401
    assert (
        env["client"]
        .patch(path, headers=administrator_headers(env), json={"status": "active"})
        .status_code
        == 200
    )
    assert resolve_sync_key(key).user_id == manager["id"]
    assert env["client"].get("/api/admin/me", headers=manager["headers"]).status_code == 401


def test_concurrent_legacy_credential_initialization_is_idempotent(env):
    # 模拟存量未初始化的部门管理员，只授予本次隔离部门，不签发 MCP 密钥。
    with session_scope() as session:
        user = User(
            tenant_id=env["tenant"],
            username=env["prefix"] + "_legacy_manager",
            role="dept_admin",
            password_hash=hash_password(MANAGER_PASSWORD),
        )
        session.add(user)
        session.flush()
        uid = user.id
        session.add(UserDepartment(user_id=uid, department_id=env["target"]))
        session.commit()

    def initialize(_):
        with Session(get_engine()) as session:
            user = session.get(User, uid)
            service = SyncCredentialService(session_scope, cipher)
            row = service.ensure(session, user)
            session.commit()
            return row.id, service.read(session, user)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(initialize, range(8)))
    assert len(set(results)) == 1
    with session_scope() as session:
        assert (
            session.query(AdminSyncCredential).filter(AdminSyncCredential.user_id == uid).count()
            == 1
        )
    assert resolve_sync_key(results[0][1]).user_id == uid


def test_startup_resolves_old_tenant_without_writing_readonly_configuration(
    env, tmp_path, monkeypatch
):
    with get_engine().connect() as connection:
        old = connection.execute(
            text("SELECT old_id FROM id_migration_map WHERE entity='tenants' AND new_id=:i"),
            {"i": env["tenant"]},
        ).scalar_one()
    config = tmp_path / ".env"
    content = f"DOCSPACE_ACCOUNT_TENANT_ID={old}\n"
    config.write_text(content)
    config.chmod(0o400)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings, "account_tenant_id", old)
    try:
        migrate_local_account_setting(get_engine())
        assert settings.account_tenant_id == env["tenant"] and config.read_text() == content
        IdMigrationService(get_engine()).update_local_configuration(config)
        assert config.read_text() == content
        config.chmod(0o600)
        IdMigrationService(get_engine()).update_local_configuration(config)
        assert config.read_text() == f"DOCSPACE_ACCOUNT_TENANT_ID={env['tenant']}\n"
        assert config.stat().st_mode & 0o777 == 0o600
    finally:
        config.chmod(0o600)
