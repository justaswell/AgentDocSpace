"""注册审核业务：部门权限在查询和提交两处校验，审批与开户同一事务完成。"""

import secrets

from sqlalchemy import select
from sqlalchemy.orm import Query, Session

from docspace import audit
from docspace.account_service import AccountError, now, request_view
from docspace.credentials import issue_user_key
from docspace.department_permissions import managed_department_ids
from docspace.models import (
    Department,
    RegistrationRequest,
    SelfServiceAccount,
    User,
    UserDepartment,
)
from docspace.service_types import SessionFactory


class RegistrationReviewService:
    def __init__(self, session_factory: SessionFactory, tenant_id: int):
        self.sessions = session_factory
        self.tenant_id = tenant_id

    def scope(self, session: Session, actor_id: int, *, lock: bool = False) -> set[int] | None:
        query = select(User).where(User.id == actor_id)
        if lock:
            query = query.with_for_update()
        actor = session.scalar(query)
        if (
            actor is None
            or actor.role not in ("admin", "dept_admin")
            or actor.is_deleted
            or actor.status != "active"
            or actor.tenant_id != self.tenant_id
        ):
            raise AccountError(403, "无权审核当前实例注册申请")
        if actor.role == "admin":
            return None
        return managed_department_ids(session, self.tenant_id, actor.id, actor.role)

    def query(self, session: Session, allowed: set[int] | None) -> Query[RegistrationRequest]:
        query = session.query(RegistrationRequest).filter(
            RegistrationRequest.tenant_id == self.tenant_id
        )
        if allowed is not None:
            query = query.filter(RegistrationRequest.department_id.in_(allowed))
        return query

    def list_requests(self, actor_id: int, status: str, page: int, page_size: int) -> dict:
        with self.sessions() as session:
            allowed = self.scope(session, actor_id)
            base = self.query(session, allowed)
            query = base.filter(RegistrationRequest.status == status) if status else base
            return {
                "pending": base.filter(RegistrationRequest.status == "pending").count(),
                "total": query.count(),
                "items": [
                    request_view(session, row)
                    for row in query.order_by(RegistrationRequest.id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                ],
            }

    def detail(self, actor_id: int, request_id: int) -> dict:
        with self.sessions() as session:
            row = (
                self.query(session, self.scope(session, actor_id))
                .filter(RegistrationRequest.id == request_id)
                .first()
            )
            if row is None:
                raise AccountError(404, "申请不存在或无权访问")
            return request_view(session, row)

    def departments(self, actor_id: int) -> list[dict]:
        with self.sessions() as session:
            allowed = self.scope(session, actor_id)
            query = select(Department).where(
                Department.tenant_id == self.tenant_id,
                Department.is_shared.is_(False),
                Department.is_qualification.is_(False),
            )
            if allowed is not None:
                query = query.where(Department.id.in_(allowed))
            return [
                {"id": row.id, "name": row.name}
                for row in session.scalars(query.order_by(Department.id))
            ]

    def review(
        self,
        request_id: int,
        actor_id: int,
        approved: bool,
        department_id: int | None = None,
        reason: str | None = None,
    ) -> dict:
        with self.sessions() as session:
            # 锁定审核人，与修改其部门授权的用户管理事务使用同一用户行锁。
            allowed = self.scope(session, actor_id, lock=True)
            row = (
                self.query(session, allowed)
                .filter(RegistrationRequest.id == request_id)
                .with_for_update()
                .first()
            )
            if row is None:
                raise AccountError(404, "申请不存在或无权访问")
            if row.status != "pending":
                raise AccountError(409, "该申请已处理，请刷新列表")
            if approved:
                target = department_id or row.department_id
                if allowed is not None and target not in allowed:
                    raise AccountError(403, "不能将申请调整到未授权部门")
                dept = session.scalar(
                    select(Department)
                    .where(
                        Department.id == target,
                        Department.tenant_id == self.tenant_id,
                        Department.is_shared.is_(False),
                        Department.is_qualification.is_(False),
                    )
                    .with_for_update()
                )
                if dept is None:
                    raise AccountError(400, "所属部门不可用，请重新选择")
                user = User(
                    tenant_id=row.tenant_id,
                    username="member_" + secrets.token_hex(12),
                    role="user",
                    password_hash=row.password_hash,
                    status="active",
                )
                session.add(user)
                session.flush()
                session.add(UserDepartment(user_id=user.id, department_id=dept.id))
                session.add(
                    SelfServiceAccount(
                        user_id=user.id, tenant_id=row.tenant_id, email=row.email, phone=row.phone
                    )
                )
                issue_user_key(session, user)
                row.user_id, row.department_id, row.status = user.id, dept.id, "approved"
            else:
                reason = (reason or "").strip()
                if not reason or len(reason) > 500:
                    raise AccountError(400, "请填写拒绝原因（不超过 500 字）")
                row.status, row.review_reason = "rejected", reason
            row.reviewed_by, row.reviewed_at = actor_id, now()
            audit.log(
                session,
                row.tenant_id,
                actor_id,
                "registration_approve" if approved else "registration_reject",
                "registration_request",
                row.id,
            )
            session.commit()
            return request_view(session, row)


def get_registration_review_service() -> RegistrationReviewService:
    from docspace.config import settings
    from docspace.db import session_scope

    if settings.account_tenant_id is None:
        raise RuntimeError("未配置注册实例")
    return RegistrationReviewService(session_scope, settings.account_tenant_id)
