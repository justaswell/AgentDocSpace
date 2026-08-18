"""M10 存量补转述脚本测试（T4）：scripts/transcribe_images 幂等 + 失败列表。

覆盖执行单 T4 两用例：
① 幂等：只补未转述的（ready 文档跳过、VisionCache 命中不重复调用 API）
② 失败列表打印：视觉未配置/失败 → 文档保持 pending 且失败列表非空
"""
import io
import json
import sys
from pathlib import Path

import pytest

from docspace.auth import resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Document, ReadableView
from docspace.seed import seed_demo
from docspace.services import ingest_document, read_doc

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.transcribe_images import main as transcribe_main  # noqa: E402


def _png_bytes(w=40, h=30) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def _mock_vision(monkeypatch, fail: bool = False):
    import docspace.vision as vision_mod
    from docspace.config import settings

    settings.vision_base_url = "http://mock/vision"
    settings.vision_api_key = "mock-key"
    calls = {"n": 0}

    def fake_post(*a, **kw):
        calls["n"] += 1
        if fail:
            raise RuntimeError("mock 失败")

        class Resp:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {
                    "content": "证书编号：CERT-2026-0001"}}]}

            def raise_for_status(self):
                return None

        return Resp()

    monkeypatch.setattr(vision_mod.httpx, "post", fake_post)
    return calls


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        # 存量：视觉未配置时上传的 pending 图片文档 + 一个 ready 的文本文档
        doc = ingest_document(session, keys["tenant_id"], tech.id, "资质.png",
                              "资质.png", _png_bytes())
        ingest_document(session, keys["tenant_id"], tech.id, "方案.md", "方案.md",
                        "第一章内容".encode("utf-8"))
        return {**keys, "pending_doc_id": doc.id}


def test_t4_idempotent_backfill(seeded, monkeypatch):
    """① 幂等：补转述 pending 图片文档；重复执行跳过（ready + 缓存命中）。"""
    with session_scope() as session:
        assert session.get(Document, seeded["pending_doc_id"]).status == "pending"
    calls = _mock_vision(monkeypatch)
    rc = transcribe_main()
    assert rc == 0
    with session_scope() as session:
        doc = session.get(Document, seeded["pending_doc_id"])
        assert doc.status == "ready"
        views = session.query(ReadableView).filter(
            ReadableView.document_id == doc.id).all()
        assert views[0].source_type == "vision"
    # read 验证转述内容
    with session_scope() as session:
        r = read_doc(session, resolve_api_key(seeded["tech_key"]),
                     "技术部/资质.png", page=1)
    assert "CERT-2026-0001" in r["content"]
    assert calls["n"] == 1
    # 第二次执行：文档已 ready → 全部跳过，不再调用 API
    rc2 = transcribe_main()
    assert rc2 == 0
    assert calls["n"] == 1


def test_t4_failure_listed(seeded, monkeypatch):
    """② 视觉 API 失败 → 文档保持 pending，失败列表非空（返回码 1）。"""
    calls = _mock_vision(monkeypatch, fail=True)
    rc = transcribe_main()
    assert rc == 1  # 有失败 → 非零返回
    assert calls["n"] >= 1
    with session_scope() as session:
        assert session.get(Document, seeded["pending_doc_id"]).status == "pending"
