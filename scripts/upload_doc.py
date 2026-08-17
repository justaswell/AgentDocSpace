"""上传文档到文档空间。用法:
python -m scripts.upload_doc --tenant 演示客户 --dept 技术部 --path 项目/方案.md --file ./方案.md
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from docspace.db import init_engine, session_scope
from docspace.models import Department, Tenant
from docspace.services import ingest_document


def main() -> None:
    parser = argparse.ArgumentParser(description="上传文档到文档空间")
    parser.add_argument("--tenant", required=True, help="租户名称")
    parser.add_argument("--dept", required=True, help="部门空间名称")
    parser.add_argument("--path", required=True, help="部门空间内路径，如 项目/方案.md")
    parser.add_argument("--file", required=True, help="本地文件路径")
    args = parser.parse_args()

    init_engine()
    with session_scope() as session:
        tenant = session.query(Tenant).filter(Tenant.name == args.tenant).first()
        if tenant is None:
            sys.exit(f"租户不存在: {args.tenant}")
        dept = session.query(Department).filter(
            Department.tenant_id == tenant.id, Department.name == args.dept).first()
        if dept is None:
            sys.exit(f"部门不存在: {args.dept}")
        data = Path(args.file).read_bytes()
        doc = ingest_document(session, tenant.id, dept.id, args.path,
                              Path(args.file).name, data)
        print(f"已上传: {args.path} (doc_id={doc.id}, status={doc.status})")


if __name__ == "__main__":
    sys.exit(main())
