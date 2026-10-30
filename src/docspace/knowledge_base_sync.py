"""知识库同步业务。知识库=部门文档空间，不接收服务器文件路径或下载 URL。"""

import base64
import binascii
import hashlib
import json
import logging
import re
import unicodedata
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import PurePosixPath

from sqlalchemy import select, text
from sqlalchemy.engine import Engine

from docspace import formats
from docspace.audit import log
from docspace.config import Settings, settings
from docspace.contexts import SyncScope as SyncScope
from docspace.document_lifecycle import delete_document
from docspace.models import CollectTask, Department, Document, QaPair, Tenant
from docspace.search_cache import invalidate_tenant
from docspace.service_types import SessionFactory
from docspace.services import ingest_document
from docspace.storage import ObjectStorage, get_storage
from docspace.sync_schemas import SyncDocument as SyncDocument

_logger = logging.getLogger("docspace.qualification")


class SyncConflict(ValueError):
    pass


def _target(session, caller, knowledge_base_id):
    if caller.tenant_id < 1 or session.get(Tenant, caller.tenant_id) is None:
        raise PermissionError("同步配置对应的企业不存在")
    if isinstance(knowledge_base_id, bool) or knowledge_base_id < 1:
        raise ValueError("knowledge_base_id 必须是有效的知识库 ID")
    department = session.scalar(
        select(Department).where(
            Department.id == knowledge_base_id, Department.tenant_id == caller.tenant_id
        )
    )
    if department is None or department.id not in caller.allowed_department_ids:
        raise PermissionError("知识库不存在或不属于当前企业")
    return department


def _path(value):
    value = unicodedata.normalize("NFC", value)
    if (
        not value
        or value.startswith("/")
        or "\\" in value
        or re.match(r"^[A-Za-z]:", value)
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
        or any(part in ("", ".", "..") for part in value.split("/"))
    ):
        raise ValueError("文档路径必须是无 . 或 .. 段的相对路径，不能含盘符、反斜线或控制字符")
    if len(value) > 512 or len(PurePosixPath(value).name) > 256:
        raise ValueError("文档路径或文件名过长")
    if formats.of(value) not in formats.UPLOADABLE:
        raise ValueError("不支持的文件格式；支持 " + formats.supported_hint())
    return value


def _decode(documents, configuration):
    if not documents or len(documents) > configuration.knowledge_base_sync_max_files:
        raise ValueError(f"每批须包含 1–{configuration.knowledge_base_sync_max_files} 个文档")
    file_limit = configuration.max_upload_mb * 1024 * 1024
    batch_limit = configuration.knowledge_base_sync_max_batch_mb * 1024 * 1024
    decoded, paths, total = [], set(), 0
    for item in documents:
        path = _path(item.path)
        if path.casefold() in paths:
            raise ValueError("同一批次包含重复文档路径")
        paths.add(path.casefold())
        value = item.content_base64
        if len(value) > 4 * ((file_limit + 2) // 3):
            raise ValueError(f"单个文件不能超过 {configuration.max_upload_mb}MB")
        # 先估算整批上限，再解码，避免大批量内容撑爆内存。
        padding = len(value) - len(value.rstrip("="))
        estimated = len(value) // 4 * 3 - padding
        if total + estimated > batch_limit:
            raise ValueError(f"整批文件不能超过 {configuration.knowledge_base_sync_max_batch_mb}MB")
        try:
            data = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("文档内容不是有效的标准 Base64") from None
        if len(data) > file_limit:
            raise ValueError(f"单个文件不能超过 {configuration.max_upload_mb}MB")
        total += len(data)
        if total > batch_limit:
            raise ValueError(f"整批文件不能超过 {configuration.knowledge_base_sync_max_batch_mb}MB")
        decoded.append((path, data))
    return decoded, total


def _busy(session, tenant_id):
    if session.scalar(
        select(CollectTask.id)
        .where(CollectTask.tenant_id == tenant_id, CollectTask.status == "running")
        .limit(1)
    ):
        raise SyncConflict("当前企业有运行中的资质归集任务，请等待完成或停止后再同步")


def _invalidate_qa(session, tenant_id, document_id):
    # 答案可能混有已删原文，只要引用被删文档便使该问答整体失效，不保留过时答案。
    removed = 0
    for pair in session.scalars(select(QaPair).where(QaPair.tenant_id == tenant_id)):
        try:
            references = json.loads(pair.doc_ids)
        except (ValueError, TypeError):
            continue
        if isinstance(references, list) and document_id in references:
            session.delete(pair)
            removed += 1
    return removed


class KnowledgeBaseSyncService:
    """协调同步事务及存储生命周期；依赖由组合根注入。"""

    def __init__(
        self,
        session_factory: SessionFactory,
        engine_provider: Callable[[], Engine],
        storage_factory: Callable[[], ObjectStorage],
        ingest: Callable,
        delete: Callable,
        configuration: Settings,
    ):
        self.sessions = session_factory
        self.engine_provider = engine_provider
        self.storage_factory = storage_factory
        self.ingest_document = ingest
        self.delete_document = delete
        self.configuration = configuration

    def list_knowledge_bases(self, caller: SyncScope) -> dict:
        """只加载有权访问的知识库及其文档，目录是从相对路径推导的虚拟节点。"""
        with self.sessions() as session:
            departments = session.scalars(
                select(Department)
                .where(
                    Department.tenant_id == caller.tenant_id,
                    Department.id.in_(caller.allowed_department_ids),
                )
                .order_by(Department.id)
            ).all()
            documents = session.scalars(
                select(Document)
                .where(
                    Document.tenant_id == caller.tenant_id,
                    Document.department_id.in_([d.id for d in departments]),
                )
                .order_by(Document.path, Document.id)
            ).all()
            by_department: dict[int, list[Document]] = {}
            for document in documents:
                by_department.setdefault(document.department_id, []).append(document)
            items = []
            for department in departments:
                root: list[dict[str, object]] = []
                directories = {"": root}
                docs = by_department.get(department.id, [])
                for document in docs:
                    parts = document.path.split("/")
                    parent = ""
                    for part in parts[:-1]:
                        path = f"{parent}/{part}" if parent else part
                        if path not in directories:
                            children: list[dict[str, object]] = []
                            directories[parent].append(
                                {
                                    "type": "directory",
                                    "name": part,
                                    "path": path,
                                    "children": children,
                                }
                            )
                            directories[path] = children
                        parent = path
                    directories[parent].append(
                        {
                            "type": "document",
                            "id": document.id,
                            "name": parts[-1],
                            "path": document.path,
                            "original_name": document.original_name,
                            "format": document.format,
                            "size_bytes": document.size_bytes,
                            "status": document.status,
                        }
                    )
                items.append(
                    {
                        "id": department.id,
                        "name": department.name,
                        "is_shared": department.is_shared,
                        "is_qualification": department.is_qualification,
                        "document_count": len(docs),
                        "children": root,
                    }
                )
            return {"ok": True, "items": items, "total": len(items)}

    @contextmanager
    def _lock(self, caller, knowledge_base_id):
        """命名锁跨 ingest_document 的逐文件 commit 生效；同库同步请求互斥。"""
        engine = self.engine_provider()
        if engine.dialect.name != "mysql":
            raise RuntimeError("知识库同步要求使用 MySQL")
        identity = f"{engine.url.database}:{caller.tenant_id}:{knowledge_base_id}"
        name = "docspace_sync_" + hashlib.sha256(identity.encode()).hexdigest()[:40]
        with engine.connect() as connection:
            acquired = connection.execute(
                text("SELECT GET_LOCK(:name, 0)"), {"name": name}
            ).scalar()
            connection.commit()
            if acquired != 1:
                raise SyncConflict("该知识库正在同步，请稍后重试")
            try:
                yield
            finally:
                connection.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": name})
                connection.commit()

    def _audit(self, caller, knowledge_base_id, action, result, **counts):
        # 不记录 Base64、正文或密钥；拒绝和失败也可追踪。
        try:
            with self.sessions() as session:
                log(
                    session,
                    caller.tenant_id,
                    caller.user_id,
                    action,
                    "knowledge_base",
                    knowledge_base_id,
                    detail=json.dumps(counts, ensure_ascii=False),
                    result=result,
                )
                session.commit()
        except Exception:
            _logger.warning(
                "[知识库同步] 审计记录失败 action=%s knowledge_base=%s", action, knowledge_base_id
            )

    def clear_knowledge_base(self, caller: SyncScope, knowledge_base_id: int) -> dict:
        action = "clear_knowledge_base"
        try:
            with self.sessions() as session:
                _target(session, caller, knowledge_base_id)
            with self._lock(caller, knowledge_base_id):
                with self.sessions() as session:
                    department = _target(session, caller, knowledge_base_id)
                    _busy(session, caller.tenant_id)
                    name = department.name
                    ids = list(
                        session.scalars(
                            select(Document.id)
                            .where(
                                Document.tenant_id == caller.tenant_id,
                                Document.department_id == knowledge_base_id,
                            )
                            .order_by(Document.id)
                        )
                    )
                deleted, invalidated, errors = 0, 0, []
                for document_id in ids:
                    with self.sessions() as session:
                        _target(session, caller, knowledge_base_id)
                        _busy(session, caller.tenant_id)
                        document = session.get(Document, document_id)
                        if document is None:
                            continue
                        try:
                            self.delete_document(
                                session,
                                document,
                                strict_storage=True,
                                storage=self.storage_factory(),
                            )
                            count = _invalidate_qa(session, caller.tenant_id, document_id)
                            session.commit()
                            deleted += 1
                            invalidated += count
                        except Exception:
                            session.rollback()
                            _logger.warning("[知识库同步] 删除失败 doc=%s", document_id)
                            errors.append(
                                {
                                    "document_id": document_id,
                                    "error": "删除失败，请检查对象存储和数据库后重试",
                                }
                            )
                with self.sessions() as session:
                    remaining = (
                        session.query(Document)
                        .filter(
                            Document.tenant_id == caller.tenant_id,
                            Document.department_id == knowledge_base_id,
                        )
                        .count()
                    )
                result = {
                    "ok": not errors and remaining == 0,
                    "knowledge_base_id": knowledge_base_id,
                    "knowledge_base_name": name,
                    "deleted": deleted,
                    "failed": len(errors),
                    "remaining": remaining,
                    "invalidated_qa": invalidated,
                    "errors": errors,
                }
            invalidate_tenant(caller.tenant_id)
            self._audit(
                caller,
                knowledge_base_id,
                action,
                "ok" if result["ok"] else "failed",
                deleted=deleted,
                failed=len(errors),
            )
            return result
        except Exception as error:
            invalidate_tenant(caller.tenant_id)
            self._audit(
                caller,
                knowledge_base_id,
                action,
                "denied" if isinstance(error, PermissionError) else "failed",
            )
            raise

    def upload_knowledge_base_documents(
        self,
        caller: SyncScope,
        knowledge_base_id: int,
        documents: list[SyncDocument],
        validate_only: bool = False,
    ):
        action = "upload_knowledge_base_documents"
        try:
            with self.sessions() as session:
                department = _target(session, caller, knowledge_base_id)
                name = department.name
            decoded, total = _decode(documents, self.configuration)
            if validate_only:
                self._audit(caller, knowledge_base_id, action, "ok", validated=len(decoded))
                return {
                    "ok": True,
                    "knowledge_base_id": knowledge_base_id,
                    "validated": len(decoded),
                    "size_bytes": total,
                }
            results = []
            with self._lock(caller, knowledge_base_id):
                # 在写入首个文档前检查已有路径冲突，避免明显冲突造成半批上传。
                with self.sessions() as session:
                    _target(session, caller, knowledge_base_id)
                    _busy(session, caller.tenant_id)
                    for path, data in decoded:
                        existing = session.scalar(
                            select(Document).where(
                                Document.department_id == knowledge_base_id,
                                Document.tenant_id == caller.tenant_id,
                                Document.path == path,
                            )
                        )
                        if existing and (
                            existing.size_bytes != len(data)
                            or self.storage_factory().get(caller.tenant_id, f"docs/{existing.id}")
                            != data
                        ):
                            raise SyncConflict(
                                "知识库已存在内容不同的同路径文档，请先清空或移除冲突文档"
                            )
                for path, data in decoded:
                    with self.sessions() as session:
                        _target(session, caller, knowledge_base_id)
                        _busy(session, caller.tenant_id)
                        existing = session.scalar(
                            select(Document).where(
                                Document.department_id == knowledge_base_id,
                                Document.tenant_id == caller.tenant_id,
                                Document.path == path,
                            )
                        )
                        if existing:
                            # 完全相同的重试幂等；不同内容不能借重试覆盖现有文档。
                            if (
                                existing.size_bytes == len(data)
                                and self.storage_factory().get(
                                    caller.tenant_id, f"docs/{existing.id}"
                                )
                                == data
                            ):
                                results.append(
                                    {
                                        "path": path,
                                        "document_id": existing.id,
                                        "status": existing.status,
                                        "skipped": True,
                                    }
                                )
                                continue
                            results.append(
                                {
                                    "path": path,
                                    "status": "error",
                                    "error": "文档路径被其他上传占用，请处理冲突后重试",
                                }
                            )
                            continue
                        document = None
                        try:
                            document = self.ingest_document(
                                session,
                                caller.tenant_id,
                                knowledge_base_id,
                                path,
                                PurePosixPath(path).name,
                                data,
                            )
                            results.append(
                                {
                                    "path": path,
                                    "document_id": document.id,
                                    "status": document.status,
                                    "skipped": False,
                                }
                            )
                        except Exception:
                            session.rollback()
                            _logger.warning(
                                "[知识库同步] 上传失败 knowledge_base=%s path=%s",
                                knowledge_base_id,
                                path,
                            )
                            results.append(
                                {
                                    "path": path,
                                    "status": "error",
                                    "error": "上传失败，请检查对象存储和数据库后重试",
                                }
                            )
            uploaded = sum(
                not item.get("skipped") and item["status"] != "error" for item in results
            )
            failed = sum(item["status"] in ("failed", "error") for item in results)
            pending = sum(item["status"] == "pending" for item in results)
            skipped = sum(bool(item.get("skipped")) for item in results)
            invalidate_tenant(caller.tenant_id)
            self._audit(
                caller,
                knowledge_base_id,
                action,
                "ok" if not failed and not pending else "failed",
                uploaded=uploaded,
                failed=failed,
                pending=pending,
                skipped=skipped,
            )
            return {
                "ok": not failed and not pending,
                "knowledge_base_id": knowledge_base_id,
                "knowledge_base_name": name,
                "uploaded": uploaded,
                "skipped": skipped,
                "failed": failed,
                "pending": pending,
                "results": results,
            }
        except Exception as error:
            invalidate_tenant(caller.tenant_id)
            self._audit(
                caller,
                knowledge_base_id,
                action,
                "denied" if isinstance(error, PermissionError) else "failed",
            )
            raise


def get_knowledge_base_sync_service() -> KnowledgeBaseSyncService:
    from docspace.db import get_engine, session_scope

    return KnowledgeBaseSyncService(
        session_scope, get_engine, get_storage, ingest_document, delete_document, settings
    )


def list_knowledge_bases(caller):
    return get_knowledge_base_sync_service().list_knowledge_bases(caller)


def clear_knowledge_base(caller, knowledge_base_id):
    return get_knowledge_base_sync_service().clear_knowledge_base(caller, knowledge_base_id)


def upload_knowledge_base_documents(caller, knowledge_base_id, documents, validate_only=False):
    return get_knowledge_base_sync_service().upload_knowledge_base_documents(
        caller, knowledge_base_id, documents, validate_only
    )


def _lock(caller, knowledge_base_id):
    return get_knowledge_base_sync_service()._lock(caller, knowledge_base_id)
