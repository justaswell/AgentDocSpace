"""用户开户及管理员密码业务。HTTP 不持有业务规则，调用方负责组合依赖。"""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from docspace.admin_auth import hash_password, password_strength_error, verify_password
from docspace.audit import log
from docspace.contexts import ManagementActor
from docspace.credentials import issue_user_key
from docspace.department_permissions import managed_department_ids
from docspace.management_schemas import CreateDepartmentAdministrator, PatchManagedUser
from docspace.models import AccountSession, Department, User, UserDepartment
from docspace.service_types import SessionFactory
from docspace.sync_credentials import SyncCredentialService, get_sync_credential_service


class ManagementError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message


class UserManagementService:
    def __init__(self, session_factory: SessionFactory, credentials: SyncCredentialService):
        self.sessions = session_factory
        self.credentials = credentials

    @staticmethod
    def check_actor(session: Session, actor: ManagementActor) -> None:
        user = session.get(User, actor.user_id)
        if (
            user is None
            or user.is_deleted
            or user.status != "active"
            or user.role != actor.role
            or user.tenant_id != actor.tenant_id
            or actor.role not in ("admin", "dept_admin")
        ):
            raise ManagementError(403, "无权管理当前企业账户")

    def visible_user(self, session: Session, actor: ManagementActor, uid: int) -> User:
        self.check_actor(session, actor)
        user = session.scalar(
            select(User)
            .where(User.id == uid, User.tenant_id == actor.tenant_id, User.is_deleted.is_(False))
            .with_for_update()
        )
        if user is None:
            raise ManagementError(404, "用户不存在")
        if uid == actor.user_id:
            raise ManagementError(400, "不能操作自己的账号，请使用个人密码修改入口")
        if actor.role == "dept_admin":
            allowed = managed_department_ids(session, actor.tenant_id, actor.user_id, actor.role)
            departments = set(
                session.scalars(
                    select(UserDepartment.department_id).where(UserDepartment.user_id == uid)
                )
            )
            if user.role != "user" or not departments.intersection(allowed):
                raise ManagementError(403, "只能管理自己部门的普通用户")
        return user

    @staticmethod
    def validate_departments(session: Session, actor: ManagementActor, ids: list[int]) -> list[int]:
        wanted = set(ids)
        if not wanted or any(isinstance(value, bool) or value <= 0 for value in ids):
            raise ManagementError(400, "须至少选择一个有效部门")
        existing = set(
            session.scalars(
                select(Department.id)
                .with_for_update()
                .where(
                    Department.tenant_id == actor.tenant_id,
                    Department.is_shared.is_(False),
                    Department.is_qualification.is_(False),
                    Department.id.in_(wanted),
                )
            )
        )
        if wanted != existing:
            raise ManagementError(400, "部门不存在或不能作为所属部门")
        if not wanted <= managed_department_ids(
            session, actor.tenant_id, actor.user_id, actor.role
        ):
            raise ManagementError(403, "含无权管理的部门")
        return sorted(wanted)

    def create_department_administrator(
        self, actor: ManagementActor, body: CreateDepartmentAdministrator
    ) -> dict:
        if actor.role != "admin":
            raise ManagementError(403, "仅超管可创建部门管理员，普通用户须自行申请")
        name = body.username.strip()
        if not name:
            raise ManagementError(400, "用户名不能为空")
        password = body.password.get_secret_value()
        self.validate_password(password)
        try:
            with self.sessions() as session:
                self.check_actor(session, actor)
                departments = self.validate_departments(session, actor, body.department_ids)
                if session.scalar(select(User.id).where(User.username == name)):
                    raise ManagementError(409, "用户名已存在")
                user = User(
                    tenant_id=actor.tenant_id,
                    username=name,
                    role="dept_admin",
                    password_hash=hash_password(password),
                    status="active",
                )
                session.add(user)
                session.flush()
                session.add_all(
                    UserDepartment(user_id=user.id, department_id=did) for did in departments
                )
                self.credentials.ensure(session, user)
                key = issue_user_key(session, user) if body.generate_key else None
                log(
                    session,
                    actor.tenant_id,
                    actor.user_id,
                    "department_admin_create",
                    "user",
                    user.id,
                )
                session.commit()
                return {
                    "user": {"id": user.id, "username": user.username, "role": user.role},
                    "key": key,
                }
        except IntegrityError:
            raise ManagementError(409, "用户名已存在，请刷新后重试") from None

    @staticmethod
    def validate_password(password: str) -> None:
        error = password_strength_error(password)
        if error or len(password) > 256:
            raise ManagementError(400, "登录密码不符合要求：" + (error or "长度不得超过 256 位"))

    def set_administrator_password(self, session: Session, user: User, password: str) -> None:
        session.flush()
        locked = session.scalar(
            select(User)
            .where(User.id == user.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if locked is None:
            raise ManagementError(404, "账号不存在")
        user = locked
        if user.role not in ("admin", "dept_admin", "vendor"):
            raise ManagementError(403, "管理员密码接口不能修改普通用户的登录密码")
        self.validate_password(password)
        # 历史无密钥管理员先固定现有密码派生的密钥，然后再修改密码。
        if user.tenant_id is not None and user.password_hash:
            self.credentials.ensure(session, user)
        user.password_hash = hash_password(password)
        user.auth_version = (user.auth_version or 0) + 1
        session.flush()
        if user.tenant_id is not None:
            self.credentials.ensure(session, user)

    def change_own_password(self, user_id: int, old_password: str, new_password: str) -> None:
        with self.sessions() as session:
            user = session.scalar(select(User).where(User.id == user_id).with_for_update())
            if user is None or user.is_deleted or user.status != "active":
                raise ManagementError(401, "账号不可用")
            if not user.password_hash or not verify_password(old_password, user.password_hash):
                raise ManagementError(400, "当前密码不正确")
            self.set_administrator_password(session, user, new_password)
            log(session, user.tenant_id, user.id, "password_change", "user", user.id)
            session.commit()

    def patch_user(self, actor: ManagementActor, uid: int, body: PatchManagedUser) -> dict:
        if any(getattr(body, field) is None for field in body.model_fields_set):
            raise ManagementError(400, "修改字段不能为 null")
        try:
            with self.sessions() as session:
                user = self.visible_user(session, actor, uid)
                if body.role is not None and body.role != user.role:
                    raise ManagementError(
                        403, "账户类型不可切换；部门管理员由超管创建，普通用户须申请"
                    )
                if body.password is not None:
                    if actor.role != "admin":
                        raise ManagementError(403, "仅超管可重置管理员密码")
                    self.set_administrator_password(session, user, body.password.get_secret_value())
                    log(
                        session,
                        actor.tenant_id,
                        actor.user_id,
                        "administrator_password_reset",
                        "user",
                        uid,
                    )
                if body.username is not None:
                    name = body.username.strip()
                    if not name:
                        raise ManagementError(400, "用户名不能为空")
                    if session.scalar(select(User.id).where(User.username == name, User.id != uid)):
                        raise ManagementError(409, "用户名已存在")
                    user.username = name
                if body.department_ids is not None:
                    if user.role == "admin":
                        if body.department_ids:
                            raise ManagementError(400, "超管固定管理全部部门")
                    else:
                        departments = self.validate_departments(session, actor, body.department_ids)
                        current = set(
                            session.scalars(
                                select(UserDepartment.department_id).where(
                                    UserDepartment.user_id == uid
                                )
                            )
                        )
                        if actor.role == "dept_admin" and not current <= managed_department_ids(
                            session, actor.tenant_id, actor.user_id, actor.role
                        ):
                            raise ManagementError(403, "不能修改跨部门用户的全部所属部门")
                        session.query(UserDepartment).filter(UserDepartment.user_id == uid).delete()
                        session.add_all(
                            UserDepartment(user_id=uid, department_id=did) for did in departments
                        )
                if body.status is not None and body.status != user.status:
                    user.status = body.status
                    user.auth_version = (user.auth_version or 0) + 1
                    session.query(AccountSession).filter(AccountSession.user_id == uid).delete()
                log(session, actor.tenant_id, actor.user_id, "user_update", "user", uid)
                session.commit()
                return {
                    "id": user.id,
                    "username": user.username,
                    "role": user.role,
                    "status": user.status,
                }
        except IntegrityError:
            raise ManagementError(409, "用户名已存在，请刷新后重试") from None


def get_user_management_service() -> UserManagementService:
    from docspace.db import session_scope

    return UserManagementService(session_scope, get_sync_credential_service())
