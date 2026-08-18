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
