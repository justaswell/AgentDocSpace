"""资质库域逻辑：判断链路（LLM 主链路 + VLM 兜底）、归集同步、后台队列、wiki 索引。

依赖方向：qualifications → vision/services/models（单向）；services 不依赖本模块。
"""
from docspace.models import Department, Document, DocumentAsset


QUAL_CATEGORIES = ("营业执照", "许可证", "认证证书", "其他")


def _page_judge_image(session, doc: Document, page: int) -> tuple[bytes, str] | None:
    """判断用图片字节：优先该页 DocumentAsset 原图；无资产则 pdftoppm 渲染页图（扫描 PDF）。"""
    from docspace.storage import get_storage

    asset = (session.query(DocumentAsset)
             .filter(DocumentAsset.document_id == doc.id,
                     DocumentAsset.page == page).first())
    if asset is not None:
        return (get_storage().get(doc.tenant_id,
                                  f"assets/{doc.id}/{asset.index:04d}.{asset.format}"),
                asset.mime)
    from docspace.vision import _page_image_bytes
    try:
        return _page_image_bytes(doc, page)  # 图片文档直读 / PDF pdftoppm
    except Exception:
        return None


def judge_page(session, doc: Document, page: int, text: str) -> list[dict]:
    """单页资质判断：OCR 文字 → 文本 LLM；文字为空/LLM 异常/结果全空或含低置信
    → VLM 兜底看图（结果整体替换）。返回条目数组（已过滤 is_qualification=True）。"""
    from docspace.vision import judge_qualification, judge_qualification_text

    entries: list[dict] = []
    llm_failed = False
    if text.strip():
        try:
            entries = judge_qualification_text(session, doc.tenant_id, doc.id, page, text)
        except Exception:
            llm_failed = True
    if not text.strip() or llm_failed or not entries or \
            any(e.get("confidence") == "low" for e in entries):
        img = _page_judge_image(session, doc, page)
        if img is not None:
            try:
                entries = judge_qualification(session, doc.tenant_id, doc.id,
                                              page, img[0], img[1])
            except Exception:
                entries = []
    return entries


def parse_image_qualification(image_bytes: bytes, mime: str) -> dict:
    """手动上传预填：OCR → LLM 判断；OCR 无文字/结果空 → VLM 兜底。取首条，无则空 dict。"""
    from docspace.ocr import ocr_text
    from docspace.vision import judge_qualification, judge_qualification_text

    text = ""
    try:
        text = ocr_text(image_bytes) or ""
    except Exception:
        text = ""
    entries: list[dict] = []
    if text.strip():
        try:
            entries = judge_qualification_text(None, 0, 0, 0, text)
        except Exception:
            entries = []
    if not entries:
        try:
            entries = judge_qualification(None, 0, 0, 0, image_bytes, mime)
        except Exception:
            entries = []
    if not entries:
        return {}
    e = entries[0]
    return {"name": e.get("name", ""), "category": e.get("category", ""),
            "domain": e.get("domain", ""), "org": e.get("org", ""),
            "valid_until": e.get("valid_until", "")}
