import pytest

from docspace.audit import flush_usage, log, recent_actions, record_usage
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import AuditLog, Base, UsageSample
from docspace.seed import seed_demo


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
    return keys


def test_log_and_recent(seeded):
    with session_scope() as session:
        log(session, seeded["tenant_id"], 1, "read", "document", 5)
        log(session, seeded["tenant_id"], 2, "search", "", None, "ok")
        acts = recent_actions(session, seeded["tenant_id"], limit=10)
        assert len(acts) == 2
        assert acts[0]["action"] == "search"  # 新的在前
        assert session.query(AuditLog).count() == 2


def test_usage_record_and_flush(seeded):
    # 内存计数 → flush 写 UsageSample
    record_usage(seeded["tenant_id"], bytes_in=100, bytes_out=300, calls=2)
    with session_scope() as session:
        flush_usage(session)
        row = session.query(UsageSample).filter(
            UsageSample.tenant_id == seeded["tenant_id"]).first()
        assert row is not None
        assert row.bytes_in == 100 and row.bytes_out == 300 and row.mcp_calls == 2
