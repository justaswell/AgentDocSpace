import hashlib
import secrets


def generate_api_key() -> str:
    """生成随机 API key；持久化须通过 credentials 服务。"""
    return secrets.token_urlsafe(32)


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()
