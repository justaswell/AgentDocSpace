"""与 HTTP、数据库实现无关的可信调用上下文。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ManagementActor:
    user_id: int
    tenant_id: int
    role: str


@dataclass(frozen=True)
class SyncScope:
    tenant_id: int
    user_id: int
    allowed_department_ids: frozenset[int]
