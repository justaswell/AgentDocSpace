from itertools import islice
from pathlib import Path

from sqlalchemy.orm import Session

from docspace.auth import UserContext, can_access
from docspace.config import settings
from docspace.models import Department, Document, ReadableView
from docspace.storage import get_storage

TEXT_FORMATS = {"txt", "md"}
PAGE_LINES = 100


def _view_path(doc_id: int) -> Path:
    """可读视图正文文件路径（实例本地卷，M2 起由 rg 直接扫描）。"""
    return Path(settings.views_dir) / f"doc-{doc_id}.md"


def _read_view_lines(view_path: Path, start_line: int, count: int) -> list[str]:
    """按行范围读取视图文件（惰性迭代，只读需要的行）。"""
    with open(view_path, "r", encoding="utf-8") as f:
        return [line.rstrip("\n") for line in islice(f, start_line, start_line + count)]


def _visible_departments(session: Session, user: UserContext) -> list[Department]:
    if user.role == "vendor":
        return list(session.query(Department).all())
    if user.allowed_department_ids is None:
        return []
    return list(session.query(Department).filter(Department.id.in_(user.allowed_department_ids)).all())


def _resolve_doc(session: Session, user: UserContext, path: str) -> Document:
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2:
        raise ValueError(f"路径无效: {path}（应为 部门名/子目录/.../文件名）")
    dept = None
    for d in _visible_departments(session, user):
        if d.name == parts[0]:
            dept = d
            break
    if dept is None:
        raise PermissionError(f"无权访问该目录: {parts[0]}")
    rel = "/".join(parts[1:])
    doc = session.query(Document).filter(
        Document.department_id == dept.id, Document.path == rel).first()
    if doc is None:
        raise ValueError(f"文档不存在: {path}")
    return doc


def ingest_document(session: Session, tenant_id: int, department_id: int,
                    path: str, original_name: str, data: bytes) -> Document:
    fmt = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    doc = Document(
        tenant_id=tenant_id,
        department_id=department_id,
        path=path,
        original_name=original_name,
        format=fmt,
        size_bytes=len(data),
        status="pending",
    )
    session.add(doc)
    session.flush()
    get_storage().put(tenant_id, f"docs/{doc.id}", data)
    try:
        if fmt in TEXT_FORMATS:
            _ingest_native_text(session, doc, data)
        else:
            _ingest_pipeline_text(session, doc, fmt, data)
    except Exception:
        # 解析/写入异常 → failed，原文件保留
        doc.status = "failed"
    session.commit()
    return doc


def _ingest_native_text(session: Session, doc: Document, data: bytes) -> None:
    """txt/md：原生文本直通（M1 行为，视图文件=原始文本，line_count=split 元素数）。"""
    text = data.decode("utf-8", errors="replace")
    lines = text.split("\n")
    view_path = _view_path(doc.id)
    view_path.parent.mkdir(parents=True, exist_ok=True)
    view_path.write_text(text, encoding="utf-8")
    for i in range(0, len(lines), PAGE_LINES):
        chunk = lines[i:i + PAGE_LINES]
        session.add(ReadableView(
            document_id=doc.id,
            page=i // PAGE_LINES + 1,
            line_start=i,
            line_count=len(chunk),
            source_type="native_text",
            confidence=1.0,
        ))
    doc.status = "ready"


def _ingest_pipeline_text(session: Session, doc: Document, fmt: str, data: bytes) -> None:
    """非文本格式：走归一化管线（M2），来源 extracted；失败保持 pending。"""
    from docspace.pipeline import extract

    result = extract(fmt, data)
    if result is None:
        doc.status = "pending"  # 格式不受支持或解析失败；原文件保留
        return
    pages = [(p.page, p.text) for p in result.pages]
    _write_view(session, doc, pages, result.source_type, result.confidence)
    doc.status = "ready"


def _write_view(session: Session, doc: Document, pages: list[tuple[int, str]],
                source_type: str, confidence: float | None) -> None:
    """把页列表写入视图文件并登记 ReadableView 行范围（pipeline 路径）。

    页间连续写入（保证文件行号 == 内容行号，offset/limit 语义与 rg 反查不变），
    每页文本末尾补换行；line_count 用文件真实行数（\n 计数）。"""
    view_path = _view_path(doc.id)
    view_path.parent.mkdir(parents=True, exist_ok=True)
    line_no = 0
    with open(view_path, "w", encoding="utf-8") as f:
        for page_no, text in pages:
            if not text.endswith("\n"):
                text = text + "\n"
            f.write(text)
            count = text.count("\n")
            session.add(ReadableView(
                document_id=doc.id,
                page=page_no,
                line_start=line_no,
                line_count=count,
                source_type=source_type,
                confidence=confidence,
            ))
            line_no += count


def _file_entry(doc: Document) -> dict:
    return {
        "name": doc.path.split("/")[-1],
        "format": doc.format,
        "size_bytes": doc.size_bytes,
        "status": doc.status,
        "updated_at": doc.updated_at.isoformat(),
    }


def list_docs(session: Session, user: UserContext, path: str = "") -> dict:
    if not path:
        return {
            "path": "",
            "directories": sorted(d.name for d in _visible_departments(session, user)),
            "files": [],
        }
    parts = [p for p in path.split("/") if p]
    dept = None
    for d in _visible_departments(session, user):
        if d.name == parts[0]:
            dept = d
            break
    if dept is None:
        raise PermissionError(f"无权访问该目录: {parts[0]}")
    rel = "/".join(parts[1:])
    docs = session.query(Document).filter(Document.department_id == dept.id).all()
    prefix = rel + "/" if rel else ""
    dirs: set[str] = set()
    files: list[dict] = []
    for doc in docs:
        p = doc.path
        if prefix:
            if not p.startswith(prefix):
                continue  # 不在该子目录下的文档（如同部门的顶层其他文件）
            rest = p[len(prefix):]
        else:
            rest = p
        if not rest:
            continue
        head = rest.split("/")[0]
        if "/" in rest:
            dirs.add(head)
        else:
            files.append(_file_entry(doc))
    return {"path": path, "directories": sorted(dirs), "files": files}


def stat_doc(session: Session, user: UserContext, path: str) -> dict:
    doc = _resolve_doc(session, user, path)
    views = session.query(ReadableView).filter(ReadableView.document_id == doc.id).all()
    first = views[0] if views else None
    return {
        "path": path,
        "original_name": doc.original_name,
        "format": doc.format,
        "size_bytes": doc.size_bytes,
        "status": doc.status,
        "pages": len(views),
        "source_type": first.source_type if first else None,
        "confidence": first.confidence if first else None,
        "updated_at": doc.updated_at.isoformat(),
    }


def read_doc(session: Session, user: UserContext, path: str,
             page: int | None = None, offset: int | None = None,
             limit: int | None = None) -> dict:
    doc = _resolve_doc(session, user, path)
    views = (session.query(ReadableView)
             .filter(ReadableView.document_id == doc.id)
             .order_by(ReadableView.page, ReadableView.line_start).all())
    if not views:
        return {"path": path, "status": doc.status, "content": "",
                "source_type": None, "confidence": None,
                "note": "文档尚未完成内容提取（该格式在 M2 归一化管线中支持）"}
    view_path = _view_path(doc.id)
    if not view_path.exists():
        raise ValueError(f"可读视图文件缺失，请重新上传: {path}")
    if page is None and offset is None and limit is None:
        page = 1
    if page is not None:
        view = next((v for v in views if v.page == page), None)
        content = ""
        if view is not None:
            content = "\n".join(_read_view_lines(view_path, view.line_start, view.line_count))
        return {
            "path": path, "page": page,
            "source_type": view.source_type if view else None,
            "confidence": view.confidence if view else None,
            "content": content,
        }
    total_lines = sum(v.line_count for v in views)
    start = offset or 0
    count = total_lines - start if limit is None else limit
    lines = _read_view_lines(view_path, start, count)
    first = views[0]
    return {
        "path": path, "lines": lines, "total_lines": total_lines,
        "source_type": first.source_type, "confidence": first.confidence,
    }
