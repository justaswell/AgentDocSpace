"""M10 管理后台展示测试（T6）：资产清单接口 + 视图文本 + Q&A 图片数据。

覆盖执行单 T6 用例：
① /api/admin/docs/{id}/assets 可见 200（清单含签名 URL，GET 可访问）
② 越权 403（dept_admin 访问不可见部门文档资产）
③ /api/admin/qa 返回 images（Q&A 页渲染数据正确）
④ /api/admin/docs/{id}/view 返回转述文本（图片文档预览面板数据）
"""
import io

import httpx
import pytest

from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import Base, Department, UserDepartment
from docspace.seed import seed_demo
from docspace.services import ingest_document


def _png_bytes(w=40, h=30) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(buf, "PNG")
    return buf.getvalue()


def _mock_vision(monkeypatch):
    import docspace.vision as vision_mod
    from docspace.config import settings

    settings.vision_base_url = "http://mock/vision"
    settings.vision_api_key = "mock-key"

    def fake_post(*a, **kw):
        class Resp:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {"content": "证书编号：CERT-001"}}]}

            def raise_for_status(self):
                return None

        return Resp()

    monkeypatch.setattr(vision_mod.httpx, "post", fake_post)


def _mock_ocr(monkeypatch):
    """R3：图片文档上传即 OCR（本地），mock 返回证书文本。"""
    import docspace.ocr as ocr_mod

    def fake(image_bytes: bytes) -> str:
        return "证书编号：CERT-001"

    monkeypatch.setattr(ocr_mod, "ocr_text", fake)


@pytest.fixture()
def seeded(tmp_path, monkeypatch):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    _mock_vision(monkeypatch)
    _mock_ocr(monkeypatch)
    with session_scope() as session:
        keys = seed_demo(session)
        tech = session.query(Department).filter(Department.name == "技术部").first()
        legal = session.query(Department).filter(Department.name == "法务部").first()
        img_doc = ingest_document(session, keys["tenant_id"], tech.id, "证书.png",
                                  "证书.png", _png_bytes())
        ingest_document(session, keys["tenant_id"], legal.id, "合同.md", "合同.md",
                        "合同内容".encode())
        # 部门管理员：仅技术部可见
        from docspace.models import User
        dept_admin = User(tenant_id=keys["tenant_id"], username="dept_admin1",
                          role="dept_admin", status="active")
        session.add(dept_admin)
        session.flush()
        session.add(UserDepartment(user_id=dept_admin.id, department_id=tech.id))
        session.commit()
        return {**keys, "img_doc_id": img_doc.id}


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _login(c, username, password):
    r = await c.post("/api/admin/login",
                     json={"username": username, "password": password})
    assert r.status_code == 200
    return r.json()["token"]


def _h(token):
    return {"Authorization": f"Bearer {token}"}


async def test_t6_doc_assets_visible(seeded):
    """① admin 可见文档资产：200 + 清单含 index/page/format/url。"""
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        r = await c.get(f"/api/admin/docs/{seeded['img_doc_id']}/assets", headers=_h(t))
        assert r.status_code == 200
        assets = r.json()
        assert len(assets) == 1
        a = assets[0]
        assert a["index"] == 1 and a["page"] == 1 and a["format"] == "png"
        assert a["url"].startswith("http") and "token=" in a["url"]
        # 签名 URL 可直接 GET（200，无需 JWT——token 自带鉴权）
        r2 = await c.get(a["url"])
        assert r2.status_code == 200
        assert r2.headers["content-type"] == "image/png"


async def test_t6_doc_assets_forbidden(seeded):
    """② dept_admin（仅技术部）访问法务部文档资产 → 403。"""
    async with _client() as c:
        # admin 先查法务部文档 id
        admin_t = await _login(c, "admin", "admin123")
        r = await c.get("/api/admin/docs", params={"dept": "法务部"}, headers=_h(admin_t))
        legal_doc_id = r.json()[0]["id"]
        # dept_admin 登录：seed 无密码 → 由 admin 补设密码
        from docspace.admin_auth import hash_password
        with session_scope() as s:
            from docspace.models import User
            u = s.query(User).filter(User.username == "dept_admin1").first()
            u.password_hash = hash_password("dept123")
            s.commit()
        t = await _login(c, "dept_admin1", "dept123")
        r2 = await c.get(f"/api/admin/docs/{legal_doc_id}/assets", headers=_h(t))
        assert r2.status_code == 403


async def test_t6_qa_images_data(seeded):
    """③ /api/admin/qa 返回 images（Q&A 页渲染数据）。"""
    from docspace.qa import record_qa
    from docspace.auth import resolve_api_key
    with session_scope() as s:
        record_qa(s, resolve_api_key(seeded["tech_key"]), "证书是什么",
                  [seeded["img_doc_id"]], "ISO 证书")
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        r = await c.get("/api/admin/qa", headers=_h(t))
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) == 1
        assert rows[0]["doc_ids"] == [seeded["img_doc_id"]]
        assert len(rows[0]["images"]) == 1
        assert "/assets/" in rows[0]["images"][0]


async def test_t6_qa_images_dept_admin_filtered(seeded):
    """③' dept_admin 的 Q&A 图片只含可见部门文档的资产（审查修复：不签发越权 URL）。"""
    from docspace.admin_auth import hash_password
    from docspace.auth import resolve_api_key
    from docspace.models import User
    from docspace.qa import record_qa

    with session_scope() as s:
        u = s.query(User).filter(User.username == "dept_admin1").first()
        u.password_hash = hash_password("dept123")
        legal = s.query(Department).filter(Department.name == "法务部").first()
        from docspace.models import Document
        ld = s.query(Document).filter(Document.department_id == legal.id).first()
        # 法务部文档 + 技术部文档都被引用（record_qa 需要可见——用 admin 的 key 记录）
        record_qa(s, resolve_api_key(seeded["admin_key"]), "跨部门问题",
                  [ld.id, seeded["img_doc_id"]], "混合")
        s.commit()
    async with _client() as c:
        t = await _login(c, "dept_admin1", "dept123")
        r = await c.get("/api/admin/qa", headers=_h(t))
        assert r.status_code == 200
        rows = r.json()
        assert len(rows) == 1
        # 仅技术部文档（可见）的图片 URL；法务部文档图片被过滤
        assert len(rows[0]["images"]) == 1
        assert str(seeded["img_doc_id"]) in rows[0]["images"][0]


async def test_t6_doc_view_text(seeded):
    """④ /api/admin/docs/{id}/view 返回转述文本（图片文档预览面板数据）。"""
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        r = await c.get(f"/api/admin/docs/{seeded['img_doc_id']}/view", headers=_h(t))
        assert r.status_code == 200
        data = r.json()
        assert data["status"] == "ready"
        assert "CERT-001" in data["content"]  # VLM 转述文本


def _docx_with_one_image(img: bytes) -> bytes:
    """最小 docx：一段文字 + 一张图（内嵌图资产用例）。"""
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Default Extension="png" ContentType="image/png"/>'
                   '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                   "</Relationships>")
        z.writestr("word/_rels/document.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rIdImg1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/>'
                   "</Relationships>")
        drawing = ('<w:p><w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing">'
                   '<a:graphic xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                   '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                   '<pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture">'
                   '<pic:blipFill><a:blip r:embed="rIdImg1"/></pic:blipFill>'
                   "</pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>")
        body = ('<w:p><w:r><w:t>资质材料</w:t></w:r></w:p>' + drawing)
        z.writestr("word/document.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                   f"<w:body>{body}</w:body></w:document>")
        z.writestr("word/media/image1.png", img)
    return buf.getvalue()


async def test_t6_non_image_doc_thumb_url(seeded):
    """有资产的非图片文档（docx 带内嵌图）→ 列表附 thumb_url（首图缩略图）。"""
    with session_scope() as s:
        tech = s.query(Department).filter(Department.name == "技术部").first()
        from docspace.services import ingest_document
        ingest_document(s, seeded["tenant_id"], tech.id, "带图.docx", "带图.docx",
                        _docx_with_one_image(_png_bytes()))
    async with _client() as c:
        t = await _login(c, "admin", "admin123")
        r = await c.get("/api/admin/docs", params={"keyword": "带图"}, headers=_h(t))
        item = r.json()[0]
        assert item["format"] == "docx"
        assert item["thumb_url"] and "/assets/" in item["thumb_url"]
