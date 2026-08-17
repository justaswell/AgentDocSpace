import base64
import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path

import httpx

from docspace.auth import UserContext
from docspace.config import settings
from docspace.models import VisionCache
from docspace.services import _resolve_doc

IMAGE_FORMATS = {"png", "jpg", "jpeg", "webp"}
VISION_NOTE = "视觉模型解读，非原文；金额/日期/条款等关键信息请 describe 复核或核对原图"


def _prompt_hash(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _page_image_bytes(doc, page: int) -> tuple[bytes, str]:
    """返回 (图像字节, mime)：图片文档直读原文件，PDF 用 pdftoppm 渲染指定页。"""
    from docspace.storage import get_storage

    if doc.format in IMAGE_FORMATS:
        raw = get_storage().get(doc.tenant_id, f"docs/{doc.id}")
        mime = "image/jpeg" if doc.format == "jpg" else f"image/{doc.format}"
        return raw, mime
    if doc.format == "pdf":
        if shutil.which("pdftoppm") is None:
            raise EnvironmentError("未安装 poppler-utils（pdftoppm），无法渲染 PDF 页")
        raw = get_storage().get(doc.tenant_id, f"docs/{doc.id}")
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            src = tmpdir / "input.pdf"
            src.write_bytes(raw)
            subprocess.run(
                ["pdftoppm", "-f", str(page), "-l", str(page), "-png", "-r", "150",
                 str(src), str(tmpdir / "page")],
                check=True, capture_output=True, timeout=120,
            )
            png = sorted(tmpdir.glob("page-*.png"))
            if not png:
                raise ValueError(f"PDF 第 {page} 页渲染失败")
            return png[0].read_bytes(), "image/png"
    raise ValueError(f"格式 {doc.format} 不支持视觉理解（请用 read 读取文本）")


def describe_page(session, user: UserContext, path: str, page: int, prompt: str) -> dict:
    """云端视觉理解：权限校验 → VisionCache 命中 → 页图像化 → OpenAI 兼容视觉调用。"""
    doc = _resolve_doc(session, user, path)
    if not settings.vision_api_key or not settings.vision_base_url:
        return {"error": "未配置视觉 API（DOCSPACE_VISION_BASE_URL / DOCSPACE_VISION_API_KEY / DOCSPACE_VISION_MODEL）"}
    prompt_hash = _prompt_hash(prompt)
    cached = (session.query(VisionCache)
              .filter(VisionCache.tenant_id == doc.tenant_id,
                      VisionCache.document_id == doc.id,
                      VisionCache.page == page,
                      VisionCache.prompt_hash == prompt_hash).first())
    if cached:
        return {"path": path, "page": page, "prompt": prompt,
                "answer": cached.answer, "source_type": "vision",
                "cached": True, "note": VISION_NOTE}
    try:
        image_bytes, mime = _page_image_bytes(doc, page)
    except (EnvironmentError, ValueError) as e:
        return {"error": str(e)}
    b64 = base64.b64encode(image_bytes).decode()
    payload = {
        "model": settings.vision_model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
            ],
        }],
    }
    resp = httpx.post(f"{settings.vision_base_url.rstrip('/')}/chat/completions",
                      headers={"Authorization": f"Bearer {settings.vision_api_key}"},
                      json=payload, timeout=120)
    resp.raise_for_status()
    answer = resp.json()["choices"][0]["message"]["content"]
    session.add(VisionCache(tenant_id=doc.tenant_id, document_id=doc.id,
                            page=page, prompt_hash=prompt_hash, answer=answer))
    session.commit()
    return {"path": path, "page": page, "prompt": prompt,
            "answer": answer, "source_type": "vision",
            "cached": False, "note": VISION_NOTE}
