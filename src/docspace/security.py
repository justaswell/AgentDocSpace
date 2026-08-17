import hashlib
import secrets


def generate_api_key() -> str:
    """生成 API key（明文只展示一次，数据库只存哈希）。"""
    return secrets.token_urlsafe(32)


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()
