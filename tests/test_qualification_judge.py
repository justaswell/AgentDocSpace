"""Task 4: 判断链路（LLM 主链路 + VLM 兜底 + 手动预填）。"""
import io
import json

import pytest

from docspace.config import settings
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Document, Tenant


def _png_bytes():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def _mock_llm(monkeypatch, answer):
    """mock OpenAI 兼容文本端点（vision base_url/key + text_model）。"""
    import docspace.vision as vision_mod
    settings.vision_base_url = "http://mock/llm"
    settings.vision_api_key = "mock-key"
    settings.llm_base_url = ""
    settings.llm_api_key = ""
    settings.llm_model = ""
    settings.text_model = "qwen-turbo"

    def fake_post(*a, **kw):
        assert kw["json"]["model"] == "qwen-turbo"  # 走文本模型

        class Resp:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {"choices": [{"message": {"content": answer}}]}
        return Resp()
    monkeypatch.setattr(vision_mod.httpx, "post", fake_post)


def test_judge_qualification_text_returns_list(tmp_path, monkeypatch):
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    _mock_llm(monkeypatch, json.dumps([
        {"is_qualification": True, "category": "营业执照", "domain": "工商",
         "name": "营业执照", "org": "市监局", "valid_until": "2027-12-31",
         "confidence": "high"}]))
    from docspace.vision import judge_qualification_text
    with session_scope() as session:
        t = Tenant(name="t1"); session.add(t); session.flush(); tid = t.id
        out = judge_qualification_text(session, tid, 1, 1, "营业执照 统一社会信用代码 9123...")
    assert len(out) == 1 and out[0]["category"] == "营业执照"


def test_judge_qualification_text_empty_array(tmp_path, monkeypatch):
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    _mock_llm(monkeypatch, "[]")
    from docspace.vision import judge_qualification_text
    with session_scope() as session:
        out = judge_qualification_text(session, 1, 1, 1, "普通会议纪要...")
    assert out == []


def test_vlm_fallback_used_when_ocr_empty(tmp_path, monkeypatch):
    """OCR 无文字 → VLM 兜底（mock judge_qualification 被调用且返回列表）。"""
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    _mock_llm(monkeypatch, "[]")
    import docspace.qualifications as qual_mod
    import docspace.vision as vision_mod
    settings.vision_base_url = "http://mock/vlm"
    settings.vision_api_key = "mock-key"
    settings.qualification_vlm_fallback = True
    monkeypatch.setattr(vision_mod, "judge_qualification",
                        lambda *a, **kw: [{"is_qualification": True, "category": "许可证",
                                           "domain": "", "name": "安全生产许可证",
                                           "org": "", "valid_until": "", "confidence": "high"}])
    with session_scope() as session:
        from docspace.models import Department
        t = Tenant(name="t1"); session.add(t); session.flush(); tid = t.id
        dept = Department(tenant_id=tid, name="技术部")
        session.add(dept); session.flush()
        doc = Document(tenant_id=tid, department_id=dept.id, path="a.png", original_name="a.png",
                       format="png", size_bytes=10, status="ready")
        session.add(doc); session.flush()
        monkeypatch.setattr(qual_mod, "_page_judge_image",
                            lambda session, doc, page: (_png_bytes(), "image/png"))
        out = qual_mod.judge_page(session, doc, 1, "")  # OCR 无文字
    assert out and out[0]["category"] == "许可证"
