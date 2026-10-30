"""管理后台和知识库同步共用的文档删除生命周期；调用方负责提交。"""

import logging

from docspace.models import Document

_logger = logging.getLogger("docspace.qualification")


def delete_document(session, doc: Document, *, strict_storage: bool = False, storage=None) -> None:
    """删除文档全生命周期（R2 批量共用，逻辑与单删一致）：
    对象存储原文件 + 图片资产（对象存储 + 元数据）+ 视图文件 + ReadableView +
    VisionCache + Qualification + 记录行。调用方负责审计与 commit。

    R3 修复：子表（document_assets/readable_views/vision_cache/qualifications）
    用 bulk delete 立即执行——ORM session.delete 的排序对无 relationship 的
    表间顺序不保证，MySQL 下会出现「删 documents 时 assets 残留」的 FK 1451
    （sqlite 不强制 FK 掩盖了该问题，db.py 已为测试强制 PRAGMA foreign_keys=ON）。
    qualifications 表（M8+ 引入）同样有 document_id FK，删除文档时须一并清理。
    """
    from docspace.models import DocumentAsset, Qualification, ReadableView, VisionCache
    from docspace.services import _view_path
    from docspace.storage import get_storage

    storage = storage if storage is not None else get_storage()
    try:
        storage.delete(doc.tenant_id, f"docs/{doc.id}")
    except Exception as e:
        if strict_storage:
            raise
        _logger.warning("[删除] doc=%s 原文存储删除失败: %s", doc.id, e)
    _view_path(doc.id).unlink(missing_ok=True)
    # 图片资产跟随原文档生命周期（M8）：删对象存储文件（先收集后批量删元数据）
    for asset in session.query(DocumentAsset).filter(DocumentAsset.document_id == doc.id).all():
        try:
            storage.delete(doc.tenant_id, f"assets/{doc.id}/{asset.index:04d}.{asset.format}")
        except Exception as e:
            if strict_storage:
                raise
            _logger.warning("[删除] doc=%s asset=%s 存储删除失败: %s", doc.id, asset.index, e)
    session.query(DocumentAsset).filter(DocumentAsset.document_id == doc.id).delete()
    session.query(ReadableView).filter(ReadableView.document_id == doc.id).delete()
    session.query(VisionCache).filter(VisionCache.document_id == doc.id).delete()
    session.query(Qualification).filter(Qualification.document_id == doc.id).delete()
    # M15: collect_tasks has document_id FK, must clean up before deleting doc
    from docspace.models import CollectTask

    session.query(CollectTask).filter(CollectTask.document_id == doc.id).delete()
    session.delete(doc)
