import pytest

from docspace.config import settings


@pytest.fixture(autouse=True)
def use_local_storage(tmp_path):
    """所有测试强制使用本地文件存储与视图目录，避免连接真实 MinIO。"""
    settings.use_local_storage = True
    settings.local_storage_dir = str(tmp_path / "storage")
    settings.views_dir = str(tmp_path / "views")
    # M10：默认禁用视觉 API（本机 .env 可能配了真实 key，测试必须可复现）——
    # 需要视觉的用例自行 mock（monkeypatch httpx.post + 设置 key/base_url）
    settings.vision_api_key = ""
    settings.vision_base_url = ""
    yield


@pytest.fixture(autouse=True)
def ocr_unavailable(monkeypatch):
    """R3：CI/沙箱无 libgomp 与模型——默认让 OCR 走「依赖缺失」降级
    （文档 pending / 段落标注失败），与视觉未配置同构；需要 OCR 成功的
    用例自行 monkeypatch `docspace.ocr.ocr_text`（T12 等已显式 mock）。"""
    import docspace.ocr as ocr_mod

    def _raise(image_bytes: bytes) -> str:
        raise RuntimeError("mock: RapidOCR 不可用（测试环境无 libgomp/模型）")

    monkeypatch.setattr(ocr_mod, "ocr_text", _raise)
    yield


@pytest.fixture(autouse=True)
def no_qual_worker(monkeypatch):
    """R4：测试环境禁用资质后台 worker（M15: DB 持久化后无需清空队列）。

    原因：ingest_document 会往 DB 写 pending 的 CollectTask；若某用例跑 lifespan
    会启动真实 daemon 线程消费任务——消费时用「当前测试的 sqlite」执行
    sync_qualifications（doc_id 撞号即误写其他库），污染后续用例。
    后台归集行为由用例直接调 sync_qualifications 覆盖。
    """
    import docspace.qualifications as qual_mod

    monkeypatch.setattr(qual_mod, "start_qual_worker", lambda: None)
    yield
