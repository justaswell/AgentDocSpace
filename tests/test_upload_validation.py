"""上传校验（清单 2026-09）：不支持格式拒绝、超限拒绝、矢量文档可用。

背景：上传口此前**完全不校验文件类型**，任意文件都会被收下、写进对象存储、
并永远停在 pending（用户只看到「一直没就绪」，不知道原因）；文件大小也没有上限，
全量读进内存。本文件把这些行为钉死。
"""
import io
import zipfile
from pathlib import Path

import httpx
import pytest
from PIL import Image

import docspace.ocr as ocr_mod
from docspace.config import settings
from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base, Document, DocumentAsset
from docspace.pipeline import vector
from docspace.seed import seed_demo


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        return seed_demo(session)


@pytest.fixture()
def fake_converter(monkeypatch):
    """把矢量 → 位图换成假实现（本机无 libcairo2 / LibreOffice，真渲染跑不了）。"""
    calls: list[tuple[str, int]] = []

    def to_png(fmt: str, data: bytes):
        calls.append((fmt, len(data)))
        buf = io.BytesIO()
        Image.new("RGB", (240, 120), (200, 200, 200)).save(buf, "PNG")
        return buf.getvalue()

    monkeypatch.setattr(vector, "to_png", to_png)
    return calls


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                             base_url="http://localhost:8000")


async def _login(c, username="admin", password="admin123"):
    r = await c.post("/api/admin/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return r.json()["token"]


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def _upload(c, token, filename: str, data: bytes, dept: str = "技术部"):
    r = await c.post("/api/admin/upload",
                     files=[("file", (filename, data, "application/octet-stream"))],
                     data={"dept": dept}, headers=_h(token))
    assert r.status_code == 200
    return r.json()


async def test_unsupported_extension_rejected_without_side_effects(seeded):
    """不支持的后缀：返回可读错误，且**不落库、不写对象存储**。"""
    async with _client() as c:
        t = await _login(c)
        rows = await _upload(c, t, "安装包.rar", b"Rar!\x1a\x07\x00" + b"x" * 100)
        assert len(rows) == 1
        assert "不支持的格式" in rows[0]["error"]
        assert ".rar" in rows[0]["error"]
        assert "pdf" in rows[0]["error"]          # 报错里给出支持清单
        with session_scope() as s:
            assert s.query(Document).count() == 0
        # 对象存储里不应留下任何 docs/ 文件
        docs_dir = Path(settings.local_storage_dir)
        leftovers = list(docs_dir.glob("t*/docs/*")) if docs_dir.exists() else []
        assert leftovers == []


@pytest.mark.parametrize("name", ["a.exe", "a.js", "a.html", "a.zip", "a", "a.wmf"])
async def test_various_illegal_names_rejected(seeded, name):
    async with _client() as c:
        t = await _login(c)
        rows = await _upload(c, t, name, b"payload")
        assert rows[0].get("error"), f"{name} 应被拒绝"
        with session_scope() as s:
            assert s.query(Document).count() == 0


async def test_oversize_file_rejected(seeded, monkeypatch):
    """超过 max_upload_mb 的文件按文件粒度拒绝（不影响同批其他文件）。"""
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    async with _client() as c:
        t = await _login(c)
        r = await c.post("/api/admin/upload",
                         files=[("file", ("big.md", b"x" * (2 * 1024 * 1024), "text/markdown")),
                                ("file", ("ok.md", "# 正常".encode(), "text/markdown"))],
                         data={"dept": "技术部"}, headers=_h(t))
        assert r.status_code == 200
        rows = r.json()
        by_path = {row["path"]: row for row in rows}
        assert "上限" in by_path["big.md"]["error"]
        assert by_path["ok.md"]["status"] == "ready"     # 同批其他文件不受影响


async def test_svg_document_becomes_png_asset(seeded, fake_converter, monkeypatch):
    """svg 作为文档上传（矢量资质文件）：文档就绪，资产落库为 PNG。"""
    monkeypatch.setattr(ocr_mod, "ocr_text", lambda data: "营业执照 编号12345")
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="240" height="120">'
           '<rect width="240" height="120" fill="#0a0"/></svg>').encode()
    async with _client() as c:
        t = await _login(c)
        rows = await _upload(c, t, "资质.svg", svg)
        assert rows[0]["status"] == "ready", rows
        with session_scope() as s:
            doc = s.query(Document).one()
            assert doc.format == "svg"
            assets = s.query(DocumentAsset).all()
            assert len(assets) == 1
            assert assets[0].format == "png"            # 只落位图
            assert assets[0].mime == "image/png"
        # 对象存储里必须是 png，不能出现 svg（svg 一旦被直出就是同源 XSS）
        tenant_dir = Path(settings.local_storage_dir) / f"t{doc.tenant_id}"
        assert list(tenant_dir.glob("assets/*/*.svg")) == []
        assert list(tenant_dir.glob("assets/*/*.png"))
        assert fake_converter and fake_converter[0][0] == "svg"


async def test_svg_document_failed_conversion_marks_failed(seeded, monkeypatch):
    """矢量文档转位图失败 → 文档 failed（原文件仍保留可下载），不再静默 pending。"""
    monkeypatch.setattr(vector, "to_png", lambda fmt, data: None)
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>'
    async with _client() as c:
        t = await _login(c)
        rows = await _upload(c, t, "坏图.svg", svg)
        assert rows[0]["status"] == "failed"
        with session_scope() as s:
            doc = s.query(Document).one()
            assert doc.status == "failed"
            tenant_dir = Path(settings.local_storage_dir) / f"t{doc.tenant_id}"
            assert (tenant_dir / f"docs/{doc.id}").exists()   # 原文件仍在


async def test_embedded_svg_discarded_when_conversion_fails(seeded, monkeypatch):
    """docx 内嵌 svg 转失败：丢弃该图，但文档本身照常就绪（不阻断）。"""
    monkeypatch.setattr(vector, "to_png", lambda fmt, data: None)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml",
                   '<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
                   'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>正文</w:t></w:r></w:p>'
                   '</w:body></w:document>')
        z.writestr("word/media/image1.svg",
                   b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    async with _client() as c:
        t = await _login(c)
        rows = await _upload(c, t, "图文.docx", buf.getvalue())
        assert rows[0]["status"] == "ready"
        with session_scope() as s:
            assert s.query(DocumentAsset).count() == 0      # 该图被丢弃


async def test_known_oversize_is_rejected_before_read(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from docspace.admin import _read_upload_limited

    monkeypatch.setattr(settings, "max_upload_mb", 1)
    file = SimpleNamespace(size=2 * 1024 * 1024, read=AsyncMock())
    with pytest.raises(HTTPException) as exc:
        await _read_upload_limited(file)
    assert exc.value.status_code == 413
    file.read.assert_not_called()


async def test_unknown_size_read_is_bounded(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from docspace.admin import _read_upload_limited

    monkeypatch.setattr(settings, "max_upload_mb", 1)
    limit = 1024 * 1024
    file = SimpleNamespace(size=None, read=AsyncMock(return_value=b"x" * (limit + 1)))
    with pytest.raises(HTTPException) as exc:
        await _read_upload_limited(file)
    assert exc.value.status_code == 413
    file.read.assert_awaited_once_with(limit + 1)


@pytest.mark.parametrize("endpoint", ["/qualifications/parse", "/qualifications"])
async def test_qualification_upload_size_limit(seeded, monkeypatch, endpoint):
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    async with _client() as c:
        token = await _login(c)
        r = await c.post("/api/admin" + endpoint, headers=_h(token),
                         files={"file": ("big.png", b"x" * (1024 * 1024 + 1), "image/png")},
                         data={"name": "资质", "category": "许可证"})
        assert r.status_code == 413
        with session_scope() as s:
            assert s.query(Document).count() == 0


async def test_exact_size_limit_is_accepted(seeded, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_mb", 1)
    async with _client() as c:
        token = await _login(c)
        rows = await _upload(c, token, "limit.md", b"x" * (1024 * 1024))
        assert rows[0]["status"] == "ready"
