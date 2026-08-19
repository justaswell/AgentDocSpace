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


def test_judge_qualification_text_filters_low_confidence(tmp_path, monkeypatch):
    """low confidence 条目被过滤（is_qualification=True 但要素残缺/形态存疑不归集）。"""
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    _mock_llm(monkeypatch, json.dumps([
        {"is_qualification": True, "category": "其他", "domain": "",
         "name": "模糊扫描件", "org": "", "valid_until": "", "confidence": "low"},
        {"is_qualification": True, "category": "许可证", "domain": "安全",
         "name": "安全生产许可证", "org": "应急局", "valid_until": "2028-06-30",
         "confidence": "high"},
    ]))
    from docspace.vision import judge_qualification_text
    with session_scope() as session:
        out = judge_qualification_text(session, 1, 1, 1, "安全生产许可证 编号 123...")
    assert len(out) == 1 and out[0]["name"] == "安全生产许可证"


def test_check_llm_unconfigured():
    """LLM 未配置（conftest 默认清空）→ ok=False + 中文原因。"""
    from docspace.config import settings
    from docspace.vision import check_llm
    settings.llm_base_url = ""
    settings.llm_api_key = ""
    settings.vision_base_url = ""
    settings.vision_api_key = ""
    r = check_llm()
    assert r["ok"] is False and "未配置" in r["error"]


def test_check_llm_ok(tmp_path, monkeypatch):
    """LLM 配置可用且连通（mock httpx.post 返回 200）→ ok=True。"""
    import docspace.vision as vision_mod
    settings.llm_base_url = "http://mock/llm"
    settings.llm_api_key = "mock-key"
    settings.llm_model = "qwen-turbo"

    class Resp:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": "hi"}}]}
    monkeypatch.setattr(vision_mod.httpx, "post", lambda *a, **kw: Resp())
    from docspace.vision import check_llm
    r = check_llm()
    assert r["ok"] is True and r["error"] is None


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


def test_judge_qualification_text_filters_id_card(tmp_path, monkeypatch):
    """身份证一律不归集：模型误判为资质（含姓名+身份证号）也应被过滤。"""
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    _mock_llm(monkeypatch, json.dumps([
        {"is_qualification": True, "category": "其他", "domain": "",
         "name": "居民身份证", "org": "", "valid_until": "", "confidence": "high"},
        {"is_qualification": True, "category": "营业执照", "domain": "工商",
         "name": "营业执照", "org": "市监局", "valid_until": "2027-12-31",
         "confidence": "high"},
    ]))
    from docspace.vision import judge_qualification_text
    with session_scope() as session:
        out = judge_qualification_text(session, 1, 1, 1,
                                       "居民身份证 公民身份号码 3203... 营业执照 ...")
    assert len(out) == 1 and out[0]["name"] == "营业执照"  # 身份证被剔除


def test_judge_qualification_vlm_filters_id_card(tmp_path, monkeypatch):
    """VLM 图片链路：返回身份证条目被过滤，正常资质保留。"""
    import docspace.vision as vision_mod
    settings.vision_base_url = "http://mock/vlm"
    settings.vision_api_key = "mock-key"
    settings.vision_model = "qwen-vl-max"

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": json.dumps([
                {"is_qualification": True, "category": "其他", "domain": "",
                 "name": "身份证", "org": "", "valid_until": "", "confidence": "high"},
                {"is_qualification": True, "category": "认证证书", "domain": "质量",
                 "name": "ISO9001认证证书", "org": "认证中心", "valid_until": "2028-01-01",
                 "confidence": "high"},
            ])}}]}
    monkeypatch.setattr(vision_mod.httpx, "post", lambda *a, **kw: Resp())
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    from docspace.vision import judge_qualification
    out = judge_qualification(None, 1, 1, 1, _png_bytes(), "image/png")
    assert len(out) == 1 and out[0]["name"] == "ISO9001认证证书"  # 身份证被滤


def test_judge_qualification_text_filters_id_number_field(tmp_path, monkeypatch):
    """身份证号码字段触发过滤：名称无「身份证」但含「身份证号码」也应过滤。"""
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    _mock_llm(monkeypatch, json.dumps([
        {"is_qualification": True, "category": "其他", "domain": "",
         "name": "证件", "org": "", "valid_until": "", "confidence": "high"},
    ]))
    from docspace.vision import _name_looks_like_id_card
    # 直接测过滤器：名称不含身份证，但 org 含身份证号码
    e = {"name": "证件", "org": "居民身份证号码 3203...", "category": "其他"}
    assert _name_looks_like_id_card(e) is True
