"""R2 改动 11 测试（T10）：文档批量操作（batch-delete / 部门清空）。

覆盖执行单 T10：
① batch-delete 多文档全生命周期清理（对象存储 + 视图文件 + ReadableView +
   DocumentAsset + VisionCache）
② 部分失败返回 deleted/failed（混入不存在的 id）
③ 越权 403（dept_admin 批量含不可见部门文档 → 整批拒绝）
④ clear 部门数量正确 / 空部门 deleted=0 / 越权 403
⑤ 审计留痕（batch-delete 与 clear 逐条记录）
"""
import io
from pathlib import Path

import httpx
import pytest

from docspace.admin_auth import create_token
from docspace.config import settings as admin_settings
from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import (AuditLog, Base, Department, Document,
                             DocumentAsset, ReadableView, User, UserDepartment,
                             VisionCache)
from docspace.seed import seed_demo
from docspace.services import _view_path, ingest_document
from docspace.storage import get_storage


def _png_bytes(w=40, h=30) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        legal = session.query(Department).filter(Department.name == "法务部").first()
        # 3 篇文档：技术部 2（含图）+ 法务部 1（含图）
        ingest_document(session, keys["tenant_id"], tech.id, "方案.md", "方案.md",
                        "# 方案\n内容".encode())
        ingest_document(session, keys["tenant_id"], tech.id, "资质.png", "资质.png",
                        _png_bytes())
        ingest_document(session, keys["tenant_id"], legal.id, "合同.png", "合同.png",
                        _png_bytes())
        return keys


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _admin_token(c):
    r = await c.post("/api/admin/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def _create_dept_admin(c, token, username: str, dept_ids: list[int],
                            tenant_id: int) -> str:
    r = await c.post("/api/admin/users",
                     json={"username": username, "role": "dept_admin",
                           "department_ids": dept_ids},
                     headers=_h(token))
    assert r.status_code == 200, r.text
    with session_scope() as s:
        uid = s.query(User).filter(User.username == username).first().id
    return create_token(uid, tenant_id, "dept_admin", admin_settings.admin_secret)


def _dept_doc_ids(session, dept_name: str) -> list[int]:
    dep = session.query(Department).filter(Department.name == dept_name).first()
    return [d.id for d in session.query(Document)
            .filter(Document.department_id == dep.id).all()]


def _dept_id(session, dept_name: str) -> int:
    return session.query(Department).filter(Department.name == dept_name).first().id


def _count_audit(action: str) -> int:
    with session_scope() as s:
        return s.query(AuditLog).filter(AuditLog.action == action).count()


# ---- ① 全生命周期清理 ----
async def test_batch_delete_full_lifecycle(seeded):
    async with _client() as c:
        token = await _admin_token(c)
        with session_scope() as s:
            tech_ids = _dept_doc_ids(s, "技术部")
        r = await c.post("/api/admin/docs/batch-delete",
                         json={"doc_ids": tech_ids}, headers=_h(token))
        assert r.status_code == 200
        assert r.json() == {"deleted": 2, "failed": 0}
        with session_scope() as s:
            assert s.query(Document).count() == 1  # 只剩法务部合同
            for did in tech_ids:
                assert s.query(ReadableView).filter(
                    ReadableView.document_id == did).count() == 0
                assert s.query(DocumentAsset).filter(
                    DocumentAsset.document_id == did).count() == 0
                assert s.query(VisionCache).filter(
                    VisionCache.document_id == did).count() == 0
                assert not _view_path(did).exists()
        # 对象存储原文件已删（本地存储目录下无文件）
        storage_dir = Path(admin_settings.local_storage_dir)
        for did in tech_ids:
            assert not (storage_dir / f"docs/{did}").exists()
            assert not list((storage_dir / "assets").glob(f"{did}/*"))


# ---- ② 部分失败：deleted / failed 分开返回 ----
async def test_batch_delete_partial_failure(seeded):
    async with _client() as c:
        token = await _admin_token(c)
        with session_scope() as s:
            tech_ids = _dept_doc_ids(s, "技术部")
        ids = tech_ids + [999999]  # 混入不存在的 id
        r = await c.post("/api/admin/docs/batch-delete",
                         json={"doc_ids": ids}, headers=_h(token))
        assert r.status_code == 200
        body = r.json()
        assert body["deleted"] == len(tech_ids) and body["failed"] == 1
        with session_scope() as s:
            assert s.query(Document).count() == 1  # 法务部文档不受影响


# ---- ③ 越权 403：dept_admin 批量含不可见部门文档 → 整批拒绝 ----
async def test_batch_delete_forbidden(seeded):
    async with _client() as c:
        token = await _admin_token(c)
        with session_scope() as s:
            tech_ids = _dept_doc_ids(s, "技术部")
            legal_ids = _dept_doc_ids(s, "法务部")
            tech_id = _dept_id(s, "技术部")
        boss_payload = await _create_dept_admin(c, token, "boss", [tech_id],
                                                seeded["tenant_id"])
        # 技术部可见 + 法务部不可见 → 整批 403（一条不删）
        r2 = await c.post("/api/admin/docs/batch-delete",
                          json={"doc_ids": tech_ids + legal_ids},
                          headers=_h(boss_payload))
        assert r2.status_code == 403
        with session_scope() as s:
            assert s.query(Document).count() == 3  # 一条未删


# ---- ④ clear：数量正确 / 空部门 deleted=0 / 越权 403 ----
async def test_clear_department(seeded):
    async with _client() as c:
        token = await _admin_token(c)
        with session_scope() as s:
            tech_id = _dept_id(s, "技术部")
            legal_id = _dept_id(s, "法务部")
            before = _dept_doc_ids(s, "技术部")
        r = await c.post(f"/api/admin/departments/{tech_id}/docs/clear",
                         headers=_h(token))
        assert r.status_code == 200
        assert r.json()["deleted"] == len(before)
        with session_scope() as s:
            assert s.query(Document).filter(
                Document.department_id == tech_id).count() == 0
            assert s.query(Document).count() == 1  # 法务部不受影响
        # 空部门 → deleted=0
        r2 = await c.post(f"/api/admin/departments/{tech_id}/docs/clear",
                          headers=_h(token))
        assert r2.status_code == 200
        assert r2.json()["deleted"] == 0
        # dept_admin 越权清非法务部 → 403
        boss_payload = await _create_dept_admin(c, token, "boss_clear", [tech_id],
                                                seeded["tenant_id"])
        r4 = await c.post(f"/api/admin/departments/{legal_id}/docs/clear",
                          headers=_h(boss_payload))
        assert r4.status_code == 403
        with session_scope() as s:
            assert s.query(Document).count() == 1  # 法务部文档仍在


# ---- ⑤ 审计留痕 ----
async def test_batch_ops_audited(seeded):
    async with _client() as c:
        token = await _admin_token(c)
        with session_scope() as s:
            tech_ids = _dept_doc_ids(s, "技术部")
            legal_id = _dept_id(s, "法务部")
        before = _count_audit("delete")
        # batch-delete 2 篇 → 2 条审计
        r = await c.post("/api/admin/docs/batch-delete",
                         json={"doc_ids": tech_ids}, headers=_h(token))
        assert r.status_code == 200
        assert _count_audit("delete") == before + 2
        # clear 法务部 1 篇 → +1 条
        r2 = await c.post(f"/api/admin/departments/{legal_id}/docs/clear",
                          headers=_h(token))
        assert r2.status_code == 200
        assert r2.json()["deleted"] == 1
        assert _count_audit("delete") == before + 3
        with session_scope() as s:
            assert s.query(Document).count() == 0
