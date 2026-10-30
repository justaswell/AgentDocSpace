"""MCP 凭据的唯一写入入口：密文和认证索引在调用方事务内同步。"""

import hmac
import json

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from docspace.config import settings
from docspace.models import User, UserMcpCredential
from docspace.security import generate_api_key, hash_api_key


def cipher() -> Fernet:
    try:
        return Fernet(settings.credential_encryption_key.encode("ascii"))
    except (ValueError, UnicodeError):
        raise RuntimeError(
            "必须在 .env 设置有效的 DOCSPACE_CREDENTIAL_ENCRYPTION_KEY（Fernet 主密钥）"
        ) from None


def issue_user_key(session: Session, user: User) -> str:
    encryption = cipher()
    session.flush()  # 绑定数据库 user_id，防止密文跨用户替换
    session.refresh(user, with_for_update=True)
    if user.is_deleted:
        raise RuntimeError("不能为已删除用户生成密钥")
    key = generate_api_key()
    encrypted = encryption.encrypt(json.dumps({"user_id": user.id, "key": key}).encode()).decode()
    row = session.get(UserMcpCredential, user.id)
    if row is None:
        session.add(UserMcpCredential(user_id=user.id, ciphertext=encrypted, key_version="v1"))
    else:
        row.ciphertext = encrypted
        row.key_version = "v1"
    user.api_key_hash = hash_api_key(key)
    session.flush()
    return key


def read_user_key(session: Session, user: User) -> str | None:
    if not user.api_key_hash:
        return None
    row = session.get(UserMcpCredential, user.id)
    if row is None:
        raise RuntimeError("密钥尚未升级，请联系管理员执行数据库升级")
    try:
        if row.key_version != "v1":
            raise ValueError()
        data = json.loads(cipher().decrypt(row.ciphertext.encode()))
        key = data["key"]
        if data["user_id"] != user.id or not hmac.compare_digest(
            hash_api_key(key), user.api_key_hash
        ):
            raise ValueError()
        return key
    except (InvalidToken, ValueError, KeyError, TypeError):
        raise RuntimeError("密钥解密失败，请检查加密主密钥及数据库备份") from None


def revoke_user_key(session: Session, user: User) -> None:
    session.flush()
    session.refresh(user, with_for_update=True)
    user.api_key_hash = None
    row = session.get(UserMcpCredential, user.id)
    if row is not None:
        session.delete(row)


def validate_credential_store():
    """启动时发现主密钥丢失/错配，避免服务带着无法解密的配置运行。"""
    from docspace.db import session_scope

    cipher()
    with session_scope() as session:
        user = session.scalar(
            select(User).join(UserMcpCredential).where(User.api_key_hash.is_not(None)).limit(1)
        )
        if user:
            read_user_key(session, user)
        from docspace.models import AdminSyncCredential
        from docspace.sync_credentials import read_sync_key

        administrator = session.scalar(select(User).join(AdminSyncCredential).limit(1))
        if administrator:
            read_sync_key(session, administrator)


def rotate_legacy_keys(engine) -> int:
    """m19 一次性轮换。标记与所有密钥同事务提交，MySQL 命名锁避免并发升级。"""
    cipher()  # 必须先有可用主密钥，配置缺失时不能废弃旧钥
    with engine.connect() as connection:
        mysql = engine.dialect.name == "mysql"
        if mysql:
            acquired = connection.execute(
                text("SELECT GET_LOCK(CONCAT(DATABASE(), '_m19_keys'), 30)")
            ).scalar()
            connection.commit()
            if acquired != 1:
                raise RuntimeError("另一个密钥迁移正在执行，请稍后重试")
        try:
            with Session(bind=connection) as session, session.begin():
                done = session.execute(
                    text("SELECT version FROM schema_versions WHERE version='m19_keys'")
                ).first()
                if done:
                    user = session.scalar(
                        select(User)
                        .join(UserMcpCredential)
                        .where(User.api_key_hash.is_not(None))
                        .limit(1)
                    )
                    if user:
                        read_user_key(session, user)
                    return 0
                users = session.scalars(
                    select(User)
                    .where(User.is_deleted.is_(False), User.api_key_hash.is_not(None))
                    .with_for_update()
                ).all()
                count = 0
                for user in users:
                    if session.get(UserMcpCredential, user.id) is None:
                        issue_user_key(session, user)
                        count += 1
                session.execute(text("INSERT INTO schema_versions (version) VALUES ('m19_keys')"))
                return count
        finally:
            if mysql:
                connection.execute(text("SELECT RELEASE_LOCK(CONCAT(DATABASE(), '_m19_keys'))"))
                connection.commit()
