"""只使用已授权 docspacemac / MinIO test；仅清理唯一前缀的隔离测试知识库。"""

import base64
import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import and_, or_, select

from docspace import knowledge_base_sync as sync
from docspace import search_cache
from docspace.admin_auth import create_token
from docspace.config import settings
from docspace.credentials import read_user_key
from docspace.db import init_engine, session_scope
from docspace.document_lifecycle import delete_document
from docspace.models import (
    AccountSession,
    AdminSyncCredential,
    AuditLog,
    CollectTask,
    Department,
    Document,
    DocumentAsset,
    QaPair,
    Qualification,
    ReadableView,
    RegistrationRequest,
    SelfServiceAccount,
    Tenant,
    User,
    UserDepartment,
    UserMcpCredential,
    VisionCache,
)
from docspace.services import _view_path, ingest_document
from docspace.storage import get_storage
from docspace.sync_credentials import read_sync_key, resolve_sync_key


@pytest.fixture
def env(monkeypatch):
    from remote_support import validate_remote_environment

    validate_remote_environment()
    init_engine()
    prefix = "sync_test_" + uuid.uuid4().hex[:12]
    with session_scope() as session:
        admin = session.scalar(
            select(User).where(
                User.username == settings.seed_admin_username,
                User.role == "admin",
                User.status == "active",
                User.is_deleted.is_(False),
            )
        )
        assert admin is not None
        admin_key = read_user_key(session, admin)
        key = read_sync_key(session, admin)
        admin_id = admin.id
        admin_version = admin.auth_version
        assert key
        tenant_id = admin.tenant_id
        # 创建空的隔离租户用于跨租户拒绝验证，不创建任何管理账户。
        foreign = Tenant(name=prefix + "_foreign")
        session.add(foreign)
        session.flush()
        departments = [
            Department(tenant_id=tenant_id, name=prefix + "_target"),
            Department(tenant_id=tenant_id, name=prefix + "_other"),
            Department(tenant_id=foreign.id, name=prefix + "_foreign"),
        ]
        session.add_all(departments)
        session.flush()
        target, other, foreign_department = (d.id for d in departments)
        foreign_id = foreign.id
        session.commit()
    from docspace.main import create_app

    client = TestClient(create_app())  # 不启动 MCP/归集等 lifespan 后台任务
    client.headers["Authorization"] = "Bearer " + key
    data = {
        "prefix": prefix,
        "tenant": tenant_id,
        "target": target,
        "other": other,
        "foreign": foreign_department,
        "scope": resolve_sync_key(key),
        "admin_id": admin_id,
        "admin_version": admin_version,
        "key": key,
        "admin_key": admin_key,
        "client": client,
    }
    yield data
    client.close()
    with session_scope() as session:
        applications = session.scalars(
            select(RegistrationRequest).where(RegistrationRequest.email.startswith(prefix))
        ).all()
        request_ids = [r.id for r in applications]
        user_ids = set(session.scalars(select(User.id).where(User.username.startswith(prefix))))
        user_ids.update(r.user_id for r in applications if r.user_id is not None)
        assert admin_id not in user_ids
        session.query(RegistrationRequest).filter(RegistrationRequest.id.in_(request_ids)).delete(
            synchronize_session=False
        )
        session.query(AuditLog).filter(
            or_(
                AuditLog.user_id.in_(user_ids),
                and_(AuditLog.object_type == "user", AuditLog.object_id.in_(user_ids)),
                and_(
                    AuditLog.object_type == "registration_request",
                    AuditLog.object_id.in_(request_ids),
                ),
            )
        ).delete(synchronize_session=False)
        for model in (
            AdminSyncCredential,
            AccountSession,
            SelfServiceAccount,
            UserDepartment,
            UserMcpCredential,
        ):
            session.query(model).filter(model.user_id.in_(user_ids)).delete(
                synchronize_session=False
            )
        session.flush()
        session.query(User).filter(User.id.in_(user_ids)).delete(synchronize_session=False)
        documents = session.scalars(
            select(Document).where(Document.department_id.in_([target, other, foreign_department]))
        ).all()
        for doc in documents:
            delete_document(session, doc, strict_storage=True)
        session.query(QaPair).filter(QaPair.question.startswith(prefix)).delete(
            synchronize_session=False
        )
        session.query(CollectTask).filter(CollectTask.current.startswith(prefix)).delete(
            synchronize_session=False
        )
        session.query(AuditLog).filter(
            AuditLog.object_type == "knowledge_base",
            AuditLog.object_id.in_([target, other, foreign_department]),
        ).delete(synchronize_session=False)
        session.flush()
        session.query(Department).filter(
            Department.id.in_([target, other, foreign_department])
        ).delete(synchronize_session=False)
        # 升级幂等测试会给隔离空租户补建资质库，也属于本夹具的清理范围。
        session.query(Department).filter(Department.tenant_id == foreign_id).delete(
            synchronize_session=False
        )
        session.query(Tenant).filter(Tenant.id == foreign_id).delete(synchronize_session=False)
        session.commit()
    search_cache.invalidate_tenant(tenant_id)


def item(path="新目录/原文.md", data=b"Updated original document"):
    return sync.SyncDocument(path=path, content_base64=base64.b64encode(data).decode())


def upload(env, documents=None, **kwargs):
    return sync.upload_knowledge_base_documents(
        env["scope"], env["target"], documents or [item()], **kwargs
    )


def seed(env, department=None, path="旧原文.md"):
    with session_scope() as session:
        return ingest_document(
            session, env["tenant"], department or env["target"], path, path, b"OLD_ORIGINAL_MARKER"
        ).id


def test_full_replace_cleans_assets_views_qa_and_preserves_other_knowledge_base(env):
    old = seed(env)
    other = seed(env, env["other"])
    wiki = seed(env, path="_wiki/说明.md")
    storage = get_storage()
    storage.put(env["tenant"], f"assets/{old}/0001.png", b"PNG_TEST_ASSET")
    with session_scope() as session:
        session.add(
            DocumentAsset(
                tenant_id=env["tenant"],
                document_id=old,
                page=1,
                index=1,
                format="png",
                size_bytes=14,
                mime="image/png",
            )
        )
        session.add(
            VisionCache(
                tenant_id=env["tenant"],
                document_id=old,
                page=1,
                prompt_hash="test",
                answer="OLD_VISION",
            )
        )
        session.add(
            Qualification(
                tenant_id=env["tenant"],
                department_id=env["target"],
                document_id=old,
                name="测试资质",
                category="其他",
            )
        )
        session.add(
            CollectTask(
                tenant_id=env["tenant"],
                document_id=old,
                task_type="auto",
                status="done",
                current=env["prefix"],
            )
        )
        session.add_all(
            [
                QaPair(
                    tenant_id=env["tenant"],
                    question=env["prefix"] + "_old",
                    doc_ids=json.dumps([old]),
                    answer_summary="OLD_QA",
                ),
                QaPair(
                    tenant_id=env["tenant"],
                    question=env["prefix"] + "_other",
                    doc_ids=json.dumps([other]),
                    answer_summary="UNTOUCHED",
                ),
            ]
        )
        session.commit()
    search_cache.put(env["tenant"], "old", False, [], {"stale": True})
    result = sync.clear_knowledge_base(env["scope"], env["target"])
    assert (
        result["ok"]
        and result["deleted"] == 2
        and result["remaining"] == 0
        and result["invalidated_qa"] == 1
    )
    assert not _view_path(old).exists() and not _view_path(wiki).exists()
    with pytest.raises(Exception):
        storage.get(env["tenant"], f"docs/{old}")
    with pytest.raises(Exception):
        storage.get(env["tenant"], f"assets/{old}/0001.png")
    with session_scope() as session:
        assert (
            session.get(Department, env["target"]) is not None
            and session.get(Document, other) is not None
        )
        for model in (ReadableView, DocumentAsset, VisionCache, Qualification, CollectTask):
            assert session.query(model).filter(model.document_id == old).count() == 0
        assert (
            session.query(QaPair).filter(QaPair.question == env["prefix"] + "_other").count() == 1
        )
    assert search_cache.get(env["tenant"], "old", False, []) is None
    result = upload(
        env, [item("目录/新原文.md", b"NEW_ORIGINAL_MARKER"), item("新文件.txt", b"SECOND_FILE")]
    )
    assert result["ok"] and result["uploaded"] == 2
    for value in result["results"]:
        assert value["status"] == "ready"
        assert get_storage().get(env["tenant"], f"docs/{value['document_id']}") in (
            b"NEW_ORIGINAL_MARKER",
            b"SECOND_FILE",
        )
    assert sync.clear_knowledge_base(env["scope"], env["target"])["deleted"] == 2
    assert sync.clear_knowledge_base(env["scope"], env["target"])["deleted"] == 0


@pytest.mark.parametrize("authorization", [None, "Bearer wrong-key", "Basic abc"])
def test_missing_or_wrong_sync_key_denied(env, authorization):
    old = seed(env)
    # 使用原客户端时显式空值覆盖默认有效密钥。
    headers = {"Authorization": authorization or ""}
    for path in ("clear", "documents"):
        response = env["client"].post(
            f"/api/sync/knowledge-bases/{env['target']}/{path}", headers=headers, json={}
        )
        assert response.status_code == 401
    with session_scope() as session:
        assert session.get(Document, old) is not None


def test_login_jwt_and_mcp_key_are_not_sync_keys(env):
    jwt = create_token(
        env["admin_id"], env["tenant"], "admin", settings.admin_secret, env["admin_version"]
    )
    for credential in (jwt, env["admin_key"]):
        response = env["client"].post(
            f"/api/sync/knowledge-bases/{env['target']}/clear",
            headers={"Authorization": "Bearer " + credential},
        )
        assert response.status_code == 401


def test_foreign_knowledge_base_denied(env):
    with pytest.raises(PermissionError):
        sync.clear_knowledge_base(env["scope"], env["foreign"])
    with pytest.raises(PermissionError):
        sync.upload_knowledge_base_documents(env["scope"], env["foreign"], [item()])
    assert (
        env["client"].post(f"/api/sync/knowledge-bases/{env['foreign']}/clear").status_code == 404
    )


@pytest.mark.parametrize(
    "path",
    [
        "../secret.txt",
        "/etc/secrets.txt",
        "dir/../secret.txt",
        "C:/secret.txt",
        "dir\\file.txt",
        "a//b.txt",
        "a/./b.txt",
        "bad\n.txt",
        "unsupported.zip",
    ],
)
def test_invalid_paths_or_formats_reject_whole_batch(env, path):
    with pytest.raises(ValueError):
        upload(env, [item("valid.txt"), item(path)])
    with session_scope() as session:
        assert session.query(Document).filter(Document.department_id == env["target"]).count() == 0


def test_duplicate_invalid_base64_and_batch_limits(env, monkeypatch):
    with pytest.raises(ValueError):
        upload(env, [item("same.txt"), item("SAME.txt")])
    with pytest.raises(ValueError):
        upload(env, [item(), sync.SyncDocument(path="bad.txt", content_base64="%%NOT_BASE64%%")])
    monkeypatch.setattr(settings, "knowledge_base_sync_max_files", 1)
    with pytest.raises(ValueError):
        upload(env, [item("one.txt"), item("two.txt")])
    monkeypatch.setattr(settings, "knowledge_base_sync_max_batch_mb", 1)
    with pytest.raises(ValueError):
        upload(env, [item("large.txt", b"x" * (1024 * 1024 + 1))])
    with session_scope() as session:
        assert session.query(Document).filter(Document.department_id == env["target"]).count() == 0


def test_preflight_and_identical_retry_does_not_overwrite_conflicts(env):
    assert upload(env, validate_only=True)["validated"] == 1
    with session_scope() as session:
        assert session.query(Document).filter(Document.department_id == env["target"]).count() == 0
    first = upload(env)
    again = upload(env)
    assert first["uploaded"] == 1 and again["skipped"] == 1 and again["uploaded"] == 0
    with pytest.raises(ValueError):
        upload(env, [item("before.txt"), item(data=b"DIFFERENT")])
    with session_scope() as session:
        assert session.query(Document).filter(Document.department_id == env["target"]).count() == 1


def test_lock_prevents_concurrent_clear_and_upload(env):
    with sync._lock(env["scope"], env["target"]):
        with pytest.raises(ValueError, match="正在同步"):
            sync.clear_knowledge_base(env["scope"], env["target"])
        with pytest.raises(ValueError, match="正在同步"):
            upload(env)
    assert upload(env)["ok"]


def test_active_collect_task_blocks_mutation(env):
    old = seed(env)
    with session_scope() as session:
        session.add(
            CollectTask(
                tenant_id=env["tenant"],
                document_id=old,
                task_type="auto",
                status="running",
                current=env["prefix"],
            )
        )
        session.commit()
    with pytest.raises(ValueError, match="归集任务"):
        sync.clear_knowledge_base(env["scope"], env["target"])
    with pytest.raises(ValueError, match="归集任务"):
        upload(env)
    with session_scope() as session:
        assert session.get(Document, old) is not None


def test_storage_failure_reported_and_clear_can_retry(env, monkeypatch):
    old = seed(env)
    with monkeypatch.context() as patch:
        patch.setattr(
            sync,
            "delete_document",
            lambda *args, **kw: (_ for _ in ()).throw(RuntimeError("injected failure")),
        )
        result = sync.clear_knowledge_base(env["scope"], env["target"])
    assert not result["ok"] and result["failed"] == 1 and result["remaining"] == 1
    with session_scope() as session:
        assert session.get(Document, old) is not None
    assert sync.clear_knowledge_base(env["scope"], env["target"])["ok"]


def test_parse_failure_keeps_original_and_reports_failure(env, monkeypatch):
    from docspace import services

    with monkeypatch.context() as patch:
        patch.setattr(
            services,
            "_ingest_native_text",
            lambda *args: (_ for _ in ()).throw(RuntimeError("injected parse failure")),
        )
        result = upload(env)
    assert not result["ok"] and result["failed"] == 1
    document = result["results"][0]
    assert document["status"] == "failed"
    assert (
        get_storage().get(env["tenant"], f"docs/{document['document_id']}")
        == b"Updated original document"
    )


def test_http_clear_and_upload_with_only_personal_key(env):
    old = seed(env)
    client = env["client"]
    base = f"/api/sync/knowledge-bases/{env['target']}"
    response = client.post(base + "/clear")
    assert response.status_code == 200 and response.json()["deleted"] == 1
    response = client.post(base + "/documents", json={"documents": [item().model_dump()]})
    assert response.status_code == 200 and response.json()["uploaded"] == 1
    assert response.headers["cache-control"] == "no-store"
    document = response.json()["results"][0]
    assert (
        get_storage().get(env["tenant"], f"docs/{document['document_id']}")
        == b"Updated original document"
    )
    with session_scope() as session:
        assert session.get(Document, old) is None
        logs = session.scalars(
            select(AuditLog).where(
                AuditLog.object_type == "knowledge_base", AuditLog.object_id == env["target"]
            )
        ).all()
        assert logs and all(log.user_id == env["admin_id"] for log in logs)
        assert all(
            env["key"] not in log.detail and item().content_base64 not in log.detail for log in logs
        )


def test_http_preflight_does_not_write_and_secret_not_echoed(env):
    base = f"/api/sync/knowledge-bases/{env['target']}"
    response = env["client"].post(
        base + "/documents", json={"documents": [item().model_dump()], "validate_only": True}
    )
    assert response.status_code == 200 and response.json()["validated"] == 1
    with session_scope() as session:
        assert session.query(Document).filter(Document.department_id == env["target"]).count() == 0
    body = {"documents": [{"path": "a.txt", "content_base64": env["key"], "extra": env["key"]}]}
    response = env["client"].post(base + "/documents", json=body)
    assert response.status_code == 422 and env["key"] not in response.text
    assert (
        env["client"]
        .post(
            base + "/documents",
            json={"documents": [item().model_dump()], "tenant_id": env["tenant"]},
        )
        .status_code
        == 422
    )


def test_sync_key_lookup_is_private_and_rejects_vendor(env):
    admin_jwt = create_token(
        env["admin_id"], env["tenant"], "admin", settings.admin_secret, env["admin_version"]
    )
    response = env["client"].get(
        "/api/admin/sync-key", headers={"Authorization": "Bearer " + admin_jwt}
    )
    assert response.status_code == 200 and response.json()["key"] == env["key"]
    assert response.headers["cache-control"] == "no-store"
    vendor_jwt = create_token(-1, env["tenant"], "vendor_admin", settings.admin_secret)
    assert (
        env["client"]
        .get("/api/admin/sync-key", headers={"Authorization": "Bearer " + vendor_jwt})
        .status_code
        == 403
    )
    assert env["client"].get("/api/admin/sync-key").status_code == 401


def test_http_conflicts_partial_failure_and_body_size(env, monkeypatch):
    base = f"/api/sync/knowledge-bases/{env['target']}"
    old = seed(env)
    with sync._lock(env["scope"], env["target"]):
        assert env["client"].post(base + "/clear").status_code == 409
    with monkeypatch.context() as patch:
        patch.setattr(
            sync,
            "delete_document",
            lambda *args, **kw: (_ for _ in ()).throw(RuntimeError("injected failure")),
        )
        response = env["client"].post(base + "/clear")
        assert (
            response.status_code == 207
            and not response.json()["ok"]
            and response.json()["remaining"] == 1
        )
    monkeypatch.setattr(settings, "knowledge_base_sync_max_batch_mb", 1)
    body = "x" * (4 * 1024 * 1024)
    assert env["client"].post(base + "/documents", content=body).status_code == 413
    assert (
        env["client"]
        .post(base + "/documents", content=body, headers={"Authorization": "Bearer wrong-key"})
        .status_code
        == 401
    )
    with session_scope() as session:
        assert session.get(Document, old) is not None


def test_no_new_mcp_tools_or_external_client_script(env):
    import asyncio

    from docspace.mcp_server import mcp

    tools = asyncio.run(mcp.list_tools())
    assert len(tools) == 10 and not {"clear_knowledge_base", "upload_knowledge_base_documents"} & {
        t.name for t in tools
    }
    assert not Path("scripts/sync_knowledge_base.py").exists()
