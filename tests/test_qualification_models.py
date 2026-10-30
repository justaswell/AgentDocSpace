"""Task 1: 资质模型与升级。"""
from datetime import date

from docspace.config import settings
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base, Department, Document, Qualification, Tenant
from scripts.upgrade import CURRENT_VERSION, upgrade_engine


def _setup(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        t = Tenant(name="测试客户")
        session.add(t)
        session.flush()
        tid = t.id
        session.commit()
    return tid


def test_upgrade_adds_is_qualification_column_and_table(tmp_path):
    tid = _setup(tmp_path)
    version = upgrade_engine()
    assert version == CURRENT_VERSION
    with session_scope() as session:
        dept = session.query(Department).filter(
            Department.tenant_id == tid, Department.is_qualification.is_(True)).first()
        assert dept is not None and dept.name == "资质库"
        # 补一条 document 供 Qualification 外键引用（sqlite 已强制 FK）
        doc = Document(tenant_id=tid, department_id=dept.id, path="资质.png",
                       original_name="资质.png", format="png",
                       size_bytes=10, status="ready")
        session.add(doc)
        session.flush()
        q = Qualification(tenant_id=tid, department_id=dept.id, source_type="manual",
                          document_id=doc.id, page=1, seq=1, asset_index=1,
                          name="营业执照", category="营业执照",
                          valid_until=date(2027, 12, 31),
                          description="测试描述", details="- 统一社会信用代码: 9123")
        session.add(q)
        session.commit()
    with session_scope() as session:
        q = session.query(Qualification).first()
        assert q.category == "营业执照" and q.valid_until == date(2027, 12, 31)
        assert q.description == "测试描述"
        assert q.details == "- 统一社会信用代码: 9123"


def test_upgrade_idempotent(tmp_path):
    _setup(tmp_path)
    upgrade_engine()
    upgrade_engine()  # 二次执行无副作用
    with session_scope() as session:
        depts = session.query(Department).filter(
            Department.is_qualification.is_(True)).count()
        assert depts == 1
