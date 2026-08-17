import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import AuditLog, Base, Department, Document
from docspace.seed import seed_demo


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        return seed_demo(session)


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _login(c, username="admin", password="admin123"):
    r = await c.post("/api/admin/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return r.json()["token"]


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def test_upload_batch_multiple(seeded):
    async with _client() as c:
        t = await _login(c)
        files = [("file", ("a.md", "# A\n正文".encode(), "text/markdown")),
                 ("file", ("b.md", "# B\n正文".encode(), "text/markdown"))]
        r = await c.post("/api/admin/upload", files=files,
                         data={"dept": "技术部"}, headers=_h(t))
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) == 2
        assert all(row["status"] == "ready" for row in rows)
        assert {row["path"] for row in rows} == {"a.md", "b.md"}
        with session_scope() as s:
            assert s.query(Document).count() == 2
            # 审计：每文件一条 upload
            audit = s.query(AuditLog).filter(AuditLog.action == "upload").all()
            assert len(audit) == 2


async def test_upload_filename_with_subdir(seeded):
    """文件夹上传：multipart 文件名为 webkitRelativePath（含顶层文件夹/子目录）→
    path 保留目录结构且格式仍按后缀识别。"""
    async with _client() as c:
        t = await _login(c)
        files = [("file", ("方案包/子目录/a.md", "# 子文档\n正文".encode(), "text/markdown")),
                 ("file", ("方案包/b.pptx", b"", "application/octet-stream"))]
        r = await c.post("/api/admin/upload", files=files,
                         data={"dept": "技术部"}, headers=_h(t))
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) == 2
        assert rows[0]["path"] == "方案包/子目录/a.md"
        assert rows[0]["status"] == "ready"


async def test_upload_batch_duplicate_path_isolated(seeded):
    """同批重复路径：第一条成功，第二条返回 error，不中断整批。"""
    async with _client() as c:
        t = await _login(c)
        files = [("file", ("a.md", "# A".encode(), "text/markdown")),
                 ("file", ("a.md", "# A2".encode(), "text/markdown")),
                 ("file", ("b.md", "# B".encode(), "text/markdown"))]
        r = await c.post("/api/admin/upload", files=files,
                         data={"dept": "技术部"}, headers=_h(t))
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) == 3
        ok = [row for row in rows if "id" in row]
        err = [row for row in rows if "error" in row]
        assert len(ok) == 2 and len(err) == 1
        assert err[0]["path"] == "a.md"
        assert "error" in err[0] and err[0]["error"]


async def test_upload_batch_dept_not_found(seeded):
    async with _client() as c:
        t = await _login(c)
        files = [("file", ("a.md", "# A".encode(), "text/markdown"))]
        r = await c.post("/api/admin/upload", files=files,
                         data={"dept": "不存在的部门"}, headers=_h(t))
        assert r.status_code == 404


async def test_upload_batch_unauthorized(seeded):
    async with _client() as c:
        files = [("file", ("a.md", "# A".encode(), "text/markdown"))]
        r = await c.post("/api/admin/upload", files=files, data={"dept": "技术部"})
        assert r.status_code == 401
