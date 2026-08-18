"""M10 资源访问通道测试（T1）：签名 URL 签发/访问/过期/篡改/越权。

覆盖设计 2026-08-18-multimodal-channel-design.md 4.T1 四用例：
签发后 GET 200 且字节一致；过期 403；篡改 403；不可见部门签发拒绝；
外加无 Bearer 头仍可访问（AuthMiddleware 显式放行 /assets/）。
坑位：mcp 1.29 session manager 每实例只能 run() 一次 → 与真实 uvicorn 一致
（lifespan 只执行一次），所有断言共用一个 lifespan（同 test_e2e.py）。
"""
import hashlib
import io
import time
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from docspace.auth import resolve_api_key
from docspace.config import settings
from docspace.db import get_engine, init_engine, session_scope
from docspace.main import create_app
from docspace.models import Base, Department
from docspace.seed import seed_demo
from docspace.services import asset_url, extract_images, ingest_document
from docspace.storage import get_storage


def _png_bytes(w=40, h=30) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


@asynccontextmanager
async def _client():
    from docspace.mcp_server import reset_session_manager
    reset_session_manager()  # mcp 1.29 manager 每实例只能 run() 一次 → 重置后新建
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport,
                                     base_url="http://localhost:8000") as client:
            yield client


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        doc = ingest_document(session, keys["tenant_id"], tech.id, "证书.png", "证书.png",
                              _png_bytes())
        return {**keys, "doc_id": doc.id}


def _asset_url(keys) -> str:
    with session_scope() as session:
        r = extract_images(session, resolve_api_key(keys["tech_key"]),
                           "技术部/证书.png")
        return r["images"][0]["url"]


async def test_t1_asset_channel(seeded):
    """T1 通道全链路（共用一个 lifespan）：
    ① 签发 → GET 200 字节一致（无 Bearer 也可访问）② 过期 403 ③ 篡改 403
    ④ 不可见部门签发拒绝（PermissionError）。"""
    with session_scope() as session:
        with pytest.raises(PermissionError):
            asset_url(session, resolve_api_key(seeded["legal_key"]),
                      seeded["doc_id"], 1)  # ④ 法务部不可见技术部文档 → 签发拒绝

    url = _asset_url(seeded)
    assert url.startswith("http") and "token=" in url
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)

    async with _client() as client:
        # ① 正常访问：200 + 字节一致（无 Authorization 头，token 自带鉴权）
        resp = await client.get(url, headers={})
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"
        expected = get_storage().get(seeded["tenant_id"],
                                     f"assets/{seeded['doc_id']}/0001.png")
        assert resp.content == expected

        # ② 过期：同一路径 + 已过期的时间戳 + 合法签名 → 403
        path = f"{seeded['tenant_id']}/{seeded['doc_id']}/0001.png"
        expired_ts = int(time.time()) - 60
        import hmac
        expired_token = hmac.new(settings.admin_secret.encode(),
                                 f"{path}:{expired_ts}".encode(),
                                 hashlib.sha256).hexdigest()
        expired_url = f"{parsed.scheme}://{parsed.netloc}/assets/{path}?token={expired_token}&expires={expired_ts}"
        resp = await client.get(expired_url)
        assert resp.status_code == 403

        # ③ 篡改 token → 403
        tampered = qs["token"][0][:-4] + "beef"
        bad_url = (f"http://localhost:8000{parsed.path}?token={tampered}"
                   f"&expires={qs['expires'][0]}")
        resp = await client.get(bad_url)
        assert resp.status_code == 403

        # ③' 篡改路径（换 doc_id）→ 403
        wrong_path = parsed.path.replace(f"/{seeded['doc_id']}/", "/99999/")
        wrong_url = (f"http://localhost:8000{wrong_path}?token={qs['token'][0]}"
                     f"&expires={qs['expires'][0]}")
        resp = await client.get(wrong_url)
        assert resp.status_code == 403
