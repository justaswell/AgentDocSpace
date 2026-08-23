"""审计与用量采集（M4→M15）：MCP 调用留痕 + 出入字节统计 + 最近动态 + 后台定时 flush。"""
import json
import logging
import threading
import time

from docspace.models import AuditLog, UsageSample

_logger = logging.getLogger("docspace.qualification")

# 内存用量计数：tenant_id -> {"bytes_in": int, "bytes_out": int, "calls": int, "started": float}
_usage: dict[int, dict] = {}

_flush_stop = threading.Event()
_flush_thread: threading.Thread | None = None


def log(session, tenant_id: int | None, user_id: int | None, action: str,
        object_type: str = "", object_id: int | None = None,
        detail: str = "", result: str = "ok") -> None:
    session.add(AuditLog(tenant_id=tenant_id, user_id=user_id, action=action,
                         object_type=object_type, object_id=object_id,
                         detail=detail, result=result))
    session.flush()  # 同 session 后续查询立即可见（db 的 sessionmaker autoflush=False）


def recent_actions(session, tenant_id: int, limit: int = 20) -> list[dict]:
    rows = (session.query(AuditLog)
            .filter(AuditLog.tenant_id == tenant_id)
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
            .limit(limit).all())
    return [{"id": r.id, "action": r.action, "object_type": r.object_type,
             "object_id": r.object_id, "detail": r.detail, "result": r.result,
             "created_at": r.created_at.isoformat()} for r in rows]


def record_usage(tenant_id: int, bytes_in: int = 0, bytes_out: int = 0, calls: int = 1) -> None:
    """内存计数（约 30s 粒度，flush 时落库）。"""
    cur = _usage.setdefault(tenant_id, {"bytes_in": 0, "bytes_out": 0, "calls": 0,
                                        "started": time.time()})
    cur["bytes_in"] += bytes_in
    cur["bytes_out"] += bytes_out
    cur["calls"] += calls


def flush_usage(session) -> list[UsageSample]:
    """把内存计数写入 UsageSample 并清零，返回本次写入的行。

    即使 calls=0 且 bytes_in=0，只要有 bytes_out 也落库（不丢出向带宽）。
    """
    rows = []
    for tenant_id, cur in list(_usage.items()):
        if cur["calls"] <= 0 and cur["bytes_in"] <= 0 and cur["bytes_out"] <= 0:
            continue
        rows.append(UsageSample(tenant_id=tenant_id, bytes_in=cur["bytes_in"],
                                bytes_out=cur["bytes_out"], mcp_calls=cur["calls"]))
        _usage.pop(tenant_id, None)
    if rows:
        session.add_all(rows)
        session.commit()
    return rows


def _flush_loop(interval: float = 30.0) -> None:
    """后台定时 flush 线程：每 interval 秒把内存计数落库，防止进程重启丢数据。"""
    from docspace.db import session_scope
    while not _flush_stop.wait(interval):
        try:
            with session_scope() as session:
                flush_usage(session)
        except Exception:
            _logger.warning("[用量] 定时 flush 失败，下次重试", exc_info=True)


def start_usage_flusher(interval: float = 30.0) -> threading.Thread:
    """启动后台用量 flush 线程（daemon，随进程退出）。"""
    global _flush_thread
    if _flush_thread is not None and _flush_thread.is_alive():
        return _flush_thread
    _flush_stop.clear()
    t = threading.Thread(target=_flush_loop, args=(interval,),
                         name="usage-flusher", daemon=True)
    t.start()
    _flush_thread = t
    return t


class AuditMiddleware:
    """MCP 请求审计：解析 JSON-RPC body，tools/call 记 AuditLog + 字节入 Usage 计数。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []
        resp_bytes = 0

        async def receive_wrapper():
            message = await receive()
            if message["type"] == "http.request" and message.get("body"):
                chunks.append(message["body"])
            return message

        async def send_wrapper(message):
            nonlocal resp_bytes
            if message["type"] == "http.response.body":
                resp_bytes += len(message.get("body", b""))
            await send(message)

        await self.app(scope, receive_wrapper, send_wrapper)

        body = b"".join(chunks)
        if not body:
            return
        try:
            req = json.loads(body)
            method = req.get("method")
            if method == "tools/call":
                from docspace.auth import current_user
                from docspace.db import session_scope

                user = current_user.get()
                name = req.get("params", {}).get("name", "")
                args = req.get("params", {}).get("arguments", {})
                detail = json.dumps({k: str(v)[:200] for k, v in (args or {}).items()},
                                    ensure_ascii=False)[:500]
                with session_scope() as session:
                    log(session, user.tenant_id if user else None,
                        user.user_id if user else None, name, "mcp", None,
                        detail, "ok" if resp_bytes >= 0 else "failed")
                    session.commit()
                if user and user.tenant_id is not None:
                    record_usage(user.tenant_id, bytes_in=len(body), bytes_out=resp_bytes, calls=1)
        except Exception as e:
            # 审计失败不影响请求本身
            _logger.warning("[审计] 记录失败，已跳过: %s", e, exc_info=True)
