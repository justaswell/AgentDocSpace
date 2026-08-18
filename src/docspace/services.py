import io
from itertools import islice
from pathlib import Path

from sqlalchemy.orm import Session

from docspace.auth import UserContext, can_access
from docspace.config import settings
from docspace.models import Department, Document, DocumentAsset, ReadableView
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


def write_doc(session: Session, user: UserContext, department: str,
              path: str, content: str) -> dict:
    """知识库写回（llmwiki）：向部门 `_wiki/` 目录写入/覆盖 md/txt 文档。

    设计约束（D10）：`path` 必须以 `_wiki/` 开头——知识库写回专用通道，
    部门原始 md/txt 文档物理上不可被覆盖/注入。写回的文档与普通文档同构
    （可 list/read/search/stat、管理后台可见、is_exportable 默认 False）。
    覆盖时 doc_id 不变（引用稳定），视图文件与 ReadableView 重建。
    """
    # ---- 校验（4.2）----
    if not isinstance(path, str) or not path.strip():
        raise ValueError("path 不能为空")
    path = "/".join(p for p in path.strip().split("/") if p)  # 归一化，与 list/read 口径一致
    if any(seg == ".." for seg in path.split("/")):
        raise ValueError("path 不能包含 ..")
    if not path.startswith("_wiki/"):
        raise ValueError("write_doc 仅允许写入 _wiki/ 目录（知识库写回专用通道），部门原始文档不可写")
    if len(path) > 512:
        raise ValueError("path 过长（≤512）")
    fmt = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    if fmt not in TEXT_FORMATS:
        raise ValueError("write_doc 仅支持 md/txt 后缀")
    if not isinstance(content, str) or not content:
        raise ValueError("content 不能为空")
    # ---- 部门可见性（可见即可写，与 _resolve_doc 同口径）----
    dept = None
    for d in _visible_departments(session, user):
        if d.name == department:
            dept = d
            break
    if dept is None:
        raise PermissionError(f"无权访问该目录: {department}")
    # ---- 新建 / 覆盖 ----
    data = content.encode("utf-8")
    doc = session.query(Document).filter(
        Document.department_id == dept.id, Document.path == path).first()
    created = doc is None
    if doc is None:
        # 复用 ingest_document 的文本直通路径（对象存储 + 视图 + ReadableView 分页）
        doc = ingest_document(session, dept.tenant_id, dept.id, path,
                              path.rsplit("/", 1)[-1], data)
    else:
        doc.size_bytes = len(data)
        doc.format = fmt
        session.query(ReadableView).filter(ReadableView.document_id == doc.id).delete()
        session.flush()
        get_storage().put(doc.tenant_id, f"docs/{doc.id}", data)
        _ingest_native_text(session, doc, data)  # 重建视图文件 + ReadableView + status=ready
        session.commit()  # updated_at 由 onupdate 自动刷新
    return {
        "ok": True,
        "path": f"{department}/{path}",
        "document_id": doc.id,
        "created": created,
        "size_bytes": doc.size_bytes,
    }


# ---- M8 原图提取 ----
_IMAGE_FORMATS = {"png", "jpg", "jpeg", "webp"}
MAX_ASSETS = 100          # 单文档提取上限（张），超限截断并标注
MAX_ASSET_BYTES = 50 * 1024 * 1024  # 单文档提取总字节上限
_IMAGE_MIME = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "webp": "image/webp", "gif": "image/gif", "bmp": "image/bmp",
    "tiff": "image/tiff", "svg": "image/svg+xml",
    "emf": "image/emf", "wmf": "image/wmf",  # 矢量图直通存储，展示兼容留待阶段 B
}
_OOXML_MEDIA = {"docx": "word/media/", "pptx": "ppt/media/", "xlsx": "xl/media/"}


def _extract_pdf_images(data: bytes) -> list[tuple[int, str, bytes]]:
    """pdfimages 提取 PDF 内嵌原始图片：JPEG 直通字节（-j，无损），其余转 PNG（-png）。
    返回 [(真实页码, 格式, 字节)]，顺序 = 文档内部顺序（与 `-list` 一致）。"""
    import shutil
    import subprocess
    import tempfile

    if shutil.which("pdfimages") is None:
        raise EnvironmentError("未安装 poppler-utils（pdfimages），无法提取 PDF 内嵌图片")
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        src = tmpdir / "input.pdf"
        src.write_bytes(data)
        listing = subprocess.run(["pdfimages", "-list", str(src)],
                                 capture_output=True, text=True, timeout=120)
        rows: list[tuple[int, str]] = []
        for line in listing.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].isdigit():
                rows.append((int(parts[0]), parts[1]))  # (page, num)
        if not rows:
            return []  # 扫描件无内嵌图 → 空（页图走 pdftoppm describe 兜底）
        subprocess.run(["pdfimages", "-j", "-png", str(src), str(tmpdir / "img")],
                       check=True, capture_output=True, timeout=120)
        outputs = sorted(tmpdir.glob("img-*"))
        # -j -png：JPEG 源直通字节输出 .jpg，其余转 PNG（2026-08-18 实测 md5 一致）；
        # 输出数与 -list 行数不一致（异常 PDF）时显式截断到较小者，避免错位
        if len(outputs) != len(rows):
            n = min(len(outputs), len(rows))
            rows, outputs = rows[:n], outputs[:n]
        return [(page, f.suffix.lstrip(".").lower(), f.read_bytes())
                for (page, _), f in zip(rows, outputs)]


def _extract_ooxml_images(data: bytes, fmt: str) -> list[tuple[int, str, bytes]]:
    """OOXML（docx/pptx/xlsx）解包 media 目录：zipfile 标准库，零新增依赖。
    page = media 文件名自然排序后的出现顺序（1-based，与文档内段落顺序对应）。"""
    import re
    import zipfile

    prefix = _OOXML_MEDIA[fmt]

    def nat_key(name: str) -> list:
        base = name.rsplit("/", 1)[-1].lower()
        return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", base)]

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist()
                 if n.startswith(prefix) and not n.endswith("/")]
        names.sort(key=nat_key)
        images: list[tuple[int, str, bytes]] = []
        for i, n in enumerate(names, 1):
            ext = n.rsplit(".", 1)[-1].lower() if "." in n else ""
            if ext not in _IMAGE_MIME:
                continue  # media 目录非图片资源（音频等）不提取
            images.append((i, ext, z.read(n)))
    return images


def _extract_legacy_images(data: bytes, fmt: str) -> list[tuple[int, str, bytes]]:
    """老格式 doc/ppt/xls：复用 LibreOffice 无头转换 → OOXML 同源解包（含 UserInstallation 坑位）。"""
    from docspace.pipeline import libreoffice

    target = {"doc": "docx", "ppt": "pptx", "xls": "xlsx"}[fmt]
    converted = libreoffice._convert(data, fmt)
    return _extract_ooxml_images(converted, target)


def extract_images(session: Session, user: UserContext, path: str) -> dict:
    """提取文档的全部原始图片资源（原图提取，非 OCR）。

    按格式分发：图片文档直取原文件；PDF 用 pdfimages（JPEG 字节无损）；
    docx/pptx/xlsx 用 zipfile 解包 media；doc/ppt/xls 经 LibreOffice 转换后走同源解包。
    提取物存对象存储 assets/{doc_id}/{index:04d}.{ext}，元数据登记 document_assets。
    单文档上限 MAX_ASSETS 张 / MAX_ASSET_BYTES 字节，超限截断并标注（不丢原文档）。
    重复调用重建（删旧资产 → 重新提取），保证与文档当前内容一致。
    url 字段为多模态回答预留（阶段 B 设计），本期返回 None。
    """
    doc = _resolve_doc(session, user, path)
    raw = get_storage().get(doc.tenant_id, f"docs/{doc.id}")
    fmt = doc.format
    if fmt in _IMAGE_FORMATS:
        candidates: list[tuple[int, str, bytes]] = [(1, fmt, raw)]
    elif fmt == "pdf":
        candidates = _extract_pdf_images(raw)
    elif fmt in _OOXML_MEDIA:
        candidates = _extract_ooxml_images(raw, fmt)
    elif fmt in ("doc", "ppt", "xls"):
        candidates = _extract_legacy_images(raw, fmt)
    else:
        candidates = []
    # 截断限制：张数 + 总字节
    truncated = False
    kept: list[tuple[int, str, bytes]] = []
    total = 0
    for page, f, img in candidates:
        if len(kept) >= MAX_ASSETS or total + len(img) > MAX_ASSET_BYTES:
            truncated = True
            break
        kept.append((page, f, img))
        total += len(img)
    # 重建：删旧资产（元数据行 + 对象存储文件）
    storage = get_storage()
    for old in session.query(DocumentAsset).filter(
            DocumentAsset.document_id == doc.id).all():
        storage.delete(doc.tenant_id, f"assets/{doc.id}/{old.index:04d}.{old.format}")
        session.delete(old)
    session.flush()
    # 写入新资产
    for i, (page, f, img) in enumerate(kept, 1):
        storage.put(doc.tenant_id, f"assets/{doc.id}/{i:04d}.{f}", img)
        session.add(DocumentAsset(
            tenant_id=doc.tenant_id, document_id=doc.id, page=page, index=i,
            format=f, size_bytes=len(img), mime=_IMAGE_MIME.get(f, f"image/{f}")))
    session.commit()
    images = [{"index": i, "page": p, "format": f, "size_bytes": len(img),
               "mime": _IMAGE_MIME.get(f, f"image/{f}"), "url": None}
              for i, (p, f, img) in enumerate(kept, 1)]
    note = None
    if truncated:
        note = f"提取截断：达到上限（{MAX_ASSETS} 张 / {MAX_ASSET_BYTES // (1024 * 1024)}MB），部分图片未提取"
    elif not images:
        note = "该文档未提取到内嵌图片（扫描件 PDF 无内嵌图，页图请用 describe）"
    return {"path": path, "images": images, "truncated": truncated, "note": note}


# ---- M8 资质归集 ----
_QUALIFICATION_FORMATS = _IMAGE_FORMATS | {"pdf", "docx", "pptx", "xlsx", "doc", "ppt", "xls"}


def collect_qualifications(session: Session, user: UserContext,
                           department: str | None = None,
                           path: str | None = None) -> dict:
    """资质归集（M8）：可见部门文档 → 提取图片 → 逐张视觉判断 → 结构化资质清单。

    清单条目：{"name", "org", "valid_until", "document", "asset_index", "sources"}；
    同名称+同机构的资质跨文档合并去重（sources 追加其他来源）。
    关键信息（编号/有效期/机构）来自视觉提炼，非原文——调用方须回读原文核实
    （P5 谨慎规则），清单标注来源文档路径供复核。
    视觉 API 未配置或单张判断失败：跳过该图并计入 note，不阻断整体归集。
    """
    from docspace.vision import judge_qualification

    # 确定文档范围（部门可选；path 限定单文档）
    depts = _visible_departments(session, user)
    if department is not None:
        depts = [d for d in depts if d.name == department]
        if not depts:
            raise PermissionError(f"无权访问该目录: {department}")
    targets: list[tuple[Department, Document]] = []
    for d in depts:
        q = session.query(Document).filter(Document.department_id == d.id)
        if path is not None:
            q = q.filter(Document.path == path)
        for doc in q.all():
            if doc.format in _QUALIFICATION_FORMATS:
                targets.append((d, doc))
    quals: list[dict] = []
    seen: set[tuple[str, str]] = set()
    judged = 0
    skipped = 0
    for dept, doc in targets:
        try:
            r = extract_images(session, user, f"{dept.name}/{doc.path}")
        except Exception:
            skipped += 1  # 单文档提取失败不影响整体归集（对齐"不丢原文档"原则）
            continue
        for img in r["images"]:
            judged += 1
            data = get_storage().get(doc.tenant_id,
                                     f"assets/{doc.id}/{img['index']:04d}.{img['format']}")
            j = judge_qualification(session, doc.tenant_id, doc.id, img["index"],
                                    data, img["mime"])
            if j is None:
                skipped += 1
                continue
            if not j.get("is_qualification"):
                continue
            name = (j.get("name") or "").strip()
            org = (j.get("org") or "").strip()
            source = f"{dept.name}/{doc.path}"
            if not name and not org:
                skipped += 1  # 判定为资质但提炼为空 → 跳过，待人工复核
                continue
            key = (name, org)
            if key not in seen:
                seen.add(key)
                quals.append({
                    "name": name, "org": org,
                    "valid_until": (j.get("valid_until") or "").strip(),
                    "document": source, "asset_index": img["index"],
                    "sources": [source],
                })
            else:
                for q in quals:
                    if (q["name"], q["org"]) == key and source not in q["sources"]:
                        q["sources"].append(source)
                        break
    note = None
    if not quals and judged == 0:
        note = "未提取到可判断的图片（视觉 API 未配置或文档无图片）"
    elif skipped:
        note = f"{skipped} 张图片未能完成视觉判断（视觉 API 未配置/解析失败/提炼为空），已跳过"
    return {
        "qualifications": quals,
        "judged_images": judged,
        "skipped_images": skipped,
        "note": note,
    }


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
