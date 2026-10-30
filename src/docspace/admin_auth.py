import logging
import re
import time

import jwt
from argon2 import PasswordHasher

_ph = PasswordHasher()
_JWT_ALG = "HS256"
_JWT_EXP = 12 * 3600  # 12 小时
_logger = logging.getLogger("docspace.qualification")

# 弱口令黑名单（子串匹配，大小写不敏感）——防止回到 admin123 时代的默认弱口令
_WEAK_PASSWORDS = (
    "admin123",
    "vendor123",
    "legal123",
    "tech123",
    "docspace",
    "docspace123",
    "123456",
    "12345678",
    "123456789",
    "1234567890",
    "888888",
    "666666",
    "password",
    "qwerty",
    "qwerty123",
    "abc123",
    "iloveyou",
    "admin",
    "root",
)


def hash_password(pw: str) -> str:
    """argon2 密码哈希（管理后台登录用，绝不存明文）。"""
    return _ph.hash(pw)


def password_strength_error(pw: str) -> str | None:
    """弱口令校验：合规返回 None，否则返回中文错误文案。

    规则：长度 ≥10、同时包含字母与数字、不命中常见弱口令黑名单。
    （初始超管 / 新建企业初始超管等入口统一调用，杜绝弱口令回潮。）
    """
    if not pw or len(pw) < 10:
        return "长度至少 10 位"
    if not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        return "需同时包含字母与数字"
    low = pw.lower()
    if any(w in low for w in _WEAK_PASSWORDS):
        return "命中了常见弱口令（如 admin123 / 123456 / docspace 等），请更换"
    return None


def verify_password(pw: str, pw_hash: str) -> bool:
    try:
        return _ph.verify(pw_hash, pw)
    except Exception as e:
        _logger.debug("[认证] 密码验证异常: %s", e)
        return False


def create_token(
    user_id: int, tenant_id: int | None, role: str, secret: str, auth_version: int = 0
) -> str:
    """签发管理端 JWT（HS256，12h 有效）。"""
    payload = {
        "user_id": user_id,
        "tenant_id": tenant_id,
        "role": role,
        "auth_version": auth_version,
        "exp": int(time.time()) + _JWT_EXP,
    }
    return jwt.encode(payload, secret, algorithm=_JWT_ALG)


def decode_token(token: str, secret: str) -> dict:
    return jwt.decode(token, secret, algorithms=[_JWT_ALG])
