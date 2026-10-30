"""用户管理接口契约；密码字段不参与对象日志或响应。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class CreateDepartmentAdministrator(Input):
    username: str = Field(min_length=1, max_length=128)
    role: Literal["dept_admin"] = "dept_admin"
    password: SecretStr = Field(min_length=10, max_length=256)
    department_ids: list[int] = Field(min_length=1, max_length=100)
    generate_key: bool = False


class PatchManagedUser(Input):
    username: str | None = Field(default=None, min_length=1, max_length=128)
    role: Literal["admin", "dept_admin", "user"] | None = None
    status: Literal["active", "disabled"] | None = None
    department_ids: list[int] | None = Field(default=None, max_length=100)
    password: SecretStr | None = Field(default=None, min_length=10, max_length=256)


class ChangeAdministratorPassword(Input):
    old_password: SecretStr = Field(min_length=1, max_length=256)
    new_password: SecretStr = Field(min_length=10, max_length=256)


class ManagedUserIdentity(BaseModel):
    id: int
    username: str
    role: str


class CreatedAdministrator(BaseModel):
    user: ManagedUserIdentity
    key: str | None = None


class UpdatedUser(ManagedUserIdentity):
    status: str


class Success(BaseModel):
    ok: bool = True


class SyncKey(BaseModel):
    key: str
