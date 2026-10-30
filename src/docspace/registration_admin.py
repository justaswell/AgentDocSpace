"""注册审核的管理端适配层，仅当前实例超管可访问。"""

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field

from docspace import account_service as service
from docspace.admin import _auth_header
from docspace.config import settings

router = APIRouter(prefix="/api/admin/registration-requests")


def reviewer(payload=Depends(_auth_header)):
    if payload.get("role") != "admin" or payload.get("tenant_id") != settings.account_tenant_id:
        raise HTTPException(403, "仅当前实例超管可审核注册申请")
    return payload


def call(operation, *args, **kwargs):
    try:
        return operation(*args, **kwargs)
    except service.AccountError as exc:
        raise HTTPException(exc.status, jsonable_encoder(exc.detail)) from None
    except RuntimeError:
        raise HTTPException(503, "密钥服务不可用，请检查加密配置") from None


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    department_id: int = Field(gt=0)


class Rejection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=500)


@router.get("/capabilities")
def capabilities(payload=Depends(_auth_header)):
    return {
        "can_review": payload.get("role") == "admin"
        and payload.get("tenant_id") == settings.account_tenant_id
    }


@router.get("")
def requests(
    status: str = Query("pending", pattern="^(pending|approved|rejected|)$"),
    page: int = Query(1, ge=1),
    page_size: int = Query(15, ge=1, le=100),
    payload=Depends(reviewer),
):
    return call(service.list_requests, status, page, page_size)


@router.post("/{request_id}/approve")
def approve(request_id: int, body: Approval, payload=Depends(reviewer)):
    return call(
        service.review, request_id, payload["user_id"], True, department_id=body.department_id
    )


@router.post("/{request_id}/reject")
def reject(request_id: int, body: Rejection, payload=Depends(reviewer)):
    return call(service.review, request_id, payload["user_id"], False, reason=body.reason)
