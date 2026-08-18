import json

import httpx
import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base, Department, Document, User
from docspace.seed import seed_demo
from docspace.services import ingest_document


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        ingest_document(session, keys["tenant_id"], tech.id, "方案.md", "方案.md",
                        "# 方案\n内容".encode())
        return keys


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _login(c, username="admin", password="admin123"):
    r = await c.post("/api/admin/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return r.json()["token"]


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def test_docs_list_and_exportable(seeded):
    async with _client() as c:
        t = await _login(c)
        r = await c.get("/api/admin/docs", headers=_h(t))
        assert r.status_code == 200
        docs = r.json()
        assert any(d["path"] == "方案.md" for d in docs)
        # 打可导出标记
        doc_id = [d for d in docs if d["path"] == "方案.md"][0]["id"]
        r2 = await c.patch(f"/api/admin/docs/{doc_id}", json={"is_exportable": True},
                           headers=_h(t))
        assert r2.status_code == 200
        with session_scope() as s:
            assert s.query(Document).get(doc_id).is_exportable is True


async def test_upload_doc(seeded):
    async with _client() as c:
        t = await _login(c)
        files = {"file": ("新文档.md", "# 新文档\n正文".encode(), "text/markdown")}
        data = {"dept": "技术部", "path": "新文档.md"}
        r = await c.post("/api/admin/upload", files=files, data=data, headers=_h(t))
        assert r.status_code == 200
        assert r.json()[0]["status"] == "ready"


async def test_user_key_generate_and_revoke(seeded):
    async with _client() as c:
        t = await _login(c)
        # 新建用户（立即生成 key；D6：普通用户须恰好 1 个部门）
        with session_scope() as s:
            tech = s.query(Department).filter(Department.name == "技术部").first()
            tech_id = tech.id
        r = await c.post("/api/admin/users", json={"username": "temp1", "role": "user",
                                                   "department_ids": [tech_id], "generate_key": True},
                         headers=_h(t))
        assert r.status_code == 200
        data = r.json()
        assert "key" in data and data["user"]["username"] == "temp1"
        # key 可用（MCP 认证）
        ctx = resolve_api_key(data["key"])
        assert ctx is not None and ctx.username == "temp1"
        # 吊销
        uid = data["user"]["id"]
        r2 = await c.delete(f"/api/admin/users/{uid}/key", headers=_h(t))
        assert r2.status_code == 200
        with session_scope() as s:
            u = s.query(User).get(uid)
            assert u.api_key_hash is None
        assert resolve_api_key(data["key"]) is None


async def test_qa_list_and_clear(seeded):
    async with _client() as c:
        t = await _login(c)
        # 先记录一个问答对
        with session_scope() as s:
            from docspace.qa import record_qa
            from docspace.auth import resolve_api_key as rak
            record_qa(s, rak(seeded["tech_key"]), "测试问题", [1], answer_summary="答案")
        r = await c.get("/api/admin/qa", headers=_h(t))
        assert r.status_code == 200
        assert len(r.json()) == 1
        r2 = await c.delete("/api/admin/qa", headers=_h(t))
        assert r2.status_code == 200
        r3 = await c.get("/api/admin/qa", headers=_h(t))
        assert r3.json() == []


async def test_audit_query(seeded):
    async with _client() as c:
        t = await _login(c)
        with session_scope() as s:
            from docspace.audit import log
            log(s, seeded["tenant_id"], 1, "read", "document", 1)
            log(s, seeded["tenant_id"], 2, "search", "", None)
            s.commit()
        r = await c.get("/api/admin/audit", headers=_h(t))
        assert r.status_code == 200
        assert len(r.json()) >= 2
        r2 = await c.get("/api/admin/audit?action=search", headers=_h(t))
        assert len(r2.json()) == 1


async def test_delete_doc_with_vision_cache(seeded):
    """删除文档须连带清理 vision_cache 外键引用（回归：曾 500）。"""
    from docspace.models import VisionCache

    async with _client() as c:
        t = await _login(c)
        with session_scope() as s:
            doc = s.query(Document).first()
            doc_id = doc.id
            s.add(VisionCache(tenant_id=seeded["tenant_id"], document_id=doc.id,
                              page=1, prompt_hash="h", answer="x"))
            s.commit()
        r = await c.delete(f"/api/admin/docs/{doc_id}", headers=_h(t))
        assert r.status_code == 200
        with session_scope() as s:
            assert s.query(Document).get(doc_id) is None
            assert s.query(VisionCache).filter(
                VisionCache.document_id == doc_id).count() == 0


async def test_delete_doc_with_assets(seeded):
    """删除已提取过图片的文档：须连带清理 document_assets（行 + 对象存储文件），
    否则 InnoDB 外键报错 → 500（M8 回归）。"""
    from docspace.auth import resolve_api_key
    from docspace.models import Department, DocumentAsset
    from docspace.services import extract_images, ingest_document
    from docspace.storage import get_storage

    async with _client() as c:
        t = await _login(c)
        with session_scope() as s:
            tech = s.query(Department).filter(Department.name == "技术部").first()
            doc = ingest_document(s, seeded["tenant_id"], tech.id, "图.png", "图.png",
                                  b"\x89PNG-fake")
            doc_id = doc.id
            extract_images(s, resolve_api_key(seeded["tech_key"]), "技术部/图.png")
            assert s.query(DocumentAsset).filter(
                DocumentAsset.document_id == doc_id).count() == 1
            get_storage().get(seeded["tenant_id"], f"assets/{doc_id}/0001.png")
        r = await c.delete(f"/api/admin/docs/{doc_id}", headers=_h(t))
        assert r.status_code == 200
        with session_scope() as s:
            assert s.query(Document).get(doc_id) is None
            assert s.query(DocumentAsset).filter(
                DocumentAsset.document_id == doc_id).count() == 0
        # 对象存储资产文件已清理（本地存储 read 应抛 FileNotFoundError）
        import pytest
        with pytest.raises(FileNotFoundError):
            get_storage().get(seeded["tenant_id"], f"assets/{doc_id}/0001.png")


async def test_dashboard_users_exclude_deleted(seeded):
    """工作台「使用用户数」不含逻辑删除账号（M9 回归）。"""
    async with _client() as c:
        t = await _login(c)
        r = await c.get("/api/admin/dashboard", headers=_h(t))
        assert r.status_code == 200
        before = r.json()["users"]
        # 删除一个用户后计数减 1
        with session_scope() as s:
            uid = s.query(User).filter(User.username == "legal1").first().id
        r2 = await c.delete(f"/api/admin/users/{uid}", headers=_h(t))
        assert r2.status_code == 200
        r3 = await c.get("/api/admin/dashboard", headers=_h(t))
        assert r3.json()["users"] == before - 1


async def test_audit_pagination(seeded):
    """审计日志分页：page/page_size 返回 items+total；不传 page 保持数组兼容。"""
    async with _client() as c:
        t = await _login(c)
        with session_scope() as s:
            from docspace.audit import log
            for i in range(5):
                log(s, seeded["tenant_id"], 1, "read", "document", i)
            s.commit()
        # 分页模式
        r = await c.get("/api/admin/audit?page=1&page_size=2", headers=_h(t))
        assert r.status_code == 200
        data = r.json()
        assert set(data.keys()) == {"items", "total", "page", "page_size"}
        assert data["total"] >= 5 and len(data["items"]) == 2
        r2 = await c.get("/api/admin/audit?page=2&page_size=2", headers=_h(t))
        assert r2.status_code == 200 and len(r2.json()["items"]) == 2
        # page<1 → 400；page_size 超上限收敛
        r3 = await c.get("/api/admin/audit?page=0", headers=_h(t))
        assert r3.status_code == 400
        # 兼容：不传 page → 数组（Dashboard 用）
        r4 = await c.get("/api/admin/audit?limit=8", headers=_h(t))
        assert r4.status_code == 200 and isinstance(r4.json(), list)


async def test_usage_summary(seeded):
    async with _client() as c:
        t = await _login(c)
        from docspace.audit import record_usage, flush_usage
        record_usage(seeded["tenant_id"], bytes_in=100, bytes_out=200, calls=2)
        with session_scope() as s:
            flush_usage(s)
        r = await c.get("/api/admin/usage", headers=_h(t))
        assert r.status_code == 200
        data = r.json()
        assert data["mcp_calls"] >= 2
        assert len(data["bandwidth"]) >= 1
        assert len(data["storage_by_dept"]) >= 1
