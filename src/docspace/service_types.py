"""业务服务依赖的最小接口；会话生命周期由组合根提供。"""

from contextlib import AbstractContextManager
from typing import Protocol

from sqlalchemy.orm import Session


class SessionFactory(Protocol):
    def __call__(self) -> AbstractContextManager[Session]: ...
