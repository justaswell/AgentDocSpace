"""统一 53 位雪花 ID：41 位毫秒、6 位节点、6 位序列，前端可精确表示。

MySQL 预留序列块，允许多个进程共用节点号，时钟回拨和重启均不会重用 ID。
分配事务独立提交；业务回滚只会留下空号。
"""

import os
import threading
import time
from weakref import WeakKeyDictionary

from sqlalchemy import create_engine, text

EPOCH_MS = 1577836800000  # 2020-01-01 UTC
MAX_SAFE_ID = (1 << 53) - 1
_lock = threading.Lock()
_blocks = WeakKeyDictionary()
_allocators = WeakKeyDictionary()


def _reset_after_fork():
    global _lock, _blocks, _allocators
    # 子进程不能复用父进程尚未消费的序列块或持有的线程锁。
    for allocator in _allocators.values():
        allocator.dispose(close=False)
    _lock = threading.Lock()
    _blocks = WeakKeyDictionary()
    _allocators = WeakKeyDictionary()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)


def next_id(engine=None) -> int:
    from docspace.config import settings

    if engine is None:
        from docspace.db import get_engine

        engine = get_engine()
    if engine.dialect.name != "mysql":
        raise RuntimeError("统一 ID 分配器要求 MySQL")
    node = settings.id_node_id
    with _lock:
        pools = _blocks.setdefault(engine, {})
        start, end = pools.get(node, (0, -1))
        if start > end:
            now = int(time.time() * 1000) - EPOCH_MS
            if not 0 <= now < (1 << 41):
                raise RuntimeError("系统时间超出雪花 ID 支持范围")
            # 独立小连接池，避免业务连接池满载时所有事务等待分号连接而饿死。
            allocator = _allocators.get(engine)
            if allocator is None:
                allocator = create_engine(
                    engine.url, pool_size=1, max_overflow=0, pool_pre_ping=True
                )
                _allocators[engine] = allocator
            with allocator.begin() as connection:
                # INSERT IGNORE 会先取得共享锁，多进程再升级锁可能死锁。
                # UPSERT 直接取得排他锁，在一条语句内预留不相交的 64 个序号。
                connection.execute(
                    text(
                        "INSERT INTO id_generator_state (node_id, last_tick) VALUES (:n, :floor) "
                        "ON DUPLICATE KEY UPDATE last_tick=GREATEST(last_tick+64, :floor)"
                    ),
                    {"n": node, "floor": (now << 6) + 63},
                )
                end = connection.execute(
                    text("SELECT last_tick FROM id_generator_state WHERE node_id=:n"), {"n": node}
                ).scalar_one()
                start = end - 63
                if end >> 6 >= (1 << 41):
                    raise RuntimeError("雪花 ID 已耗尽")
        pools[node] = (start + 1, end)
        value = ((start >> 6) << 12) | (node << 6) | (start & 63)
        assert 0 < value <= MAX_SAFE_ID
        return value


def model_id(context):
    return next_id(context.connection.engine)
