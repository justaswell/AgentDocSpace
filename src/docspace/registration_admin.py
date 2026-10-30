"""注册审核 HTTP 适配层：超管审核全部，部门管理员审核明确授权部门。"""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field

from docspace.account_service import AccountError
from docspace.admin import _auth_header
from docspace.config import settings
from docspace.registration_review import RegistrationReviewService, get_registration_review_service

router = APIRouter(prefix="/api/admin/registration-requests")


def reviewer(payload=Depends(_auth_header)):
    if (
        payload.get("role") not in ("admin", "dept_admin")
        or payload.get("tenant_id") != settings.account_tenant_id
    ):
        raise HTTPException(403, "仅当前实例超管或部门管理员可审核注册申请")
    return payload


def call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except AccountError as exc:
        raise HTTPException(exc.status, jsonable_encoder(exc.detail)) from None
    except RuntimeError:
        raise HTTPException(503, "密钥服务不可用，请检查加密配置") from None


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    department_id: int = Field(gt=0)


class Rejection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=500)


class ReviewCapability(BaseModel):
    can_review: bool


class RequestView(BaseModel):
    id: int
    email: str
    phone: str
    department_id: int
    department_name: str
    status: Literal["pending", "approved", "rejected"]
    reason: str | None
    created_at: datetime
    reviewed_at: datetime | None
    user_id: int | None


class RequestsPage(BaseModel):
    pending: int
    total: int
    items: list[RequestView]


class ReviewDepartment(BaseModel):
    id: int
    name: str


@router.get("/capabilities", response_model=ReviewCapability)
def capabilities(payload=Depends(_auth_header)):
    return {
        "can_review": payload.get("role") in ("admin", "dept_admin")
        and payload.get("tenant_id") == settings.account_tenant_id
    }


@router.get("/departments", response_model=list[ReviewDepartment])
def departments(
    payload=Depends(reviewer),
    service: RegistrationReviewService = Depends(get_registration_review_service),
):
    return call(service.departments, payload["user_id"])


@router.get("", response_model=RequestsPage)
def requests(
    status: str = Query("pending", pattern="^(pending|approved|rejected|)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(15, ge=1, le=100),
    payload=Depends(reviewer),
    service: RegistrationReviewService = Depends(get_registration_review_service),
):
    return call(service.list_requests, payload["user_id"], status, page, page_size)


@router.get("/{request_id}", response_model=RequestView)
def detail(
    request_id: int = Path(gt=0),
    payload=Depends(reviewer),
    service: RegistrationReviewService = Depends(get_registration_review_service),
):
    return call(service.detail, payload["user_id"], request_id)


@router.post("/{request_id}/approve", response_model=RequestView)
def approve(
    body: Approval,
    request_id: int = Path(gt=0),
    payload=Depends(reviewer),
    service: RegistrationReviewService = Depends(get_registration_review_service),
):
    return call(
        service.review, request_id, payload["user_id"], True, department_id=body.department_id
    )


@router.post("/{request_id}/reject", response_model=RequestView)
def reject(
    body: Rejection,
    request_id: int = Path(gt=0),
    payload=Depends(reviewer),
    service: RegistrationReviewService = Depends(get_registration_review_service),
):
    return call(service.review, request_id, payload["user_id"], False, reason=body.reason)
