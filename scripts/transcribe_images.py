"""存量补转述（M10 D6）：扫描待转述文档并批量 VLM 转述，幂等。

处理两类文档：
1. pending 的图片格式文档（png/jpg/jpeg/webp/gif/bmp/tiff）：上传时转述失败或
   视觉 API 未配置 → 补转述，成功则写视图（source_type="vision"）并置 ready
2. 含内嵌图但视图无转述段落的文档（document_assets 有记录）→ 重新组装视图
   （文本页 + 转述段落拼入所属页末尾，复用上传链路 _merge_embedded_transcriptions）

转述走同一链路（固定 prompt + VisionCache 命中）：只对未转述的调用 API，
重复执行无副作用（缓存命中 + 视图重写幂等）。视觉未配置时全部失败并打印列表，
不自动烧 API（用户拍板：存量靠显式命令）。

R2 起核心转述逻辑已上移 src/docspace/services.transcribe_document（管理后台
手动解析接口共用），本脚本只保留扫描/跳过判定与进度打印。

用法: python -m scripts.transcribe_images [--tenant <租户id>] [--doc <文档id> ...]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from docspace.config import settings  # noqa: E402
from docspace.db import init_engine, session_scope  # noqa: E402
from docspace.models import Document  # noqa: E402
from docspace.services import _IMAGE_FORMATS, _view_path, transcribe_document  # noqa: E402


def _view_has_transcription(view_path: Path) -> bool:
    if not view_path.exists():
        return False
    return "转述" in view_path.read_text(encoding="utf-8")


def main() -> int:
    tenant_filter = None
    doc_filter: list[int] = []
    args = sys.argv[1:]
    while args:
        if args[0] == "--tenant" and len(args) >= 2:
            tenant_filter = int(args[1])
            args = args[2:]
        elif args[0] == "--doc" and len(args) >= 2:
            doc_filter.append(int(args[1]))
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
        docs = q.all()
        for doc in docs:
            view_path = _view_path(doc.id)
            if doc.format in _IMAGE_FORMATS:
                if doc.status == "ready":
                    skipped += 1
                    continue
                ok = transcribe_document(session, doc)
            else:
                # 非图片文档：仅处理支持内嵌图的格式，且视图尚无转述段落。
                # 不看 document_assets——存量文档（M10 前上传）可能既无资产也无
                # 转述，恰是需要提取 + 转述的对象（提取在 transcribe_document
                # 内部完成，转述走 VisionCache 幂等）。
                if doc.format not in ("pdf", "docx", "pptx", "xlsx", "doc", "ppt", "xls"):
                    skipped += 1
                    continue
                if _view_has_transcription(view_path):
                    skipped += 1
                    continue
                ok = transcribe_document(session, doc)
            if ok:
                done += 1
                print(f"转述完成: doc {doc.id} {doc.path} ({doc.format})")
            else:
                failed.append(f"doc {doc.id} {doc.path} ({doc.format})")
                print(f"转述失败: doc {doc.id} {doc.path} ({doc.format})")
            session.commit()  # 每文档独立事务，失败不影响已完成
        print(f"\n完成 {done} 个，跳过 {skipped} 个，失败 {len(failed)} 个")
        for f in failed:
            print(f"  - {f}")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
