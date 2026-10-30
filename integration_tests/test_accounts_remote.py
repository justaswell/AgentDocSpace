"""真实远端 MySQL/MinIO 验证；不加载 tests/conftest.py 的 SQLite fixture。"""

import json
import secrets
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import and_, or_, select
from sqlalchemy.engine import make_url

from docspace import account_service as service
from docspace.account_app import create_app
from docspace.admin import router as admin_router
from docspace.admin_auth import create_token
from docspace.auth import resolve_api_key
from docspace.config import settings
from docspace.credentials import issue_user_key, read_user_key, rotate_legacy_keys
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import (
    AccountRateLimit,
    AccountSession,
    AuditLog,
    Department,
    RegistrationRequest,
    SelfServiceAccount,
    User,
    UserDepartment,
    UserMcpCredential,
)
from docspace.registration_admin import router as review_router, reviewer, capabilities
from docspace.security import hash_api_key

PASSWORD = "Acorn!Test98730"


@pytest.fixture
def env(monkeypatch):
    desktop = Path("/Users/csz/Desktop/环境配置整理.md").read_text()
    url = make_url(settings.db_url)
    assert url.get_backend_name() == "mysql" and url.database == "docspacemac"
    matches_desktop = (
        url.host in desktop
        and bool(url.password)
        and url.password in desktop
        and settings.minio_endpoint in desktop
    )
    assert matches_desktop, "当前 .env 与桌面远端环境不一致（凭据不回显）"
    assert not settings.use_local_storage and settings.minio_bucket == "test"
    init_engine()
    monkeypatch.setattr(settings, "account_registration_enabled", True)
    prefix = "regtest_" + uuid.uuid4().hex[:12]
    with session_scope() as session:
        department = Department(tenant_id=settings.account_tenant_id, name=prefix + "_dept")
        other = Department(tenant_id=settings.account_tenant_id, name=prefix + "_other")
        session.add_all([department, other])
        session.flush()
        # 复用现有已授权管理员，测试不创建或提升任何管理账户。
        admin = session.scalar(
            select(User).where(
                User.username == settings.seed_admin_username,
                User.tenant_id == settings.account_tenant_id,
                User.role == "admin",
                User.is_deleted.is_(False),
            )
        )
        assert admin is not None and admin.status == "active"
        admin_id, dept_id, other_id = admin.id, department.id, other.id
        session.commit()
    admin_app = FastAPI()
    admin_app.include_router(review_router)
    admin_app.include_router(admin_router)
    site = TestClient(create_app(), base_url=settings.account_public_url, client=(prefix, 50000))
    site.headers["Origin"] = settings.account_public_url
    management = TestClient(admin_app)
    management.headers["Authorization"] = "Bearer " + create_token(
        admin_id, settings.account_tenant_id, "admin", settings.admin_secret
    )
    state = {
        "prefix": prefix,
        "site": site,
        "admin": management,
        "department": dept_id,
        "other": other_id,
        "actor": admin_id,
        "extra_users": [],
    }
    yield state
    site.close()
    management.close()
    with session_scope() as session:
        requests = session.scalars(
            select(RegistrationRequest).where(RegistrationRequest.email.like(prefix + "%"))
        ).all()
        ids = {r.user_id for r in requests if r.user_id} | set(state["extra_users"])
        request_ids = [r.id for r in requests]
        assert admin_id not in ids
        session.query(RegistrationRequest).filter(
            RegistrationRequest.email.like(prefix + "%")
        ).delete(synchronize_session=False)
        for model in (AccountSession, UserMcpCredential, SelfServiceAccount, UserDepartment):
            session.query(model).filter(model.user_id.in_(ids)).delete(synchronize_session=False)
        session.query(AuditLog).filter(
            or_(
                AuditLog.user_id.in_(ids),
                AuditLog.detail.contains(prefix),
                and_(
                    AuditLog.object_type == "registration_request",
                    AuditLog.object_id.in_(request_ids),
                ),
                and_(AuditLog.object_type == "user", AuditLog.object_id.in_(ids)),
            )
        ).delete(synchronize_session=False)
        session.query(User).filter(User.id.in_(ids)).delete(synchronize_session=False)
        session.query(Department).filter(Department.id.in_([dept_id, other_id])).delete(
            synchronize_session=False
        )
        # 每个测试使用独立 IP，清除该 IP 的限流记录。
        for application in requests:
            for identifier in (application.email, application.phone):
                session.query(AccountRateLimit).filter(
                    AccountRateLimit.key_hash == hash_api_key("auth:account:" + identifier)
                ).delete()
        for action in ("register", "auth"):
            session.query(AccountRateLimit).filter(
                AccountRateLimit.key_hash == hash_api_key(f"{action}:ip:{prefix}")
            ).delete()
        session.commit()


def register(env, suffix="one", **changes):
    # E.164 虚拟号码，避免与真实联系方式冲突。
    body = {
        "email": env["prefix"] + suffix + "@example.com",
        "phone": "+1999" + str(uuid.uuid4().int % 10**8).zfill(8),
        "password": PASSWORD,
        "confirm_password": PASSWORD,
        "department_id": env["department"],
    }
    body.update(changes)
    response = env["site"].post("/api/account/registrations", json=body)
    return response, body


def approved(env):
    response, body = register(env)
    assert response.status_code == 201, response.text
    result = env["admin"].post(
        f"/api/admin/registration-requests/{response.json()['id']}/approve",
        json={"department_id": env["department"]},
    )
    assert result.status_code == 200, result.text
    return result.json()["user_id"], body


def login(env, body):
    response = env["site"].post(
        "/api/account/login", json={"identifier": body["email"], "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return response


def key(env):
    response = env["site"].get("/api/account/mcp-config")
    assert response.status_code == 200, response.text
    return response.json()["mcpServers"]["docspace"]["headers"]["Authorization"][7:]


def test_pending_is_not_user_and_cannot_login(env):
    response, body = register(env)
    assert response.status_code == 201
    with session_scope() as session:
        row = session.get(RegistrationRequest, response.json()["id"])
        assert row.user_id is None and row.status == "pending"
        assert row.password_hash != PASSWORD and row.password_hash.startswith("$argon2")
    result = env["site"].post(
        "/api/account/login", json={"identifier": body["email"], "password": PASSWORD}
    )
    assert (
        result.status_code == 403 and result.json()["detail"]["application"]["status"] == "pending"
    )
    assert not env["site"].cookies
    assert env["site"].get("/api/account/mcp-config").status_code == 401


def test_approval_persists_encrypted_repeatable_config(env):
    uid, body = approved(env)
    response = login(env, body)
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/api/account" in cookie
    first = env["site"].get("/api/account/mcp-config")
    second = env["site"].get("/api/account/mcp-config")
    assert first.json() == second.json() and first.headers["cache-control"] == "no-store"
    plaintext = key(env)
    with session_scope() as session:
        user = session.get(User, uid)
        encrypted = session.get(UserMcpCredential, uid)
        assert user.role == "user" and user.api_key_hash == hash_api_key(plaintext)
        assert plaintext not in encrypted.ciphertext
        assert read_user_key(session, user) == plaintext
    context = resolve_api_key(plaintext)
    assert (
        env["department"] in context.allowed_department_ids
        and env["other"] not in context.allowed_department_ids
    )
    with session_scope() as session:
        shared = session.scalars(
            select(Department).where(
                Department.tenant_id == settings.account_tenant_id, Department.is_shared.is_(True)
            )
        ).all()
        assert all(d.id in context.allowed_department_ids for d in shared)
    # 新应用实例/新 session 仍从真实数据库读取同一密钥。
    with TestClient(create_app(), base_url=settings.account_public_url) as restarted:
        restarted.cookies.update(env["site"].cookies)
        assert restarted.get("/api/account/mcp-config").json() == first.json()


@pytest.mark.parametrize(
    "change",
    [
        {"role": "admin"},
        {"tenant_id": 999},
        {"department_id": 999999},
        {"password": "weak", "confirm_password": "weak"},
        {"confirm_password": "Mismatch9999"},
        {"email": "bad-address"},
        {"phone": "123"},
    ],
)
def test_rejects_tampered_or_invalid_registration(env, change):
    response, _ = register(env, **change)
    assert response.status_code in (400, 422)
    assert PASSWORD not in response.text


def test_shared_and_qualification_not_selectable(env):
    result = env["site"].get("/api/account/registration-context").json()
    choices = {d["id"] for d in result["departments"]}
    with session_scope() as session:
        excluded = session.scalars(
            select(Department).where(
                Department.tenant_id == settings.account_tenant_id,
                (Department.is_shared.is_(True)) | (Department.is_qualification.is_(True)),
            )
        ).all()
    for dept in excluded:
        assert dept.id not in choices
        assert register(env, str(dept.id), department_id=dept.id)[0].status_code == 400


def test_duplicates_cannot_replace_password(env):
    response, body = register(env)
    assert response.status_code == 201
    same = {
        **body,
        "email": body["email"].upper(),
        "password": "Another!Test987",
        "confirm_password": "Another!Test987",
    }
    assert env["site"].post("/api/account/registrations", json=same).status_code == 409
    same["email"] = env["prefix"] + "two@example.com"
    assert env["site"].post("/api/account/registrations", json=same).status_code == 409
    status = env["site"].post(
        "/api/account/registration-status", json={"identifier": body["email"], "password": PASSWORD}
    )
    assert status.status_code == 200
    assert (
        env["site"]
        .post(
            "/api/account/registration-status",
            json={"identifier": body["email"], "password": "Another!Test987"},
        )
        .status_code
        == 401
    )


def test_rejection_requires_reason_and_blocks_login(env):
    response, body = register(env)
    rid = response.json()["id"]
    assert (
        env["admin"]
        .post(f"/api/admin/registration-requests/{rid}/reject", json={"reason": "  "})
        .status_code
        == 400
    )
    result = env["admin"].post(
        f"/api/admin/registration-requests/{rid}/reject",
        json={"reason": "部门选择不符，请联系管理员"},
    )
    assert result.status_code == 200
    result = env["site"].post(
        "/api/account/login", json={"identifier": body["phone"], "password": PASSWORD}
    )
    assert (
        result.status_code == 403
        and result.json()["detail"]["application"]["reason"] == "部门选择不符，请联系管理员"
    )
    assert (
        env["admin"]
        .post(
            f"/api/admin/registration-requests/{rid}/approve",
            json={"department_id": env["department"]},
        )
        .status_code
        == 409
    )


def test_concurrent_approval_creates_one_account(env):
    response, _ = register(env)
    rid = response.json()["id"]

    def apply(_):
        try:
            return service.review(rid, env["actor"], True, env["department"])["user_id"]
        except service.AccountError as exc:
            return exc.status

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(apply, range(2)))
    assert results.count(409) == 1
    with session_scope() as session:
        row = session.get(RegistrationRequest, rid)
        assert row.status == "approved"
        assert (
            session.query(SelfServiceAccount).filter(SelfServiceAccount.email == row.email).count()
            == 1
        )
        assert (
            session.query(UserMcpCredential)
            .filter(UserMcpCredential.user_id == row.user_id)
            .count()
            == 1
        )


def test_non_admin_cannot_review_or_use_management(env):
    uid, body = approved(env)
    login(env, body)
    with pytest.raises(HTTPException) as error:
        reviewer({"role": "dept_admin", "tenant_id": settings.account_tenant_id})
    assert error.value.status_code == 403
    headers = {
        "Authorization": "Bearer "
        + create_token(uid, settings.account_tenant_id, "user", settings.admin_secret)
    }
    assert env["admin"].get("/api/admin/users", headers=headers).status_code == 403
    assert (
        env["admin"]
        .get("/api/admin/docs", headers={"Authorization": "Bearer " + key(env)})
        .status_code
        == 401
    )
    assert env["site"].get("/api/admin/users").status_code == 404
    assert env["site"].get("/api/admin/docs").status_code == 404
    assert env["site"].get("/mcp").status_code == 404
    assert env["site"].get("/dashboard").status_code == 404
    assert env["site"].get("/docs").status_code == 404
    assert env["site"].get("/openapi.json").status_code == 404
    assert (
        env["site"].get("/api/account/mcp-config?user_id=1").json()
        == env["site"].get("/api/account/mcp-config").json()
    )


def test_user_cookie_and_admin_token_cannot_cross_auth_boundaries(env):
    _, body = approved(env)
    login(env, body)
    token = env["admin"].headers["Authorization"]
    with TestClient(create_app(), base_url=settings.account_public_url) as empty:
        assert (
            empty.get("/api/account/mcp-config", headers={"Authorization": token}).status_code
            == 401
        )
    assert (
        env["admin"]
        .get(
            "/api/admin/users",
            headers={
                "Authorization": "Bearer " + env["site"].cookies.get("docspace_account_session")
            },
        )
        .status_code
        == 401
    )
    assert (
        env["site"]
        .post("/api/account/logout", json={}, headers={"Origin": "http://127.0.0.1:54931"})
        .status_code
        == 403
    )
    assert (
        env["site"]
        .get("/api/account/mcp-config", headers={"Origin": "https://evil.example"})
        .status_code
        == 403
    )
    assert (
        env["site"]
        .post("/api/account/logout", json={}, headers={"Sec-Fetch-Site": "cross-site"})
        .status_code
        == 403
    )


def test_regeneration_revocation_disable_and_delete(env):
    uid, body = approved(env)
    login(env, body)
    old = key(env)
    regenerated = env["admin"].post(f"/api/admin/users/{uid}/key")
    assert regenerated.status_code == 200
    new = regenerated.json()["key"]
    assert new != old and resolve_api_key(old) is None and resolve_api_key(new) is not None
    assert key(env) == new and env["admin"].get(f"/api/admin/users/{uid}/key").json()["key"] == new
    assert env["admin"].delete(f"/api/admin/users/{uid}/key").status_code == 200
    assert (
        resolve_api_key(new) is None
        and env["site"].get("/api/account/mcp-config").status_code == 403
    )
    with session_scope() as session:
        assert session.get(UserMcpCredential, uid) is None
    assert env["admin"].post(f"/api/admin/users/{uid}/key").status_code == 200
    login(env, body)
    new = key(env)
    assert (
        env["admin"].patch(f"/api/admin/users/{uid}", json={"status": "disabled"}).status_code
        == 200
    )
    assert (
        env["site"].get("/api/account/mcp-config").status_code == 401
        and resolve_api_key(new) is None
    )
    assert env["admin"].get(f"/api/admin/users/{uid}/key").status_code == 403
    assert (
        env["admin"].patch(f"/api/admin/users/{uid}", json={"status": "active"}).status_code == 200
    )
    assert env["site"].get("/api/account/mcp-config").status_code == 401  # 不复活旧会话
    login(env, body)
    assert env["admin"].delete(f"/api/admin/users/{uid}").status_code == 200
    assert (
        env["site"].get("/api/account/mcp-config").status_code == 401
        and resolve_api_key(new) is None
    )
    with session_scope() as session:
        assert session.get(UserMcpCredential, uid) is None


def test_logout_invalidates_saved_session_and_registration_switch(env, monkeypatch):
    _, body = approved(env)
    login(env, body)
    old_cookie = env["site"].cookies.get("docspace_account_session")
    monkeypatch.setattr(settings, "account_registration_enabled", False)
    assert register(env, "closed")[0].status_code == 403
    assert env["site"].get("/api/account/mcp-config").status_code == 200
    assert env["site"].post("/api/account/logout", json={}).status_code == 200
    env["site"].cookies.set("docspace_account_session", old_cookie, path="/api/account")
    assert env["site"].get("/api/account/mcp-config").status_code == 401
    login(env, body)


def test_cipher_tampering_and_wrong_master_key_fail_closed(env, monkeypatch):
    uid, body = approved(env)
    login(env, body)
    current = key(env)
    with session_scope() as session:
        user = session.get(User, uid)
        row = session.get(UserMcpCredential, uid)
        saved = row.ciphertext
        row.ciphertext = (
            Fernet(settings.credential_encryption_key.encode())
            .encrypt(json.dumps({"user_id": uid + 1, "key": current}).encode())
            .decode()
        )
        session.commit()
    assert env["site"].get("/api/account/mcp-config").status_code == 503
    with session_scope() as session:
        session.get(UserMcpCredential, uid).ciphertext = saved
        session.commit()
    monkeypatch.setattr(settings, "credential_encryption_key", Fernet.generate_key().decode())
    assert env["site"].get("/api/account/mcp-config").status_code == 503
    with pytest.raises(RuntimeError):
        service.validate_configuration()


def test_login_status_rate_limit_is_shared_and_no_secret_echo(env):
    _, body = register(env)
    for _ in range(10):
        result = env["site"].post(
            "/api/account/login", json={"identifier": body["email"], "password": "Wrong!99933"}
        )
        assert result.status_code == 401
    result = env["site"].post(
        "/api/account/registration-status", json={"identifier": body["email"], "password": PASSWORD}
    )
    assert result.status_code == 429 and PASSWORD not in result.text
    response = env["site"].post(
        "/api/account/login",
        json={"identifier": body["email"], "password": PASSWORD, "extra": PASSWORD},
    )
    assert response.status_code == 422 and PASSWORD not in response.text


def test_manual_creation_encrypted_key_and_remote_upload_download(env):
    response = env["admin"].post(
        "/api/admin/users",
        json={
            "username": env["prefix"] + "_manual",
            "role": "user",
            "department_ids": [env["department"]],
            "generate_key": True,
        },
    )
    assert response.status_code == 200, response.text
    uid = response.json()["user"]["id"]
    env["extra_users"].append(uid)
    current = response.json()["key"]
    assert env["admin"].get(f"/api/admin/users/{uid}/key").json()["key"] == current
    with session_scope() as session:
        assert session.get(SelfServiceAccount, uid) is None
        assert read_user_key(session, session.get(User, uid)) == current
        department = session.get(Department, env["department"]).name
    content = "真实远端 MinIO 上传下载回归验证。".encode()
    result = env["admin"].post(
        "/api/admin/upload",
        data={"dept": department},
        files={"file": (env["prefix"] + "_regression.txt", content, "text/plain")},
    )
    assert result.status_code == 200 and "error" not in result.json()[0], result.text
    document_id = result.json()[0]["id"]
    try:
        downloaded = env["admin"].get(f"/api/admin/docs/{document_id}/download")
        assert downloaded.status_code == 200 and downloaded.content == content
    finally:
        assert env["admin"].delete(f"/api/admin/docs/{document_id}").status_code == 200


def test_migration_is_idempotent(env):
    uid, _ = approved(env)
    with session_scope() as session:
        before = session.get(User, uid).api_key_hash
        encrypted = session.get(UserMcpCredential, uid).ciphertext
    assert rotate_legacy_keys(get_engine()) == 0
    with session_scope() as session:
        assert session.get(User, uid).api_key_hash == before
        assert session.get(UserMcpCredential, uid).ciphertext == encrypted


def test_oversized_and_cross_origin_registration_are_blocked(env):
    response = env["site"].post(
        "/api/account/registrations",
        content="x" * 17000,
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    response = env["site"].post(
        "/api/account/registrations",
        content=iter([b"x" * 10000, b"y" * 10000]),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413
    response = env["site"].post(
        "/api/account/registrations", json={}, headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 403


def test_approval_can_change_department_and_failed_approval_is_atomic(env):
    response, body = register(env)
    rid = response.json()["id"]
    response = env["admin"].post(
        f"/api/admin/registration-requests/{rid}/approve", json={"department_id": 999999}
    )
    assert response.status_code == 400
    with session_scope() as session:
        row = session.get(RegistrationRequest, rid)
        assert row.status == "pending" and row.user_id is None
        assert (
            session.query(SelfServiceAccount)
            .filter(SelfServiceAccount.email == body["email"])
            .count()
            == 0
        )
    response = env["admin"].post(
        f"/api/admin/registration-requests/{rid}/approve", json={"department_id": env["other"]}
    )
    assert response.status_code == 200
    login(env, body)
    context = resolve_api_key(key(env))
    assert (
        env["other"] in context.allowed_department_ids
        and env["department"] not in context.allowed_department_ids
    )


def test_review_capability_does_not_disrupt_other_management_roles(env, monkeypatch):
    assert env["admin"].get("/api/admin/registration-requests/capabilities").json() == {
        "can_review": True
    }
    assert capabilities({"role": "dept_admin", "tenant_id": settings.account_tenant_id}) == {
        "can_review": False
    }
    monkeypatch.setattr(settings, "account_tenant_id", None)
    assert env["admin"].get("/api/admin/registration-requests/capabilities").json() == {
        "can_review": False
    }
    assert env["admin"].get("/api/admin/registration-requests").status_code == 403
