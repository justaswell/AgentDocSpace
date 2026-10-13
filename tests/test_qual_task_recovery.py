"""云端专有故障回归：归集任务的互斥与「重启残留」（清单 2026-09）。

用户现象：本地怎么跑都正常，云端 docker 部署经常「归集卡住/出差错」——
进度永远停在「进行中」，再点归集只返回 409「已有归集任务在运行中」。

根因（三条叠加，本地单进程 + 不中途重启所以看不到）：
1. 归集任务跑在 **web 进程内的 daemon 线程** 上；容器重启/重新部署/OOM 被杀后
   线程消失，DB 里那行仍是 status='running'；
2. 归集互斥只判断「本租户有没有 running 任务」→ 残留行**永久堵死**后续归集；
3. 原先的「先查 running 再插入」没有加锁，而部署脚本用 --workers 2 起了两个进程，
   同一租户的两个请求能同时通过检查，跑出两个并发全量归集（互相覆盖资质与 wiki）。

修复：按心跳租约恢复 recover_stale_tasks() + 原子占位 _claim_recollect_task() +
独立心跳与线程入口兜底 _recollect_worker_guarded()，保留其他副本的活跃任务。
"""
from datetime import timedelta

import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, CollectTask
from docspace.qualifications import (
    _claim_recollect_task, _recollect_worker_guarded, recover_stale_tasks,
    recollect_docs_async, _heartbeat_recollect_task, _utcnow, _TASK_LEASE_SECONDS,
    get_collect_status, _renew_task_lease)
from docspace.seed import seed_demo


@pytest.fixture()
def tenant_id(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
    return keys["tenant_id"]


def _add_task(tenant_id, status, task_type="recollect", stale=False):
    with session_scope() as session:
        t = CollectTask(tenant_id=tenant_id, task_type=task_type, status=status,
                        doc_ids="[]", total=0, done=0, total_images=0,
                        updated_at=_utcnow() - timedelta(
                            seconds=_TASK_LEASE_SECONDS + 1 if stale else 0))
        session.add(t)
        session.commit()
        return t.id


def test_claim_is_exclusive(tenant_id):
    """原子占位：同一租户第二次认领必须失败（原先是先查再插，存在竞态）。"""
    with session_scope() as session:
        first = _claim_recollect_task(session, tenant_id, [], 0)
        assert first is not None
        session.commit()
        second = _claim_recollect_task(session, tenant_id, [], 0)
        assert second is None, "已有 running 任务时不应再占位"


def test_recollect_docs_async_returns_minus_one_when_running(tenant_id, monkeypatch):
    """已有任务运行中 → 返回 -1（接口据此回 409）。"""
    monkeypatch.setattr("docspace.qualifications._recollect_worker_guarded",
                        lambda *a, **k: None)     # 不起真线程
    assert recollect_docs_async(tenant_id, []) == 0
    assert recollect_docs_async(tenant_id, []) == -1


def test_recover_stale_tasks_frees_the_tenant(tenant_id, monkeypatch):
    """核心回归：残留的 running 行被收尾后，该租户可以重新归集。"""
    stale_id = _add_task(tenant_id, "running", stale=True)
    _add_task(tenant_id, "pending", task_type="auto")

    result = recover_stale_tasks()
    assert result["failed"] == 1
    assert result["pending"] == 1              # auto 任务保持排队（sync 幂等）

    with session_scope() as session:
        stale = session.get(CollectTask, stale_id)
        assert stale.status == "failed"
        assert "中断" in (stale.current or "")

    # 收尾之后能再次占位（修复前这里会一直返回 None → 用户永远 409）
    monkeypatch.setattr("docspace.qualifications._recollect_worker_guarded",
                        lambda *a, **k: None)
    assert recollect_docs_async(tenant_id, []) == 0


def test_recover_keeps_done_tasks_untouched(tenant_id):
    done_id = _add_task(tenant_id, "done")
    recover_stale_tasks()
    with session_scope() as session:
        assert session.get(CollectTask, done_id).status == "done"


def test_worker_crash_marks_failed(tenant_id, monkeypatch):
    """线程内异常 → 任务置 failed（否则线程死了、行还 running，又是一次永久卡死）。"""
    task_id = _add_task(tenant_id, "running")

    def boom(*args, **kwargs):
        raise RuntimeError("模拟 DB 抖动")

    monkeypatch.setattr("docspace.qualifications._recollect_worker", boom)
    _recollect_worker_guarded(task_id, tenant_id, [])
    with session_scope() as session:
        t = session.get(CollectTask, task_id)
        assert t.status == "failed"
        assert "中断" in (t.current or "")


def test_recover_stale_tasks_is_idempotent(tenant_id):
    _add_task(tenant_id, "running", stale=True)
    assert recover_stale_tasks()["failed"] == 1
    assert recover_stale_tasks()["failed"] == 0    # 再跑一次无事可做


def test_startup_preserves_other_replica_active_task(tenant_id):
    task_id = _add_task(tenant_id, "running")
    assert recover_stale_tasks()["failed"] == 0
    with session_scope() as session:
        assert session.get(CollectTask, task_id).status == "running"
        assert _claim_recollect_task(session, tenant_id, [], 0) is None


def test_heartbeat_keeps_task_alive_without_progress(tenant_id, monkeypatch):
    import docspace.qualifications as qual_mod

    task_id = _add_task(tenant_id, "running")
    now = _utcnow()
    # 没有页级进度时，独立心跳也能使任务在原租约到期后保持活跃。
    monkeypatch.setattr(qual_mod, "_utcnow", lambda: now + timedelta(seconds=200))
    assert _heartbeat_recollect_task(task_id)
    monkeypatch.setattr(qual_mod, "_utcnow", lambda: now + timedelta(seconds=350))
    assert recover_stale_tasks()["failed"] == 0


def test_expired_task_cannot_renew_or_run(tenant_id, monkeypatch):
    task_id = _add_task(tenant_id, "running", stale=True)
    assert not _heartbeat_recollect_task(task_id)
    calls = []
    monkeypatch.setattr("docspace.qualifications._recollect_worker", lambda *a: calls.append(a))
    _recollect_worker_guarded(task_id, tenant_id, [])
    assert calls == []
    with session_scope() as session:
        assert session.get(CollectTask, task_id).status == "failed"


def test_progress_poll_reaps_task_after_restart(tenant_id):
    _add_task(tenant_id, "running", stale=True)
    assert not get_collect_status(tenant_id)["running"]


def test_claim_reaps_expired_task_without_restart(tenant_id):
    old_id = _add_task(tenant_id, "running", stale=True)
    with session_scope() as session:
        new_id = _claim_recollect_task(session, tenant_id, [], 0)
        session.commit()
        assert new_id is not None and new_id != old_id
        assert session.get(CollectTask, old_id).status == "failed"


def test_expired_progress_does_not_revive_task(tenant_id):
    task_id = _add_task(tenant_id, "running", stale=True)
    with session_scope() as session:
        assert not _renew_task_lease(session, task_id, done=1, status="done")
        session.commit()
    assert recover_stale_tasks()["failed"] == 1


def test_worker_heartbeats_while_processing_and_stops_after_exit(tenant_id, monkeypatch):
    import threading
    import docspace.qualifications as qual_mod

    task_id = _add_task(tenant_id, "running")
    processing = threading.Event()
    heartbeat_seen = threading.Event()
    finish = threading.Event()
    original = _heartbeat_recollect_task

    def heartbeat(task_id):
        ok = original(task_id)
        if processing.is_set():
            heartbeat_seen.set()
        return ok

    def worker(*args):
        processing.set()
        assert finish.wait(3), "测试未释放 worker"

    monkeypatch.setattr(qual_mod, "_heartbeat_recollect_task", heartbeat)
    monkeypatch.setattr(qual_mod, "_TASK_HEARTBEAT_SECONDS", 0.02)
    monkeypatch.setattr(qual_mod, "_recollect_worker", worker)
    thread = threading.Thread(target=_recollect_worker_guarded, args=(task_id, tenant_id, []))
    thread.start()
    try:
        assert processing.wait(2)
        assert heartbeat_seen.wait(2), "耗时处理期间未更新独立心跳"
    finally:
        finish.set()
        thread.join(timeout=3)
    assert not thread.is_alive()
    assert not any(t.name == f"recollect-heartbeat-{task_id}" for t in threading.enumerate())


@pytest.mark.parametrize("enabled", [True, False])
async def test_per_process_jobs_run_when_global_jobs_disabled(tenant_id, monkeypatch, enabled):
    from fastapi import FastAPI
    from docspace.config import settings
    from docspace.main import create_app
    from docspace.mcp_server import mcp

    calls = []
    monkeypatch.setattr(settings, "background_jobs", enabled)
    monkeypatch.setattr("docspace.audit.start_usage_flusher", lambda: calls.append("usage"))
    monkeypatch.setattr("docspace.settings_store.start_settings_reloader", lambda: calls.append("settings"))
    monkeypatch.setattr("docspace.qa_cleanup.start_qa_cleanup_scheduler", lambda: calls.append("qa"))
    monkeypatch.setattr(mcp, "streamable_http_app", lambda: FastAPI())
    app = create_app()
    async with app.router.lifespan_context(app):
        assert calls == ["usage", "settings"] + (["qa"] if enabled else [])
