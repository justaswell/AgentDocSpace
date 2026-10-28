import io
import logging
from itertools import islice
from pathlib import Path

from sqlalchemy.orm import Session

_logger = logging.getLogger("docspace.qualification")

from docspace import formats
from docspace.auth import UserContext, can_access
from docspace.config import settings
from docspace.models import Department, Document, DocumentAsset, ReadableView
from docspace.storage import get_storage

# 格式清单统一放 docspace/formats.py（唯一出处）；这里保留旧名以兼容既有引用
TEXT_FORMATS = formats.NATIVE_TEXT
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
    """上传文档。R3 起无阈值判定：图片文档/内嵌图走本地 RapidOCR（免费秒级），
    全自动就绪；深度解析（VLM）为手动按需链路。

    格式白名单（清单 2026-09）：不支持的格式直接抛 ValueError，**不落库、不写对象
    存储**。历史上任意文件都会被收下、写进对象存储并永远停在 pending，用户只看到
    「一直没就绪」而看不到原因。
    """
    fmt = formats.of(path)
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise ValueError(f"文件过大，单文件上限 {settings.max_upload_mb}MB")
    if fmt not in formats.UPLOADABLE:
        raise ValueError(
            f"不支持的格式：{('.' + fmt) if fmt else '（无扩展名）'}；"
            f"支持 {formats.supported_hint()}")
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
    except Exception as e:
        # 解析/写入异常 → failed，原文件保留
        _logger.warning("[入库] doc=%s 解析失败 → failed: %s", doc.id, e, exc_info=True)
        doc.status = "failed"
    session.commit()
    # M17: 移除自动归集——资质归集改为纯手动触发（前端按钮）
    return doc


def _ingest_native_text(session: Session, doc: Document, data: bytes) -> None:
    """txt/md：原生文本直通（M1 行为，视图文件=原始文本，line_count=split 元素数）。"""
    text = data.decode("utf-8", errors="replace")
    lines = text.split("\n")
    # 末尾换行会 split 出一个空元素，去掉它以对齐 _write_view 的「行数=\n 个数」口径。
    # 否则 total_lines 比实际可读行数多 1，read 会在末页边界误报截断（next_offset 越界）。
    if lines and lines[-1] == "":
        lines.pop()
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
    """非文本格式：走归一化管线（M2），来源 extracted；失败保持 pending。

    M10 D3/D4/D7/D8：图片格式文档经 VLM 转述（source_type="vision"）——
    R3 修订：改为本地 RapidOCR（source_type="ocr"，免费秒级，无网络依赖）；
    文档内嵌图（PDF/OOXML/老格式）提取后逐张 OCR，段落拼入所属页末尾，
    同时登记资产（document_assets + 对象存储，一次提取两用）。
    OCR 依赖缺失/识别失败：纯图文档保持 pending；内嵌图段落标注跳过、
    文本仍可读。视觉 API 未配置不影响本链路。
    """
    from docspace.pipeline import extract

    if fmt in _IMAGE_FORMATS:
        result = extract(fmt, data)  # pipeline.image：RapidOCR 本地识别
        if result is None:
            if fmt in formats.NEEDS_RASTER:
                # 矢量文档：转位图失败 → failed（原文件仍保留可下载），
                # 与「OCR 依赖缺失」的 pending 降级区分开
                doc.status = "failed"
                _logger.warning("[入库] doc=%s 矢量图(%s)转位图失败 → failed（原文件已保留）",
                                doc.id, fmt)
                return
            doc.status = "pending"  # OCR 依赖缺失/识别失败 → pending（D8 降级），原文件保留
            return
        _write_view(session, doc, [(p.page, p.text) for p in result.pages],
                    result.source_type, result.confidence)
        # 视图写入成功后才登记资产（图片文档原文件即唯一资产 index=1, page=1）
        _register_assets(session, doc, [(1, fmt, data)])
        doc.status = "ready"
        return
    result = extract(fmt, data)
    if result is None:
        if fmt in formats.NEEDS_RASTER:
            # 矢量文档转位图失败：判 failed（原文件仍在对象存储，可正常下载）——
            # 与「解析器缺失」区分开，否则用户只看到永远 pending 且无从判断原因
            doc.status = "failed"
            _logger.warning("[入库] doc=%s 矢量图(%s)转位图失败 → failed（原文件已保留）",
                            doc.id, fmt)
            return
        doc.status = "pending"  # 格式不受支持或解析失败；原文件保留
        return
    pages = [(p.page, p.text) for p in result.pages]
    pages, images = _merge_embedded_ocr(doc, fmt, data, pages)
    _write_view(session, doc, pages, result.source_type, result.confidence)
    # 视图写入成功后才登记资产（失败不留半套资产；资产登记失败不阻断文档——
    # get_images refresh=true 可随时补）
    if images:
        _register_assets(session, doc, images)
    doc.status = "ready"


def _rasterize_asset(f: str, img: bytes) -> tuple[str, bytes] | None:
    """资产入库前统一处理矢量图：svg/emf/wmf → PNG（原尺寸）。

    为什么必须转：矢量图（尤其 svg）可能携带脚本，浏览器会当网页执行；一旦通过
    /assets/ 签名链接被直接打开就变成同源 XSS。转成位图后浏览器只当图片渲染。
    转换失败返回 None → 调用方丢弃该图（清单 2026-09：转失败就丢弃）。
    """
    if f not in formats.NEEDS_RASTER:
        return f, img
    from docspace.pipeline.vector import to_png

    png = to_png(f, img)
    if png is None:
        return None
    return "png", png


def _register_assets(session: Session, doc: Document,
                     images: list[tuple[int, str, bytes]]) -> None:
    """登记图片资产（M10）：字节写入对象存储 assets/{doc_id}/{index:04d}.{ext} +
    DocumentAsset 元数据。仅登记尚不存在的 index（幂等；extract_images 重建时全量覆盖）。

    矢量图（svg/emf/wmf）在此统一转位图后落库——这是资产入库的唯一收敛点，
    上游 7 个调用点无需各自处理。
    """
    storage = get_storage()
    existing = {a.index for a in session.query(DocumentAsset)
                .filter(DocumentAsset.document_id == doc.id).all()}
    for i, (page, f, img) in enumerate(images, 1):
        if i in existing:
            continue
        prepared = _rasterize_asset(f, img)
        if prepared is None:
            _logger.warning("[资产] doc=%s index=%s 矢量图(%s)转位图失败 → 丢弃该图",
                            doc.id, i, f)
            continue
        f, img = prepared
        storage.put(doc.tenant_id, f"assets/{doc.id}/{i:04d}.{f}", img)
        session.add(DocumentAsset(
            tenant_id=doc.tenant_id, document_id=doc.id, page=page, index=i,
            format=f, size_bytes=len(img), mime=_IMAGE_MIME.get(f, f"image/{f}")))


def _vision_configured() -> bool:
    return bool(settings.vision_api_key and settings.vision_base_url)


def _extract_doc_images(fmt: str, data: bytes) -> list[tuple[int, str, bytes]]:
    """按格式提取内嵌图片（M8 提取器分发，供转述融合与资产登记共用）。"""
    if fmt == "pdf":
        return _extract_pdf_images(data)
    if fmt in _OOXML_MEDIA:
        return _extract_ooxml_images(data, fmt)
    if fmt in ("doc", "ppt", "xls"):
        return _extract_legacy_images(data, fmt)
    return []


def _append_ocr_paragraphs(doc: Document, images: list[tuple[int, str, bytes]],
                           pages: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """内嵌图 OCR 段落拼入所属页末尾（R3 D3/D5），返回新 pages。

    标注「OCR 提取——非原文，关键信息请核对原图」+ 图片索引/格式；
    单图 OCR 失败 → 段落标注「OCR 失败，可用 describe 查看原图」；
    OCR 未识别到文字 → 标注提示走 describe。单图失败不阻断文档（D8）。
    图片列表由调用方在视图写入成功后登记资产。

    OOXML 格式（docx/pptx/xlsx）的图片 page 编号是 media 自然排序序号，
    与文本页编号（mammoth 100 行分页 / pptx slide 序号）是两套独立体系。
    当编号重叠时，图片与文本内容无对应关系，不应拼入同一页。
    此处对 OOXML 格式使用独立编号空间（文本页数 + asset 序号），
    确保 OCR 段落作为独立页追加，不与文本页混合。
    """
    from docspace.ocr import ocr_text

    if not images:
        return pages
    page_text = {p: t for p, t in pages}
    existing_pages = set(page_text.keys())
    # OOXML 格式使用独立编号空间，避免与文本页混合
    # PDF 的 page 编号是真实页码，可以拼入
    is_ooxml = doc.format in _OOXML_MEDIA or doc.format in ("doc", "ppt", "xls")
    text_page_count = max(existing_pages) if existing_pages else 0
    for index, (page, f, img) in enumerate(images, 1):
        ref = f'![图片{index}](#asset-{index} "{f}")'
        try:
            text = ocr_text(img)
        except Exception as e:
            _logger.warning("[OCR段落] doc=%s asset=%s OCR失败: %s", doc.id, index, e, exc_info=True)
            para = f"{ref}\n> OCR 失败，可用 describe 查看原图"
        else:
            if text.strip():
                para = f"{ref}\n> OCR 提取——非原文，关键信息请核对原图\n{text}"
            else:
                para = f"{ref}\n> OCR 未识别到文字，可用 describe 查看原图"
        if is_ooxml:
            # OOXML: 使用独立编号空间（文本页数 + asset 序号），
            # 确保 OCR 段落作为独立页，不与文本页混合
            ocr_page = text_page_count + index
            page_text[ocr_page] = para + "\n"
        else:
            # PDF: page 是真实页码，拼入对应页末尾
            page_text[page] = (page_text.get(page, "")).rstrip("\n") + "\n" + para + "\n"
    # 保持原页顺序；新页追加在末尾（视图行号架构不变：页间连续写入）
    out = [(p, page_text[p]) for p, _ in pages]
    out += [(pg, page_text[pg]) for pg in page_text if pg not in dict(pages)]
    return out


def _merge_embedded_ocr(doc: Document, fmt: str, data: bytes,
                        pages: list[tuple[int, str]]
                        ) -> tuple[list[tuple[int, str]], list[tuple[int, str, bytes]]]:
    """内嵌图 OCR 融合（R3 上传链路）：提取图片 → OCR 段落拼入所属页末尾。

    返回 (新 pages, 提取的图片列表)；提取失败不阻断文本页写入。
    """
    try:
        images = _extract_doc_images(fmt, data)
    except Exception as e:
        _logger.warning("[OCR合并] 图片提取失败，跳过: %s", e, exc_info=True)
        return pages, []  # 提取失败不阻断文本页写入
    if not images:
        return pages, []
    return _append_ocr_paragraphs(doc, images, pages), images


def _append_vlm_paragraphs(session: Session, doc: Document,
                           images: list[tuple[int, str, bytes]],
                           pages: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """内嵌图 VLM 转述段落拼入所属页末尾（M10 D7，深度解析层），返回新 pages。

    单图转述失败或视觉未配置 → 段落标注跳过，不阻断文档文本（D8）。
    VisionCache 命中不重复调用 API（幂等）。
    传递图片所在页的原文文本作为上下文，帮助 VLM 建立图片与文档的关联
    （如产品图/截图/印章等与周围文字的对应关系）。
    """
    from docspace.vision import transcribe_image

    if not images:
        return pages
    page_text = {p: t for p, t in pages}
    existing_pages = set(page_text.keys())
    # OOXML 格式使用独立编号空间（与 _append_ocr_paragraphs 同逻辑）
    is_ooxml = doc.format in _OOXML_MEDIA or doc.format in ("doc", "ppt", "xls")
    text_page_count = max(existing_pages) if existing_pages else 0
    for index, (page, f, img) in enumerate(images, 1):
        ref = f'![图片{index}](#asset-{index} "{f}")'
        context = page_text.get(page, "").strip()
        try:
            text = transcribe_image(session, doc, img,
                                    _IMAGE_MIME.get(f, f"image/{f}"),
                                    page=index, context_text=context)
        except Exception as e:
            _logger.warning("[VLM段落] doc=%s asset=%s VLM转述失败: %s", doc.id, index, e, exc_info=True)
            text = None
        if text is None:
            if _vision_configured():
                para = f"{ref}\n> 转述失败——视觉 API 调用异常，可用 describe/get_images 查看原图"
            else:
                para = f"{ref}\n> 转述跳过——视觉 API 未配置，可用 describe/get_images 查看原图"
        else:
            para = f"{ref}\n> 转述——视觉模型解读，非原文，关键信息请查看原图\n{text}"
        if is_ooxml:
            ocr_page = text_page_count + index
            page_text[ocr_page] = para + "\n"
        else:
            page_text[page] = (page_text.get(page, "")).rstrip("\n") + "\n" + para + "\n"
    # 保持原页顺序；新页追加在末尾（视图行号架构不变：页间连续写入）
    out = [(p, page_text[p]) for p, _ in pages]
    out += [(pg, page_text[pg]) for pg in page_text if pg not in dict(pages)]
    return out


def _merge_embedded_transcriptions(session: Session, doc: Document, fmt: str,
                                   data: bytes,
                                   pages: list[tuple[int, str]]
                                   ) -> tuple[list[tuple[int, str]], list[tuple[int, str, bytes]]]:
    """内嵌图 VLM 转述段落拼入所属页末尾（深度解析链路，R3 保留），
    返回 (新 pages, 提取的图片列表)。提取失败不阻断文本页写入。
    """
    try:
        images = _extract_doc_images(fmt, data)
    except Exception as e:
        _logger.warning("[VLM合并] 图片提取失败，跳过: %s", e, exc_info=True)
        return pages, []  # 提取失败不阻断文本页写入
    if not images:
        return pages, []
    return _append_vlm_paragraphs(session, doc, images, pages), images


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
    if path.startswith("_wiki/资质库/"):
        raise ValueError("资质库索引页为系统生成，禁止覆盖（write_doc）")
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
# 格式清单见 docspace/formats.py（唯一出处）；此处保留旧名以兼容既有引用
_IMAGE_FORMATS = formats.IMAGE_DOC
MAX_ASSETS = 100          # 单文档提取上限（张），超限截断并标注
MAX_ASSET_BYTES = 50 * 1024 * 1024  # 单文档提取总字节上限
_IMAGE_MIME = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "webp": "image/webp", "gif": "image/gif", "bmp": "image/bmp",
    "tiff": "image/tiff", "tif": "image/tiff",
    "svg": "image/svg+xml",
    "emf": "image/emf", "wmf": "image/wmf",
    # 上面三种矢量：本表只用于「判断这个内嵌资源是不是图」（_extract_ooxml_images
    # 靠它过滤 media 目录），**不再用于对外直出**——矢量一律经
    # pipeline/vector.to_png 转成位图后才落资产（见 _rasterize_asset），
    # /assets/ 也只服务位图白名单。
}
_OOXML_MEDIA = {"docx": "word/media/", "pptx": "ppt/media/", "xlsx": "xl/media/"}


# ---- 资源访问通道（M10 D1）：签名 URL ----
def _resolve_doc_by_id(session: Session, user: UserContext, doc_id: int) -> Document:
    """按文档 id 解析 + 可见性校验（asset_url 等场景只有 id 没有路径）。"""
    doc = session.get(Document, doc_id)
    if doc is None:
        raise ValueError(f"文档不存在: id={doc_id}")
    dept_ids = [d.id for d in _visible_departments(session, user)]
    if doc.department_id not in dept_ids:
        raise PermissionError(f"无权访问该文档: id={doc_id}")
    return doc


def sign_asset_url(asset: DocumentAsset, ttl: int = 600) -> str:
    """HMAC 签名资产访问 URL（无权限校验——调用方须先完成可见性校验）。

    签名消息 = f"{path}:{expiry_ts}"，密钥 = DOCSPACE_ADMIN_SECRET；
    URL 形态 /assets/{tenant_id}/{doc_id}/{index:04d}.{ext}?token=..&expires=..。
    短时效（默认 10 分钟），过期后由调用方重新签发（工具/接口幂等）。
    """
    import hashlib
    import hmac
    import time

    path = f"{asset.tenant_id}/{asset.document_id}/{asset.index:04d}.{asset.format}"
    expires = int(time.time()) + ttl
    token = hmac.new(settings.admin_secret.encode("utf-8"),
                     f"{path}:{expires}".encode("utf-8"),
                     hashlib.sha256).hexdigest()
    return (f"{settings.public_base_url.rstrip('/')}/assets/{path}"
            f"?token={token}&expires={expires}")


def verify_asset_token(token: str, path: str, expires: str) -> bool:
    """校验资产访问 token：时效 + 路径匹配（HMAC 恒定时间比较）。"""
    import hashlib
    import hmac
    import time

    try:
        exp = int(expires)
    except (TypeError, ValueError):
        return False
    if exp < int(time.time()):
        return False
    expected = hmac.new(settings.admin_secret.encode("utf-8"),
                        f"{path}:{expires}".encode("utf-8"),
                        hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, token)


def asset_url(session: Session, user: UserContext, doc_id: int, index: int,
              ttl: int = 600) -> str:
    """签发资产访问 URL：可见性校验（_resolve_doc_by_id）+ 资产存在校验 + 签名。

    MCP 侧统一入口（get_images/find_qa 等）；管理后台场景可见性已由 JWT 层
    单独校验（_visible_dept_ids），直接使用 sign_asset_url 即可。
    """
    doc = _resolve_doc_by_id(session, user, doc_id)
    asset = (session.query(DocumentAsset)
             .filter(DocumentAsset.document_id == doc.id,
                     DocumentAsset.index == index).first())
    if asset is None:
        raise ValueError(f"图片资源不存在: doc={doc.id} index={index}")
    return sign_asset_url(asset, ttl)


def list_images(session: Session, user: UserContext, path: str) -> dict:
    """只读资产清单（get_images refresh=false 路径）：不触发重建。

    M10 起上传即登记资产（图片文档 + 内嵌图），因此正常文档直接返回已登记
    清单即可；无资产时返回空 + note 提示（存量 M8 文档可用 refresh=true 提取）。
    """
    doc = _resolve_doc(session, user, path)
    assets = (session.query(DocumentAsset)
              .filter(DocumentAsset.document_id == doc.id)
              .order_by(DocumentAsset.index).all())
    images = [{"index": a.index, "page": a.page, "format": a.format,
               "size_bytes": a.size_bytes, "mime": a.mime,
               "url": sign_asset_url(a)} for a in assets]
    note = None
    if not images:
        note = "该文档无已登记图片资产（M10 前存量文档可 refresh=true 提取）"
    return {"path": path, "images": images, "truncated": False, "note": note}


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


def transcribe_document(session: Session, doc: Document) -> bool:
    """单文档深度解析（R3 语义：VLM 语义层；R2 改动 11 手动解析 + scripts 批量共用）。

    图片格式：VLM 转述原文件 → 重写视图（source_type="vision"）→ ready；失败保持原状态。
    内嵌图格式：重新提取文本页 → OCR 文字层段落（R3，本地秒级）→ VLM 语义层段落
    （VisionCache 命中不重调 API）→ 重写视图 → ready。幂等：VLM 走 VisionCache，
    重复执行不重复烧 API；已有 OCR 段落不重复追加（重新生成同内容）。
    """
    from docspace.vision import transcribe_image

    if doc.format in _IMAGE_FORMATS:
        raw = get_storage().get(doc.tenant_id, f"docs/{doc.id}")
        mime = _IMAGE_MIME.get(doc.format, f"image/{doc.format}")
        vlm_bytes = raw
        if doc.format in formats.NEEDS_RASTER:
            # 矢量文档：VLM 端点不接受 svg，先按原尺寸转位图；转不出保持原状态
            from docspace.pipeline.vector import to_png

            png = to_png(doc.format, raw)
            if png is None:
                _logger.warning("[转述] doc=%s 矢量图转位图失败 → 保持原状态", doc.id)
                return False
            vlm_bytes, mime = png, "image/png"
        try:
            text = transcribe_image(session, doc, vlm_bytes, mime, page=1)
        except Exception as e:
            _logger.warning("[转述] doc=%s 图片VLM转述失败: %s", doc.id, e, exc_info=True)
            return False
        if text is None:
            return False  # 视觉 API 未配置或转述失败 → 保持 pending
        _register_assets(session, doc, [(1, doc.format, raw)])
        session.query(ReadableView).filter(ReadableView.document_id == doc.id).delete()
        _write_view(session, doc, [(1, text)], "vision", 0.5)
        doc.status = "ready"
        return True
    from docspace.pipeline import extract

    raw = get_storage().get(doc.tenant_id, f"docs/{doc.id}")
    result = extract(doc.format, raw)
    if result is None:
        return False
    pages = [(p.page, p.text) for p in result.pages]
    try:
        images = _extract_doc_images(doc.format, raw)
    except Exception as e:
        _logger.warning("[深度解析] doc=%s 图片提取失败，跳过: %s", doc.id, e, exc_info=True)
        images = []  # 提取失败不阻断深度解析（文本页照常写入）
    pages = _append_ocr_paragraphs(doc, images, pages)      # OCR 文字层（本地）
    pages = _append_vlm_paragraphs(session, doc, images, pages)  # VLM 语义层
    session.query(ReadableView).filter(ReadableView.document_id == doc.id).delete()
    _write_view(session, doc, pages, result.source_type, result.confidence)
    if images:
        _register_assets(session, doc, images)
    doc.status = "ready"
    return True


def ocr_document(session: Session, doc: Document) -> bool:
    """单文档补 OCR（R3 改动 5：scripts/ocr_images 核心，幂等）。

    图片格式：RapidOCR 识别原文件 → 重写视图（source_type="ocr"）→ ready；
    失败保持原状态。内嵌图格式：重新提取文本页 + OCR 段落 → 重写视图 → ready。
    OCR 为本地能力（无 API 费用），重复执行无副作用。
    """
    from docspace.pipeline import extract

    raw = get_storage().get(doc.tenant_id, f"docs/{doc.id}")
    result = extract(doc.format, raw)
    if result is None:
        return False  # OCR 依赖缺失/识别失败 → 保持原状态
    pages = [(p.page, p.text) for p in result.pages]
    images: list[tuple[int, str, bytes]] = []
    if doc.format not in _IMAGE_FORMATS:
        try:
            images = _extract_doc_images(doc.format, raw)
        except Exception as e:
            _logger.warning("[OCR补录] doc=%s 图片提取失败，跳过: %s", doc.id, e, exc_info=True)
            images = []
        pages = _append_ocr_paragraphs(doc, images, pages)
    session.query(ReadableView).filter(ReadableView.document_id == doc.id).delete()
    _write_view(session, doc, pages, result.source_type, result.confidence)
    if doc.format in _IMAGE_FORMATS:
        _register_assets(session, doc, [(1, doc.format, raw)])
    elif images:
        _register_assets(session, doc, images)
    doc.status = "ready"
    return True


def extract_images(session: Session, user: UserContext, path: str) -> dict:
    """提取文档的全部原始图片资源（原图提取，非 OCR）。

    按格式分发：图片文档直取原文件；PDF 用 pdfimages（JPEG 字节无损）；
    docx/pptx/xlsx 用 zipfile 解包 media；doc/ppt/xls 经 LibreOffice 转换后走同源解包。
    提取物存对象存储 assets/{doc_id}/{index:04d}.{ext}，元数据登记 document_assets。
    单文档上限 MAX_ASSETS 张 / MAX_ASSET_BYTES 字节，超限截断并标注（不丢原文档）。
    重复调用重建（删旧资产 → 重新提取），保证与文档当前内容一致。
    url 为资源访问通道签发的短时效签名 URL（10 分钟，过期重新调用本函数获取）。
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
        prepared = _rasterize_asset(f, img)   # 矢量图 → PNG（转失败则丢弃该图）
        if prepared is None:
            _logger.warning("[资产] doc=%s 矢量图(%s)转位图失败 → 丢弃该图", doc.id, f)
            continue
        f, img = prepared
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
    session.flush()
    images = []
    for i, (p, f, img) in enumerate(kept, 1):
        asset = (session.query(DocumentAsset)
                 .filter(DocumentAsset.document_id == doc.id,
                         DocumentAsset.index == i).first())
        url = sign_asset_url(asset) if asset is not None else None
        images.append({"index": i, "page": p, "format": f, "size_bytes": len(img),
                       "mime": _IMAGE_MIME.get(f, f"image/{f}"), "url": url})
    session.commit()
    note = None
    if truncated:
        note = f"提取截断：达到上限（{MAX_ASSETS} 张 / {MAX_ASSET_BYTES // (1024 * 1024)}MB），部分图片未提取"
    elif not images:
        note = "该文档未提取到内嵌图片（扫描件 PDF 无内嵌图，页图请用 describe）"
    return {"path": path, "images": images, "truncated": truncated, "note": note}




def _file_entry(doc: Document) -> dict:
    return {
        "doc_id": doc.id,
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
        "doc_id": doc.id,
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
        return {"doc_id": doc.id, "path": path, "status": doc.status, "content": "",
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
        assets = (session.query(DocumentAsset)
                  .filter(DocumentAsset.document_id == doc.id)
                  .order_by(DocumentAsset.index).all())
        return {
            "doc_id": doc.id, "path": path, "page": page,
            "source_type": view.source_type if view else None,
            "confidence": view.confidence if view else None,
            "content": content,
            "images": [{"index": a.index, "page": a.page, "format": a.format,
                        "size_bytes": a.size_bytes,
                        "url": sign_asset_url(a)} for a in assets],
        }
    total_lines = sum(v.line_count for v in views)
    start = offset or 0
    # 实际剩余行数：limit 大于剩余时按剩余读，避免「误报截断」与 next_offset 越界
    # （原实现以用户传入的 limit 作 requested，传大值时会报 truncated 且 next_offset
    #   指向文档外；传小值时又漏判截断，agent 按 next_offset 续读会漏数据）
    remaining = max(total_lines - start, 0)
    requested = remaining if limit is None else min(limit, remaining)
    # 改动 9 安全带：单次返回硬上限（显式传大 limit 同样截断）
    count = min(requested, settings.max_read_lines)
    truncated = count < remaining
    lines = _read_view_lines(view_path, start, count)
    first = views[0]
    assets = (session.query(DocumentAsset)
              .filter(DocumentAsset.document_id == doc.id)
              .order_by(DocumentAsset.index).all())
    result = {
        "doc_id": doc.id, "path": path, "lines": lines, "total_lines": total_lines,
        "source_type": first.source_type, "confidence": first.confidence,
        "images": [{"index": a.index, "page": a.page, "format": a.format,
                    "size_bytes": a.size_bytes,
                    "url": sign_asset_url(a)} for a in assets],
    }
    if truncated:
        # next_offset 仅在截断时返回（完整读取省略）；服务端计算续读起点，agent 免心算
        result["truncated"] = True
        result["note"] = (f"内容较长（共 {total_lines} 行），已截断前 {count} 行，"
                          "请用 offset/limit 分段读取")
        result["next_offset"] = start + count
    return result
