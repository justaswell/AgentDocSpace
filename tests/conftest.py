import pytest

from docspace.config import settings


@pytest.fixture(autouse=True)
def use_local_storage(tmp_path):
    """所有测试强制使用本地文件存储与视图目录，避免连接真实 MinIO。"""
    settings.use_local_storage = True
    settings.local_storage_dir = str(tmp_path / "storage")
    settings.views_dir = str(tmp_path / "views")
    yield
