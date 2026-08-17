import io
from abc import ABC, abstractmethod
from pathlib import Path

from docspace.config import settings


class ObjectStorage(ABC):
    @abstractmethod
    def put(self, tenant_id: int, key: str, data: bytes) -> None: ...

    @abstractmethod
    def get(self, tenant_id: int, key: str) -> bytes: ...

    @abstractmethod
    def delete(self, tenant_id: int, key: str) -> None: ...


class LocalStorage(ObjectStorage):
    """本地目录实现：开发与测试用，目录结构 base/t{tenant_id}/key。"""

    def __init__(self, base_dir: str | Path):
        self.base_dir = Path(base_dir)

    def _path(self, tenant_id: int, key: str) -> Path:
        p = self.base_dir / f"t{tenant_id}" / key
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def put(self, tenant_id: int, key: str, data: bytes) -> None:
        self._path(tenant_id, key).write_bytes(data)

    def get(self, tenant_id: int, key: str) -> bytes:
        return self._path(tenant_id, key).read_bytes()

    def delete(self, tenant_id: int, key: str) -> None:
        self._path(tenant_id, key).unlink(missing_ok=True)


class MinioStorage(ObjectStorage):
    """MinIO 实现：每租户独立 bucket docspace-t{tenant_id}。"""

    def __init__(self, endpoint: str, access_key: str, secret_key: str, secure: bool = False):
        from minio import Minio
        self.client = Minio(endpoint, access_key=access_key, secret_key=secret_key, secure=secure)

    def _bucket(self, tenant_id: int) -> str:
        return f"docspace-t{tenant_id}"

    def _ensure_bucket(self, bucket: str) -> None:
        if not self.client.bucket_exists(bucket):
            self.client.make_bucket(bucket)

    def put(self, tenant_id: int, key: str, data: bytes) -> None:
        bucket = self._bucket(tenant_id)
        self._ensure_bucket(bucket)
        self.client.put_object(bucket, key, io.BytesIO(data), len(data))

    def get(self, tenant_id: int, key: str) -> bytes:
        resp = self.client.get_object(self._bucket(tenant_id), key)
        try:
            return resp.read()
        finally:
            resp.close()
            resp.release_conn()

    def delete(self, tenant_id: int, key: str) -> None:
        self.client.remove_object(self._bucket(tenant_id), key)


def get_storage() -> ObjectStorage:
    if settings.use_local_storage:
        return LocalStorage(settings.local_storage_dir)
    return MinioStorage(
        settings.minio_endpoint,
        settings.minio_access_key,
        settings.minio_secret_key,
        settings.minio_secure,
    )
