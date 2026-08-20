import logging
import time

import jwt
from argon2 import PasswordHasher

_ph = PasswordHasher()
_JWT_ALG = "HS256"
_JWT_EXP = 12 * 3600  # 12 小时
_logger = logging.getLogger("docspace.qualification")


def hash_password(pw: str) -> str:
    """argon2 密码哈希（管理后台登录用，绝不存明文）。"""
    return _ph.hash(pw)



def verify_password(pw: str, pw_hash: str) -> bool:
    try:
        return _ph.verify(pw_hash, pw)
    except Exception as e:
        _logger.debug("[认证] 密码验证异常: %s", e)
        return False


def create_token(user_id: int, tenant_id: int | None, role: str, secret: str) -> str:
    """签发管理端 JWT（HS256，12h 有效）。"""
    payload = {
        "user_id": user_id,
        "tenant_id": tenant_id,
        "role": role,
        "exp": int(time.time()) + _JWT_EXP,
    }
    return jwt.encode(payload, secret, algorithm=_JWT_ALG)


def decode_token(token: str, secret: str) -> dict:
    return jwt.decode(token, secret, algorithms=[_JWT_ALG])
