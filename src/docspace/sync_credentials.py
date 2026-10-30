"""可解密的个人同步凭据；显式初始化，事务内加锁，密码变化不轮换。"""

import hashlib
import hmac
import json
from collections.abc import Callable

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from docspace.contexts import SyncScope
from docspace.credentials import cipher
from docspace.department_permissions import visible_department_ids
from docspace.models import AdminSyncCredential, User
from docspace.service_types import SessionFactory


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class SyncCredentialService:
    def __init__(self, session_factory: SessionFactory, cipher_factory: Callable[[], Fernet]):
        self.sessions = session_factory
        self.cipher = cipher_factory

    def ensure(self, session: Session, user: User) -> AdminSyncCredential | None:
        """调用方提交事务；先锁用户，再做当前读，串行化同用户首次初始化。"""
        session.flush()
        locked = session.scalar(
            select(User)
            .where(User.id == user.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            locked is None
            or locked.role not in ("admin", "dept_admin")
            or locked.tenant_id is None
            or locked.is_deleted
            or not locked.password_hash
        ):
            return None
        row = session.scalar(
            select(AdminSyncCredential)
            .where(AdminSyncCredential.user_id == locked.id)
            .with_for_update()
        )
        if row is None:
            key = digest(f"{locked.id}:{locked.password_hash}")
            row = AdminSyncCredential(
                user_id=locked.id,
                key_hash=digest(key),
                ciphertext=self.cipher()
                .encrypt(json.dumps({"user_id": locked.id, "key": key}).encode())
                .decode(),
            )
            session.add(row)
            session.flush()
        return row

    def read(self, session: Session, user: User) -> str | None:
        row = session.scalar(
            select(AdminSyncCredential).where(AdminSyncCredential.user_id == user.id)
        )
        if row is None:
            return None
        try:
            data = json.loads(self.cipher().decrypt(row.ciphertext.encode()))
            key = data["key"]
            if data["user_id"] != user.id or not hmac.compare_digest(row.key_hash, digest(key)):
                raise ValueError()
            return key
        except (InvalidToken, KeyError, ValueError, TypeError):
            raise RuntimeError("同步密钥解密失败，请检查加密主密钥") from None

    def resolve(self, key: str) -> SyncScope | None:
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            return None
        with self.sessions() as session:
            user = session.scalar(
                select(User)
                .join(AdminSyncCredential)
                .where(AdminSyncCredential.key_hash == digest(key))
            )
            if (
                user is None
                or user.status != "active"
                or user.is_deleted
                or user.role not in ("admin", "dept_admin")
                or user.tenant_id is None
            ):
                return None
            return SyncScope(
                user.tenant_id,
                user.id,
                frozenset(visible_department_ids(session, user.tenant_id, user.id, user.role)),
            )

    def initialize(self, engine) -> None:
        with Session(engine) as session, session.begin():
            users = session.scalars(
                select(User).where(User.role.in_(["admin", "dept_admin"])).order_by(User.id)
            ).all()
            for user in users:
                self.ensure(session, user)


def get_sync_credential_service() -> SyncCredentialService:
    """组合根；业务对象只依赖传入的会话和密码学实现。"""
    from docspace.db import session_scope

    return SyncCredentialService(session_scope, cipher)


# 兼容现有内部调用；不注册任何全局 ORM 事件。
def ensure_sync_key(session: Session, user: User):
    return get_sync_credential_service().ensure(session, user)


def read_sync_key(session: Session, user: User):
    return get_sync_credential_service().read(session, user)


def resolve_sync_key(key: str):
    return get_sync_credential_service().resolve(key)


def initialize_sync_keys(engine):
    get_sync_credential_service().initialize(engine)
