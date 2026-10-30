"""搜索缓存（复用层②）：(tenant_id, query, regex, scope) → 结果，内存 + TTL。"""

import time

_MAX = 256
_TTL = 300  # 秒

_cache: dict[tuple, tuple[float, dict]] = {}


def _key(tenant_id: int, query: str, regex: bool, scope) -> tuple:
    return (tenant_id, query, bool(regex), tuple(sorted(scope)))


def get(tenant_id: int, query: str, regex: bool, scope) -> dict | None:
    k = _key(tenant_id, query, regex, scope)
    entry = _cache.get(k)
    if entry is None:
        return None
    ts, data = entry
    if time.time() - ts > _TTL:
        _cache.pop(k, None)
        return None
    return data


def put(tenant_id: int, query: str, regex: bool, scope, data: dict) -> None:
    if len(_cache) >= _MAX:
        oldest = min(_cache.items(), key=lambda kv: kv[1][0])[0]
        _cache.pop(oldest, None)
    _cache[_key(tenant_id, query, regex, scope)] = (time.time(), data)
