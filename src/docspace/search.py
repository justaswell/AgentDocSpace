import subprocess
from pathlib import Path

from sqlalchemy.orm import Session

from docspace.auth import UserContext
from docspace.config import settings
from docspace.models import Document, ReadableView
from docspace.services import _read_view_lines, _visible_departments


def _visible_docs(session: Session, user: UserContext, dept: str | None = None,
                  path: str | None = None) -> list[Document]:
    """用户可见文档列表；dept 限部门名，path 限部门内相对路径（含子目录）。"""
    depts = _visible_departments(session, user)
    if dept is not None:
        depts = [d for d in depts if d.name == dept]
        if not depts:
            return []
    dept_ids = [d.id for d in depts]
    docs = session.query(Document).filter(Document.department_id.in_(dept_ids)).all()
    if path:
        rel = "/".join(p for p in path.split("/") if p)
        docs = [d for d in docs if d.path == rel or d.path.startswith(rel + "/")]
    return docs


def _page_for_line(views: list[ReadableView], line: int) -> ReadableView | None:
    """二分查找：命中行所属页（views 按 line_start 有序）。"""
    lo, hi = 0, len(views)
    while lo < hi:
        mid = (lo + hi) // 2
        v = views[mid]
        if line < v.line_start:
            hi = mid
        elif line >= v.line_start + v.line_count:
            lo = mid + 1
        else:
            return v
    return None


def search_docs(session: Session, user: UserContext, query: str, regex: bool = False,
                dept: str | None = None, path: str | None = None,
                context: int = 2) -> dict:
    """全文搜索：rg 字面（-F）或正则（-e）流扫可见视图文件，返回命中 + 上下文 + 页码。"""
    docs = _visible_docs(session, user, dept=dept, path=path)
    files: list[Path] = []
    for d in docs:
        p = Path(settings.views_dir) / f"doc-{d.id}.md"
        if p.exists():
            files.append(p)
    if not files:
        return {"query": query, "regex": regex, "matches": []}
    cmd = ["rg", "-n", "--no-heading", "--with-filename",
           "-F" if not regex else "-e", query, "--"]
    cmd += [str(f) for f in files]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode not in (0, 1):  # 1 = 无命中
        raise RuntimeError(f"rg 执行失败: {proc.stderr[:200]}")
    doc_by_id = {d.id: d for d in docs}
    dept_by_id = {d.id: d.name for d in _visible_departments(session, user)}
    views_by_doc: dict[int, list[ReadableView]] = {}
    matches = []
    for hit in proc.stdout.splitlines():
        # 输出格式: 文件:行号:内容（行号为 1-based）
        file_part, _, rest = hit.partition(":")
        line_str, _, text = rest.partition(":")
        try:
            doc_id = int(Path(file_part).stem.split("-")[1])
            line_no = int(line_str)
        except (ValueError, IndexError):
            continue
        doc = doc_by_id.get(doc_id)
        if doc is None:
            continue
        views = views_by_doc.get(doc_id)
        if views is None:
            views = (session.query(ReadableView)
                     .filter(ReadableView.document_id == doc_id)
                     .order_by(ReadableView.page).all())
            views_by_doc[doc_id] = views
        zero_based = line_no - 1  # rg 1-based → 视图文件 0-based 行号
        view = _page_for_line(views, zero_based)
        ctx_lines = (_read_view_lines(Path(file_part), max(0, zero_based - context), context)
                     if context else [])
        matches.append({
            "path": f"{dept_by_id.get(doc.department_id, '?')}/{doc.path}",
            "line": line_no,  # 1-based，用户/agent 友好
            "page": view.page if view else None,
            "source_type": view.source_type if view else None,
            "confidence": view.confidence if view else None,
            "text": text,
            "context": ctx_lines,
        })
    # 改动 9 安全带：命中硬上限（超限按路径排序保留前 N 条 + total + note）
    total = len(matches)
    if total > settings.max_search_results:
        matches.sort(key=lambda m: m["path"])
        matches = matches[:settings.max_search_results]
        return {"query": query, "regex": regex, "matches": matches,
                "total": total,
                "note": f"命中过多（共 {total} 条），已返回前 {settings.max_search_results} 条，"
                        "请缩小关键词或加 dept/path 限定"}
    return {"query": query, "regex": regex, "matches": matches}
