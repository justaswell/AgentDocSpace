from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from docspace.config import settings

_engine: Engine | None = None
_SessionLocal: sessionmaker | None = None


def _enable_sqlite_fk(dbapi_conn, _record):
    """sqlite 测试强制外键约束（与 MySQL 行为一致）：
    R3 发现——ORM delete 无 relationship 时删除顺序不保证，sqlite 默认不强制 FK
    会掩盖「子表残留导致父行删不掉」类问题（document_assets FK 1451）。"""
    cursor = dbapi_conn.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def init_engine(url: str | None = None) -> Engine:
    """初始化全局引擎（测试中传入 sqlite 覆盖默认 MySQL）。"""
    global _engine, _SessionLocal
    url = url or settings.db_url
    _engine = create_engine(url, pool_pre_ping=True)
    if url.startswith("sqlite"):
        event.listen(_engine, "connect", _enable_sqlite_fk)
    _SessionLocal = sessionmaker(bind=_engine, autoflush=False, expire_on_commit=False)
    return _engine


def get_engine() -> Engine:
    if _engine is None:
        init_engine()
    assert _engine is not None
    return _engine


@contextmanager
def session_scope():
    if _SessionLocal is None:
        init_engine()
    assert _SessionLocal is not None
    with _SessionLocal() as session:
        yield session
