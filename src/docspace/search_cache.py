"""搜索缓存（复用层②）：(tenant_id, query, regex, scope, dept, path) → 结果，内存 + TTL。

注意：dept/path 必须参与 key。否则先做全量搜索、再做范围限定时会命中全量缓存，
导致「限定范围」形同虚设（返回本应被排除的文档）。
"""
import time

_MAX = 256
_TTL = 300  # 秒

_cache: dict[tuple, tuple[float, dict]] = {}


def _norm_path(path: str | None) -> str | None:
    """与 search._visible_docs 一致的路径归一化，避免同一范围产生多个缓存条目。"""
    if not path:
        return None
    return "/".join(p for p in path.split("/") if p) or None


def _key(tenant_id: int, query: str, regex: bool, scope,
         dept: str | None = None, path: str | None = None) -> tuple:
    return (tenant_id, query, bool(regex), tuple(sorted(scope)), dept, _norm_path(path))


def get(tenant_id: int, query: str, regex: bool, scope,
        dept: str | None = None, path: str | None = None) -> dict | None:
    k = _key(tenant_id, query, regex, scope, dept, path)
    entry = _cache.get(k)
    if entry is None:
        return None
    ts, data = entry
    if time.time() - ts > _TTL:
        _cache.pop(k, None)
        return None
    return data


def put(tenant_id: int, query: str, regex: bool, scope, data: dict,
        dept: str | None = None, path: str | None = None) -> None:
    if len(_cache) >= _MAX:
        oldest = min(_cache.items(), key=lambda kv: kv[1][0])[0]
        _cache.pop(oldest, None)
    _cache[_key(tenant_id, query, regex, scope, dept, path)] = (time.time(), data)


def invalidate_tenant(tenant_id: int) -> None:
    """文档同步后使本进程租户及厂商跨租户缓存失效。"""
    for key in list(_cache):
        if key[0] in (tenant_id, None):
            _cache.pop(key, None)
