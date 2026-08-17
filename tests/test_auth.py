import httpx
import pytest

from docspace.auth import AuthMiddleware, can_access, current_user, resolve_api_key
from docspace.db import get_engine, init_engine, session_scope
from docspace.models import Base
from docspace.seed import seed_demo


@pytest.fixture()
def keys(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        return seed_demo(session)


def test_resolve_legal_user(keys):
    ctx = resolve_api_key(keys["legal_key"])
    assert ctx is not None
    assert ctx.username == "legal1"
    assert ctx.role == "user"
    assert len(ctx.allowed_department_ids) == 2  # 法务部 + 共享区


def test_resolve_admin_sees_all_depts(keys):
    ctx = resolve_api_key(keys["admin_key"])
    assert ctx.role == "admin"
    assert len(ctx.allowed_department_ids) == 3


def test_resolve_vendor_unrestricted(keys):
    ctx = resolve_api_key(keys["vendor_key"])
    assert ctx.role == "vendor"
    assert ctx.allowed_department_ids is None


def test_resolve_bad_key(keys):
    assert resolve_api_key("not-a-real-key") is None


def test_can_access(keys):
    legal = resolve_api_key(keys["legal_key"])
    vendor = resolve_api_key(keys["vendor_key"])
    with session_scope() as session:
        from docspace.models import Department
        tech = session.query(Department).filter(Department.name == "技术部").first()
        shared = session.query(Department).filter(Department.name == "共享区").first()
    assert legal is not None and vendor is not None
    assert can_access(legal, keys["tenant_id"], shared.id) is True
    assert can_access(legal, keys["tenant_id"], tech.id) is False
    assert can_access(vendor, keys["tenant_id"], tech.id) is True


async def test_middleware_auth_gate(keys):
    async def dummy(scope, receive, send):
        user = current_user.get()
        body = f"user={user.username if user else None}".encode()
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"text/plain"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    app = AuthMiddleware(dummy)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        r = await client.get("/")
        assert r.status_code == 401
        r2 = await client.get("/", headers={"Authorization": f"Bearer {keys['legal_key']}"})
        assert r2.status_code == 200
        assert "user=legal1" in r2.text
