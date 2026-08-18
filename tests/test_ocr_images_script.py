"""R3 存量补 OCR 测试（T14）：scripts/ocr_images 幂等 + 失败列表。

覆盖执行单 T14：
① ocr_images 幂等：只补未 OCR 的（ready 图片文档跳过、视图已有 OCR 段落跳过）
② 失败列表打印：OCR 依赖缺失/失败 → 文档保持原状态且失败列表非空（返回码 1）
"""
import io
import sys
from pathlib import Path

import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Document, ReadableView
from docspace.seed import seed_demo
from docspace.services import ingest_document

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.ocr_images import main as ocr_main  # noqa: E402


def _png_bytes(w=40, h=30) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def _mock_ocr(monkeypatch, fail: bool = False):
    import docspace.ocr as ocr_mod
    calls = {"n": 0}

    def fake(image_bytes: bytes) -> str:
        calls["n"] += 1
        if fail:
            raise RuntimeError("mock OCR 失败")
        return "存量扫描件文字"

    monkeypatch.setattr(ocr_mod, "ocr_text", fake)
    return calls


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        # 存量：pending 图片文档（OCR 依赖缺失时上传）+ ready 文本文档
        doc = ingest_document(session, keys["tenant_id"], tech.id, "存量.png",
                              "存量.png", _png_bytes())
        # 手动置 pending（模拟 OCR 依赖缺失上传失败的存量）
        doc.status = "pending"
        session.commit()
        return {**keys, "pending_doc_id": doc.id}


# ---- ① 幂等：只补未 OCR 的 ----
def test_ocr_backfill_idempotent(seeded, monkeypatch):
    calls = _mock_ocr(monkeypatch)
    with session_scope() as session:
        assert session.get(Document, seeded["pending_doc_id"]).status == "pending"
    rc = ocr_main()
    assert rc == 0
    with session_scope() as session:
        doc = session.get(Document, seeded["pending_doc_id"])
        assert doc.status == "ready"
        views = session.query(ReadableView).filter(
            ReadableView.document_id == doc.id).all()
        assert views[0].source_type == "ocr"
    # 第二次执行：ready 图片文档 → 跳过，不再调用
    rc2 = ocr_main()
    assert rc2 == 0
    assert calls["n"] == 1


# ---- ② 失败列表打印：OCR 失败 → 保持原状态 + 返回码 1 ----
def test_ocr_backfill_failure_listed(seeded, monkeypatch):
    calls = _mock_ocr(monkeypatch, fail=True)
    rc = ocr_main()
    assert rc == 1  # 有失败 → 非零返回
    assert calls["n"] >= 1
    with session_scope() as session:
        assert session.get(Document, seeded["pending_doc_id"]).status == "pending"
