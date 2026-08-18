"""存量补 OCR（R3 改动 5）：扫描待 OCR 文档并批量本地识别，幂等。

处理两类文档：
1. 非 ready 的图片格式文档（png/jpg/jpeg/webp/gif/bmp/tiff）：上传时 OCR 依赖
   缺失/识别失败 → 补 OCR，成功则写视图（source_type="ocr"）并置 ready
2. 含内嵌图但视图无 OCR 段落的 ready 文档 → 重新组装视图（文本页 + OCR 段落
   拼入所属页末尾，复用上传链路 _merge_embedded_ocr）

OCR 为本地能力（无 API 费用、无网络依赖）；依赖缺失时全部失败并打印列表。
幂等：视图已有 OCR 段落跳过；重复执行无副作用。

用法: python -m scripts.ocr_images [--tenant <租户id>] [--doc <文档id> ...]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from docspace.db import init_engine, session_scope  # noqa: E402
from docspace.models import Document  # noqa: E402
from docspace.services import _IMAGE_FORMATS, _view_path, ocr_document  # noqa: E402


def _view_has_ocr(view_path: Path) -> bool:
    """视图是否已含 OCR 段落（段落标注固定串「OCR 提取/OCR 失败/OCR 未识别」）。"""
    if not view_path.exists():
        return False
    text = view_path.read_text(encoding="utf-8")
    return ("OCR 提取" in text) or ("OCR 失败" in text) or ("OCR 未识别" in text)


def main() -> int:
    tenant_filter = None
    doc_filter: list[int] = []
    dept_filter: str | None = None
    args = sys.argv[1:]
    while args:
        if args[0] == "--tenant" and len(args) >= 2:
            tenant_filter = int(args[1])
            args = args[2:]
        elif args[0] == "--doc":
            # 支持多个 id：--doc 145 146 147（直到下一个 -- 参数）
            args = args[1:]
            while args and not args[0].startswith("--"):
                doc_filter.append(int(args[0]))
                args = args[1:]
        elif args[0] == "--dept" and len(args) >= 2:
            dept_filter = args[1]
            args = args[2:]
        else:
            args = args[1:]
    # 引擎已初始化（测试注入 sqlite）则复用，否则按默认配置初始化
    try:
        from docspace.db import get_engine
        get_engine()
    except AssertionError:
        init_engine()
    done = skipped = 0
    failed: list[str] = []
    with session_scope() as session:
        q = session.query(Document)
        if tenant_filter is not None:
            q = q.filter(Document.tenant_id == tenant_filter)
        if doc_filter:
            q = q.filter(Document.id.in_(doc_filter))
        if dept_filter:
            from docspace.models import Department
            dep = session.query(Department).filter(
                Department.name == dept_filter).first()
            if dep is None:
                print(f"部门不存在: {dept_filter}")
                return 1
            q = q.filter(Document.department_id == dep.id)
        docs = q.all()
        for doc in docs:
            view_path = _view_path(doc.id)
            if doc.format in _IMAGE_FORMATS:
                if doc.status == "ready":
                    skipped += 1
                    continue
                ok = ocr_document(session, doc)
            else:
                # 非图片文档：仅处理支持内嵌图的格式，且视图尚无 OCR 段落。
                # 不看 document_assets——存量文档（R3 前上传）可能既无资产也无
                # OCR 段落，恰是需要提取 + OCR 的对象（提取在 ocr_document
                # 内部完成，OCR 段落标注幂等）。
                if doc.format not in ("pdf", "docx", "pptx", "xlsx", "doc", "ppt", "xls"):
                    skipped += 1
                    continue
                if _view_has_ocr(view_path):
                    skipped += 1
                    continue
                ok = ocr_document(session, doc)
            if ok:
                done += 1
                print(f"OCR 完成: doc {doc.id} {doc.path} ({doc.format})")
            else:
                failed.append(f"doc {doc.id} {doc.path} ({doc.format})")
                print(f"OCR 失败: doc {doc.id} {doc.path} ({doc.format})")
            session.commit()  # 每文档独立事务，失败不影响已完成
        print(f"\n完成 {done} 个，跳过 {skipped} 个，失败 {len(failed)} 个")
        for f in failed:
            print(f"  - {f}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
