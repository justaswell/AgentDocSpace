import pytest

from docspace.storage import LocalStorage


def test_local_storage_roundtrip(tmp_path):
    storage = LocalStorage(tmp_path / "store")
    storage.put(1, "docs/1", b"hello world")
    assert storage.get(1, "docs/1") == b"hello world"
    storage.delete(1, "docs/1")
    with pytest.raises(FileNotFoundError):
        storage.get(1, "docs/1")


def test_local_storage_tenant_isolation(tmp_path):
    storage = LocalStorage(tmp_path / "store")
    storage.put(1, "docs/1", b"tenant-1-data")
    storage.put(2, "docs/1", b"tenant-2-data")
    assert storage.get(1, "docs/1") == b"tenant-1-data"
    assert storage.get(2, "docs/1") == b"tenant-2-data"
