"""管理后台 /api/admin/docs 分页与关键字搜索（llmwiki P4）。"""
import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base, Department
from docspace.seed import seed_demo
from docspace.services import ingest_document


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        shared = session.query(Department).filter(Department.name == "共享区").first()
        for i, (dep, name) in enumerate([
            (tech, "项目/方案.md"), (tech, "项目/排期.md"),
            (tech, "规范/编码规范.md"), (shared, "公告.md"),
        ]):
            ingest_document(session, keys["tenant_id"], dep.id, name, name,
                            f"内容{i}".encode("utf-8"))
        return keys


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _token(c):
    r = await c.post("/api/admin/login", json={"username": "admin", "password": "admin123"})
    return r.json()["token"]


async def test_docs_plain_list_backward_compat(seeded):
    """不传 page：保持全量平铺数组（兼容旧调用）。"""
    async with _client() as c:
        token = await _token(c)
        r = await c.get("/api/admin/docs", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200
        data = r.json()
        assert isinstance(data, list)
        assert len(data) == 4


async def test_docs_pagination(seeded):
    """传 page：分页模式 {items, total, page, page_size}，新文档在前。"""
    async with _client() as c:
        token = await _token(c)
        h = {"Authorization": f"Bearer {token}"}
        r = await c.get("/api/admin/docs", params={"page": 1, "page_size": 3}, headers=h)
        data = r.json()
        assert data["total"] == 4
        assert data["page"] == 1
        assert data["page_size"] == 3
        assert len(data["items"]) == 3
        r2 = await c.get("/api/admin/docs", params={"page": 2, "page_size": 3}, headers=h)
        data2 = r2.json()
        assert data2["total"] == 4
        assert len(data2["items"]) == 1
        # 分页不重不漏（新文档在前：公告 → 编码规范 → 排期 / 方案）
        ids = [i["id"] for i in data["items"]] + [i["id"] for i in data2["items"]]
        assert len(set(ids)) == 4
        # 超出范围返回空页
        r3 = await c.get("/api/admin/docs", params={"page": 9, "page_size": 3}, headers=h)
        assert r3.json()["items"] == []


async def test_docs_keyword_search(seeded):
    """keyword：对 path/original_name 模糊匹配（LIKE）。"""
    async with _client() as c:
        token = await _token(c)
        h = {"Authorization": f"Bearer {token}"}
        r = await c.get("/api/admin/docs", params={"keyword": "方案"}, headers=h)
        data = r.json()  # 无 page：返回过滤后的全量数组
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["path"] == "项目/方案.md"
        # 关键字命中 original_name
        r = await c.get("/api/admin/docs", params={"keyword": "公告"}, headers=h)
        data = r.json()
        assert len(data) == 1
        assert data[0]["path"] == "公告.md"
        # 无命中
        r = await c.get("/api/admin/docs", params={"keyword": "不存在的东西"}, headers=h)
        assert r.json() == []
        # 分页 + 关键字组合
        r = await c.get("/api/admin/docs", params={"keyword": "项目", "page": 1, "page_size": 10}, headers=h)
        data = r.json()
        assert data["total"] == 2
        assert len(data["items"]) == 2
