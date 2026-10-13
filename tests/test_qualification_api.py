"""Task 6: 资质后台 API。"""
import io

from fastapi.testclient import TestClient

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import create_app
from docspace.models import Base, Department, Document, Tenant
from docspace.seed import seed_demo


def _client():
    app = create_app()
    with session_scope() as session:
        seed_demo(session)  # 演示账号固定：admin / admin123
        session.commit()
    c = TestClient(app)
    r = c.post("/api/admin/login", json={"username": "admin", "password": "admin123"})
    assert r.status_code == 200
    return c, {"Authorization": f"Bearer {r.json()['token']}"}


def _wait_for_recollect(client, headers):
    """接口返回后线程仍在运行；等终态再断言结果，避免污染后续测试数据库。"""
    import time

    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        r = client.get("/api/admin/qualifications/recollect/status", headers=headers)
        assert r.status_code == 200
        if not r.json().get("running"):
            return
        time.sleep(0.02)
    raise AssertionError("归集任务未在测试超时前结束")


def test_qualification_list_empty(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    c, h = _client()
    r = c.get("/api/admin/qualifications", headers=h)
    assert r.status_code == 200
    assert r.json() == {"items": [], "total": 0, "page": 1, "page_size": 10}


def test_recollect_rejected_without_llm(tmp_path):
    """LLM 未配置（conftest 默认清空）时重新归集被拒绝：400 + 原因，避免后台空跑。"""
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    c, h = _client()
    r = c.post("/api/admin/qualifications/recollect", headers=h, json={})
    assert r.status_code == 400
    assert "LLM" in r.json()["detail"]


def test_manual_upload(tmp_path, monkeypatch):
    import docspace.qualifications as qual_mod
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    monkeypatch.setattr(qual_mod, "parse_image_qualification",
                        lambda img, mime: {"name": "营业执照", "category": "营业执照",
                                           "domain": "工商", "org": "市监局",
                                           "valid_until": "2027-12-31"})
    c, h = _client()
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (30, 120, 200)).save(buf, "PNG")
    r = c.post("/api/admin/qualifications",
               headers=h, files={"file": ("证书.png", buf.getvalue(), "image/png")},
               data={"name": "营业执照", "category": "营业执照", "domain": "工商",
                     "org": "市监局", "valid_until": "2027-12-31"})
    assert r.status_code == 200
    r = c.get("/api/admin/qualifications", headers=h)
    assert r.json()["total"] == 1
    item = r.json()["items"][0]
    assert item["source_type"] == "manual" and item["name"] == "营业执照"


def test_delete_and_recollect(tmp_path, monkeypatch):
    import docspace.qualifications as qual_mod
    import docspace.vision as vision_mod
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    monkeypatch.setattr(qual_mod, "judge_page",
                        lambda session, doc, page, text: [{"is_qualification": True,
                                                           "category": "许可证",
                                                           "domain": "安全", "name": "安全生产许可证",
                                                           "org": "", "valid_until": "", "confidence": "high"}])
    # 重新归集前需 LLM 可用性检查通过（conftest 默认清空视觉/LLM 配置 → check_llm 必失败）
    monkeypatch.setattr(vision_mod, "check_llm", lambda: {"ok": True, "error": None})
    c, h = _client()
    # 造一个 collect 记录（直接落库）
    with session_scope() as session:
        tid = session.query(Tenant).first().id
        tech = session.query(Department).filter(Department.name == "技术部").first()
        from docspace.services import ingest_document
        doc = ingest_document(session, tid, tech.id, "许可.md", "许可.md",
                              "安全生产许可证 编号 123".encode("utf-8"))
        session.commit()
        doc_id = doc.id
    r = c.post("/api/admin/qualifications/recollect", headers=h,
               json={"path": "许可.md"})
    assert r.status_code == 200
    _wait_for_recollect(c, h)
    r = c.get("/api/admin/qualifications", headers=h)
    assert r.json()["total"] == 1 and r.json()["items"][0]["source_type"] == "collect"
    qid = r.json()["items"][0]["id"]
    r = c.delete(f"/api/admin/qualifications/{qid}", headers=h)
    assert r.status_code == 200
    r = c.get("/api/admin/qualifications", headers=h)
    assert r.json()["total"] == 0  # 软删后列表不返回


def test_docs_tree_and_recollect_docs(tmp_path, monkeypatch):
    """M17: docs-tree 返回部门+文档树；recollect-docs 多选归集。"""
    import docspace.qualifications as qual_mod
    import docspace.vision as vision_mod
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    monkeypatch.setattr(qual_mod, "judge_page",
                        lambda session, doc, page, text: [{"is_qualification": True,
                                                           "category": "许可证",
                                                           "domain": "安全", "name": "安全生产许可证",
                                                           "org": "", "valid_until": "", "confidence": "high"}])
    monkeypatch.setattr(vision_mod, "check_llm", lambda: {"ok": True, "error": None})
    c, h = _client()
    # 造一个文档
    with session_scope() as session:
        tid = session.query(Tenant).first().id
        tech = session.query(Department).filter(Department.name == "技术部").first()
        from docspace.services import ingest_document
        doc = ingest_document(session, tid, tech.id, "许可.md", "许可.md",
                              "安全生产许可证 编号 123".encode("utf-8"))
        session.commit()
        doc_id = doc.id
    # docs-tree 接口
    r = c.get("/api/admin/qualifications/docs-tree", headers=h)
    assert r.status_code == 200
    tree = r.json()
    assert isinstance(tree, list)
    # 找到技术部节点
    tech_node = next(n for n in tree if n["name"] == "技术部")
    assert any(d["id"] == doc_id for d in tech_node["children"])
    # recollect-docs 接口
    r = c.post("/api/admin/qualifications/recollect-docs", headers=h,
               json={"doc_ids": [doc_id]})
    assert r.status_code == 200
    assert r.json()["total"] == 1
    _wait_for_recollect(c, h)
    r = c.get("/api/admin/qualifications", headers=h)
    assert r.json()["total"] == 1
    assert r.json()["items"][0]["source_type"] == "collect"
