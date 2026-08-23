"""Task 8: wiki 资质索引页。"""
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Document, Qualification, Tenant
from docspace.qualifications import (ensure_qualification_department,
                                     refresh_wiki_category_pages)
from docspace.services import _view_path


def _seed(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        t = Tenant(name="t1"); session.add(t); session.flush(); tid = t.id
        tech = Department(tenant_id=tid, name="技术部")
        qual = ensure_qualification_department(session, tid)
        session.add_all([tech, qual]); session.flush()
        d1 = Document(tenant_id=tid, department_id=tech.id, path="a.png",
                      original_name="a.png", format="png", size_bytes=1, status="ready")
        session.add(d1); session.flush()
        session.add(Qualification(tenant_id=tid, department_id=qual.id,
                                  source_type="collect", document_id=d1.id,
                                  page=1, seq=0, asset_index=1,
                                  name="营业执照", category="营业执照", domain="工商",
                                  valid_until=None))
        session.add(Qualification(tenant_id=tid, department_id=qual.id,
                                  source_type="manual", document_id=d1.id,
                                  page=1, seq=1, asset_index=1,
                                  name="安全生产许可证", category="许可证",
                                  domain="安全", valid_until=None))
        session.commit()
        return {"tid": tid}


def test_wiki_category_pages_generated(tmp_path):
    s = _seed(tmp_path)
    from docspace.config import settings
    settings.views_dir = str(tmp_path / "views")
    with session_scope() as session:
        refresh_wiki_category_pages(session, s["tid"])
        session.commit()
    with session_scope() as session:
        qual = session.query(Department).filter(
            Department.is_qualification.is_(True)).first()
        for name in ("营业执照", "许可证"):
            doc = session.query(Document).filter(
                Document.department_id == qual.id,
                Document.path == f"_wiki/资质库/{name}.md").first()
            assert doc is not None and doc.status == "ready"
            text = _view_path(doc.id).read_text(encoding="utf-8")
            assert ("营业执照" if name == "营业执照" else "安全生产许可证") in text
            # 页面不显示有效期列（时效由 MCP list_qualifications 返回）
            assert "有效期" not in text


def test_wiki_category_kept_after_delete(tmp_path):
    """类别只增不减：某类别 active 资质全部删除后，类别索引页保留（空表说明），
    且不包含已删除资质名称。"""
    s = _seed(tmp_path)
    from docspace.config import settings
    settings.views_dir = str(tmp_path / "views")
    with session_scope() as session:
        refresh_wiki_category_pages(session, s["tid"])
        session.commit()
    # 删除「营业执照」类别全部 active 资质
    with session_scope() as session:
        for q in session.query(Qualification).filter(
                Qualification.category == "营业执照").all():
            q.status = "deleted"
        session.commit()
    with session_scope() as session:
        refresh_wiki_category_pages(session, s["tid"])
        session.commit()
    with session_scope() as session:
        qual = session.query(Department).filter(
            Department.is_qualification.is_(True)).first()
        keep = session.query(Document).filter(
            Document.department_id == qual.id,
            Document.path == "_wiki/资质库/营业执照.md").first()
        assert keep is not None  # 类别页保留（类别只增不减）
        text = _view_path(keep.id).read_text(encoding="utf-8")
        assert "该类别当前无有效资质" in text   # 空类别说明
        assert "营业执照" not in text.splitlines()[0] or text.splitlines()[0].startswith("# 营业执照")
        # 已删资质不出现（表格中无名称）
        assert "| 营业执照 |" not in text
        other = session.query(Document).filter(
            Document.department_id == qual.id,
            Document.path == "_wiki/资质库/许可证.md").first()
        assert other is not None  # 仍有 active 资质的类别索引保留
        assert "安全生产许可证" in _view_path(other.id).read_text(encoding="utf-8")