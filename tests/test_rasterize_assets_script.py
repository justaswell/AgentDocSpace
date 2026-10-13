"""存量迁移脚本 scripts/rasterize_assets.py：矢量资产 → PNG（含丢弃策略与幂等）。

安全背景同 tests/test_vector_raster.py：/assets/ 只服务位图，历史遗留的矢量资产
必须迁移（转换）或丢弃，否则旧链接 404、且存在被直接打开执行脚本的风险。
"""
import io
import sys

import pytest
from PIL import Image

from docspace.config import settings
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Document, DocumentAsset, Tenant
from docspace.pipeline import vector
from docspace.storage import get_storage
from scripts import rasterize_assets


def _png(w: int = 60, h: int = 40) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (1, 2, 3)).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture()
def seeded_assets(tmp_path, monkeypatch):
    """两个矢量资产：一个能转（假后端），一个转不了（丢弃）。"""
    db_url = f"sqlite:///{tmp_path}/test.db"
    init_engine(db_url)
    Base.metadata.create_all(get_engine())
    monkeypatch.setattr(settings, "db_url", db_url)
    monkeypatch.setattr(settings, "use_local_storage", True)
    monkeypatch.setattr(settings, "local_storage_dir", str(tmp_path / "storage"))
    monkeypatch.setattr(vector, "cairosvg_available", lambda: True)   # 让脚本的前置检查通过

    storage = get_storage()
    with session_scope() as session:
        tenant = Tenant(name="演示客户")
        session.add(tenant)
        session.flush()
        dept = Department(tenant_id=tenant.id, name="资质库", is_qualification=True)
        session.add(dept)
        session.flush()
        doc = Document(tenant_id=tenant.id, department_id=dept.id, path="资质/a.svg",
                       original_name="a.svg", format="svg", size_bytes=10, status="ready")
        session.add(doc)
        session.flush()
        ok = DocumentAsset(tenant_id=tenant.id, document_id=doc.id, page=1, index=1,
                           format="svg", size_bytes=20, mime="image/svg+xml")
        bad = DocumentAsset(tenant_id=tenant.id, document_id=doc.id, page=1, index=2,
                            format="emf", size_bytes=20, mime="image/emf")
        session.add_all([ok, bad])
        session.commit()
        ids = (tenant.id, doc.id)
    storage.put(ids[0], f"assets/{ids[1]}/0001.svg", b"<svg/>")
    storage.put(ids[0], f"assets/{ids[1]}/0002.emf", b"\x01\x00\x00\x00EMF")
    return ids


def _run(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["rasterize_assets", *argv])
    return rasterize_assets.main()


def test_dry_run_changes_nothing(seeded_assets, monkeypatch):
    tenant_id, doc_id = seeded_assets
    assert _run(monkeypatch, "--dry-run") == 0
    storage = get_storage()
    assert storage.get(tenant_id, f"assets/{doc_id}/0001.svg")   # 原对象还在
    with session_scope() as s:
        assert s.query(DocumentAsset).count() == 2
        assert {a.format for a in s.query(DocumentAsset).all()} == {"svg", "emf"}


def test_execute_converts_and_discards(seeded_assets, monkeypatch):
    tenant_id, doc_id = seeded_assets
    # 假后端：svg 能转，emf 转不了（模拟 emf 无 LibreOffice）
    monkeypatch.setattr(vector, "to_png",
                        lambda fmt, data: _png() if fmt == "svg" else None)
    assert _run(monkeypatch) == 0

    storage = get_storage()
    with session_scope() as s:
        rows = {a.index: a for a in s.query(DocumentAsset).all()}
        assert set(rows) == {1}, "转不了的 emf 资产应被丢弃"
        assert rows[1].format == "png"
        assert rows[1].mime == "image/png"
        assert rows[1].size_bytes == len(_png())

    # 对象存储：png 就位，两个旧矢量对象都已删除
    assert storage.get(tenant_id, f"assets/{doc_id}/0001.png").startswith(b"\x89PNG")
    for stale in ("0001.svg", "0002.emf"):
        with pytest.raises(Exception):
            storage.get(tenant_id, f"assets/{doc_id}/{stale}")


def test_second_run_is_noop(seeded_assets, monkeypatch):
    monkeypatch.setattr(vector, "to_png", lambda fmt, data: None)
    assert _run(monkeypatch) == 0
    with session_scope() as s:
        assert s.query(DocumentAsset).count() == 0      # 全部丢弃
    assert _run(monkeypatch) == 0                       # 再跑无事可做


def test_aborts_without_any_backend(seeded_assets, monkeypatch, capsys):
    monkeypatch.setattr(vector, "cairosvg_available", lambda: False)
    monkeypatch.setattr(vector, "soffice_available", lambda: False)
    assert _run(monkeypatch) == 2
    assert "没有任何矢量图转换后端" in capsys.readouterr().out
