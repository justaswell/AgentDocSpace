"""存量资产迁移：把矢量图资产（svg/emf/wmf）就地转成 PNG。

背景：2026-09 起资产入库统一转位图（services._rasterize_asset）——矢量图可能携带
脚本，浏览器会当网页执行，通过 /assets/ 签名链接直开就是同源 XSS。为彻底堵住，
/assets/ 现在只服务位图（formats.SERVABLE），矢量资产一律 404。

本脚本把历史遗留的矢量资产转成 PNG（保持原尺寸，index 不变，因此页面绑定关系不变）：
- 转换成功 → 写入 assets/{doc_id}/{index:04d}.png，删除旧矢量对象，更新元数据
- 转换失败 → 删除该资产行与对象（清单决策：转失败就丢弃），并打印清单
幂等：再跑一次不会有可迁移行。

依赖：svg 需要 cairosvg（系统库 libcairo2）或 LibreOffice；emf/wmf 需要 LibreOffice。
两者都缺时全部失败——请在装好依赖的环境（交付镜像）里执行。

用法：
    python -m scripts.rasterize_assets --dry-run    # 只列清单，不改数据
    python -m scripts.rasterize_assets              # 执行迁移
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from docspace import formats  # noqa: E402
from docspace.config import settings  # noqa: E402
from docspace.db import init_engine, session_scope  # noqa: E402
from docspace.models import DocumentAsset  # noqa: E402
from docspace.pipeline import vector  # noqa: E402
from docspace.storage import get_storage  # noqa: E402


def main() -> int:
    dry_run = "--dry-run" in sys.argv[1:]
    init_engine(settings.db_url)
    storage = get_storage()

    print(f"[环境] cairosvg={'可用' if vector.cairosvg_available() else '不可用'} "
          f"LibreOffice={'可用' if vector.soffice_available() else '不可用'}")
    if not vector.cairosvg_available() and not vector.soffice_available():
        print("[错误] 没有任何矢量图转换后端（需 cairosvg+libcairo2 或 LibreOffice），"
              "请在交付镜像 / 装有依赖的环境执行。")
        return 2

    with session_scope() as session:
        rows = (session.query(DocumentAsset)
                .filter(DocumentAsset.format.in_(sorted(formats.VECTOR))).all())
        print(f"[扫描] 待迁移矢量资产 {len(rows)} 个" + ("（dry-run，不写数据）" if dry_run else ""))
        if not rows:
            return 0
        converted = failed = 0
        for a in rows:
            old_key = f"assets/{a.document_id}/{a.index:04d}.{a.format}"
            try:
                data = storage.get(a.tenant_id, old_key)
            except Exception as e:
                print(f"  [跳过] doc={a.document_id} #{a.index} 对象缺失：{e}")
                failed += 1
                continue
            png = vector.to_png(a.format, data)
            if png is None:
                print(f"  [丢弃] doc={a.document_id} #{a.index} {a.format} → 转换失败，删除该资产")
                if not dry_run:
                    storage.delete(a.tenant_id, old_key)
                    session.delete(a)
                failed += 1
                continue
            new_key = f"assets/{a.document_id}/{a.index:04d}.png"
            print(f"  [转换] doc={a.document_id} #{a.index} {a.format} "
                  f"{len(data)}B → png {len(png)}B")
            if not dry_run:
                storage.put(a.tenant_id, new_key, png)
                storage.delete(a.tenant_id, old_key)
                a.format = "png"
                a.mime = "image/png"
                a.size_bytes = len(png)
            converted += 1
        if not dry_run:
            session.commit()
        print(f"[完成] 转换 {converted} 个，丢弃 {failed} 个"
              + ("（dry-run 未落库）" if dry_run else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
