import base64
import hashlib
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

import httpx

from docspace.auth import UserContext
from docspace.config import settings
from docspace.models import VisionCache
from docspace import formats
from docspace.services import _IMAGE_MIME, _resolve_doc

_logger = logging.getLogger("docspace.qualification")

IMAGE_FORMATS = formats.IMAGE_DOC
VISION_NOTE = "视觉模型解读，非原文；金额/日期/条款等关键信息请 describe 复核或核对原图"

# M10 D3 固定转述 prompt（VisionCache key 的一部分，勿改格式——改动会使缓存失效）
# context_text 非空时拼接上下文段落，帮助 VLM 建立图片与周围文本的关联
TRANSCRIBE_PROMPT = (
    "你是文档内容转述助手。这是文档《{path}》的图片内容。请输出：\n"
    "1. 图中全部可见文字（逐行/逐段原样输出）\n"
    "2. 图像内容结构化描述（对象/场景/图表/数据/表格）\n"
    "3. 不确定的内容标注「待核实」，禁止编造"
)
TRANSCRIBE_PROMPT_WITH_CONTEXT = (
    "你是文档内容转述助手。这是文档《{path}》中的图片。"
    "如下是图片周围的文本信息，供辅助理解使用（非图片内容，切勿混淆）：\n"
    "---\n{context}\n---\n"
    "请基于图片本身内容输出：\n"
    "1. 图中全部可见文字（逐行/逐段原样输出）\n"
    "2. 图像内容结构化描述（对象/场景/图表/数据/表格），"
    "可结合上下文文本判断图片在文档中的角色（如产品图/截图/印章/流程图等）\n"
    "3. 不确定的内容标注「待核实」，禁止编造"
)


def _prompt_hash(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


QUALIFICATION_TEXT_PROMPT = (
    "以下是一份文档某一页的全文（可能含 OCR 提取文字，非原文）。"
    "判断这一页是否包含资质证明文件（营业执照、许可证、认证证书、其他资质证书等）"
    "本身的证照内容——单纯文字提及证照不算。\n\n"
    "【最高优先级】只在页面中出现证照本体时才输出条目。"
    "证照本体 = 证书/执照/批文本身，含名称、编号、发证机关、有效期、印章等证照要素。\n\n"
    "严格规则（必须同时满足才输出条目）：\n"
    "1. 必须是资质证书/执照/批文本身的内容，而非文字描述、文章叙述、新闻报道、"
    "招标文件中「投标人需具备/需提供」等资格要求条款，或无编号/印章/表格的资质名称清单。\n"
    "2. 至少具备「名称 + 编号 + 发证机关 + 有效期/日期」中的 3 项，"
    "或呈现明显的证照表格排版（栏目式字段）。\n"
    "3. 身份证一律不算，不归集。\n"
    "4. valid_until 是到期日不是签发日，只有签发日则留空。\n\n"
    "输出 JSON 数组（该页可能多张，0..N 条），每条："
    '{{"is_qualification": bool, "category": "营业执照|许可证|认证证书|其他", '
    '"domain": "领域（不确定留空）", '
    '"name": "资质完整名称（含主体名称）", '
    '"org": "颁发机构（没有留空）", '
    '"valid_until": "到期日 YYYY-MM-DD（没有留空）", '
    '"description": "一句话简要描述（用于检索匹配）", '
    '"details": "资质关键信息，用紧凑键值对格式输出（如：统一社会信用代码:xxx, 注册资本:xxx, 法定代表人:xxx, 经营范围:xxx），原文有什么写什么，禁止编造，没有的不写，无需逐行 markdown 列出", '
    '"confidence": "high|low"}}。\n'
    "要素齐全→high，仅部分具备→low。"
    "若都不是，输出空数组 []。\n"
    "以下是页面文字：\n{text}"
)

QUALIFICATION_PROMPT = (
    "判断这张图片是否属于资质证明文件（资质证书、营业执照、许可证、认证证书等）。"
    "严格标准：必须是证书/执照/批文本身（含名称、编号、发证机关、有效期、印章/红章等"
    "证照要素或明显证照排版）；单纯提及资质、文章插图、场景照片、流程图、身份证一律不算。\n"
    '若是，仅输出 JSON 数组（一张图通常 1 条）：[{"is_qualification": true, '
    '"category": "营业执照|许可证|认证证书|其他", "domain": "领域（不确定留空）", '
    '"name": "资质完整名称（含主体名称）", '
    '"org": "颁发机构（没有留空）", '
    '"valid_until": "到期日 YYYY-MM-DD（没有留空）", '
    '"description": "一句话简要描述（用于检索匹配）", '
    '"details": "资质关键信息，用紧凑键值对格式输出（如：证书编号:xxx, 发证日期:xxx, 有效期:xxx, 许可范围:xxx），原文有什么写什么，禁止编造，没有的不写，无需逐行 markdown 列出", '
    '"confidence": "high|low"}]。要素齐全→high，仅部分具备→low。\n'
    '若不是，仅输出 JSON：{"is_qualification": false}'
)


def _parse_json_answer(answer: str) -> dict | None:
    """从视觉模型回答中提取 JSON 对象（容错：允许前后有杂散文本）。"""
    import json
    import re

    m = re.search(r"\{.*\}", answer, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception as e:
        _logger.debug("[解析] JSON解析失败，降级处理: %s", e)
        return None


def _parse_json_array(answer: str) -> list[dict]:
    """从模型回答提取 JSON 数组（容错：裸对象包一层）。"""
    import json
    import re

    m = re.search(r"\[.*\]", answer, re.S)
    if m:
        try:
            v = json.loads(m.group(0))
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
        except Exception as e:
            _logger.debug("[解析] JSON数组解析失败，降级处理: %s", e)
    d = _parse_json_answer(answer)  # 裸对象兼容
    return [d] if d else []


def _name_looks_like_id_card(entry: dict) -> bool:
    """身份证识别：名称含「身份证」，或含「公民身份号码 / 居民身份证号码」字段。
    身份证一律不归集（个人敏感证件，非企业资质）。"""
    name = (entry.get("name") or "").strip().lower()
    if "身份证" in name or "resident identity card" in name:
        return True
    text = "".join(str(entry.get(k) or "") for k in
                   ("category", "domain", "org")).lower()
    if "身份证" in text or "公民身份号码" in text or "身份证号码" in text:
        return True
    return False


def _is_qualification_entry(entry: dict) -> bool:
    """资质条目过滤：is_qualification 为真 且 confidence 非 low。
    模型置信度低（结构缺失/形态存疑）一律不归集；身份证一律不归集。"""
    if not entry.get("is_qualification"):
        _logger.debug("[过滤] 条目 is_qualification=False → 丢弃 (name=%s)",
                      entry.get("name", ""))
        return False
    if entry.get("confidence") == "low":
        _logger.debug("[过滤] 条目 confidence=low → 丢弃 (name=%s)",
                      entry.get("name", ""))
        return False
    if _name_looks_like_id_card(entry):
        _logger.debug("[过滤] 条目判定为身份证 → 丢弃 (name=%s)",
                      entry.get("name", ""))
        return False
    return True


def _page_image_bytes(doc, page: int) -> tuple[bytes, str]:
    """返回模型可读的图片与 MIME：矢量转 PNG，PDF 渲染指定页。"""
    from docspace.storage import get_storage

    if doc.format in IMAGE_FORMATS:
        raw = get_storage().get(doc.tenant_id, f"docs/{doc.id}")
        if doc.format in formats.NEEDS_RASTER:
            from docspace.pipeline.vector import to_png

            png = to_png(doc.format, raw)
            if png is None:
                raise ValueError("矢量图无法转换为图片，请检查文件或转换后端")
            return png, "image/png"
        mime = _IMAGE_MIME[doc.format]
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


def check_llm() -> dict:
    """资质判断 LLM 可用性检查：先查配置（llm 或 vision 兜底），再发轻量请求验证连通性。

    返回 {"ok": bool, "error": str|None}；ok=False 时 error 为可读原因（未配置/网络失败/鉴权失败）。
    重新归集/refresh 前调用，不可用则拒绝归集并说明原因（OCR 内置，但 LLM 需配置）。
    """
    api_key = settings.llm_api_key or settings.vision_api_key
    base_url = (settings.llm_base_url or settings.vision_base_url).rstrip("/")
    model = settings.llm_model or settings.text_model
    if not api_key or not base_url:
        return {"ok": False,
                "error": "LLM 未配置：请设置 DOCSPACE_LLM_BASE_URL / DOCSPACE_LLM_API_KEY"
                         "（或复用视觉配置 vision_base_url / vision_api_key）"}
    try:
        resp = httpx.post(f"{base_url}/chat/completions",
                          headers={"Authorization": f"Bearer {api_key}"},
                          json={"model": model,
                                "messages": [{"role": "user", "content": "Say hi"}],
                                "max_tokens": 5},
                          timeout=30)
        if resp.status_code == 200:
            return {"ok": True, "error": None}
        return {"ok": False,
                "error": f"LLM 连通性检查失败（HTTP {resp.status_code}）：{resp.text[:200]}"}
    except Exception as e:
        return {"ok": False, "error": f"LLM 连通性检查失败：{e}"}


def judge_qualification_text(session, tenant_id: int, document_id: int, page: int,
                             text: str) -> list[dict]:
    """OCR 文字 → 文本 LLM 资质判断（主链路，便宜快，无缓存）。
    返回条目数组（is_qualification 均为 True 的已过滤条目）；API 异常向上抛
    （调用方降级走 VLM 兜底）。"""
    _llm_key = settings.llm_api_key or settings.vision_api_key
    _llm_url = (settings.llm_base_url or settings.vision_base_url).rstrip("/")
    _llm_model = settings.llm_model or settings.text_model
    if not _llm_key or not _llm_url:
        _logger.warning("[LLM文本判断] 配置为空，跳过 (llm_url=%s, llm_key=%s) → 返回[]",
                        _llm_url or 'EMPTY', '有' if _llm_key else 'EMPTY')
        return []
    _logger.debug("[LLM文本判断] 调用: model=%s, url=%s, text长度=%d",
                  _llm_model, _llm_url, len(text))
    payload = {
        "model": _llm_model,
        "messages": [{"role": "user",
                      "content": QUALIFICATION_TEXT_PROMPT.format(text=text)}],
        "temperature": 0,
    }
    resp = httpx.post(f"{_llm_url}/chat/completions",
                      headers={"Authorization": f"Bearer {_llm_key}"},
                      json=payload, timeout=120)
    resp.raise_for_status()
    answer = resp.json()["choices"][0]["message"]["content"]
    raw_entries = _parse_json_array(answer)
    filtered = [e for e in raw_entries if _is_qualification_entry(e)]
    _logger.info("[LLM文本判断] doc=%s page=%s: 原始%d条 → 过滤后%d条",
                 document_id, page, len(raw_entries), len(filtered))
    for e in filtered:
        _logger.debug("[LLM文本判断] 保留条目: name=%s category=%s confidence=%s",
                      e.get("name"), e.get("category"), e.get("confidence"))
    return filtered


def judge_qualification(session, tenant_id: int, document_id: int, page: int,
                        image_bytes: bytes, mime: str,
                        asset_index: int | None = None) -> list[dict]:
    """图片级资质判断（VLM 兜底链路）：判断单张图是否为资质并输出分类。
    缓存键 (tenant, doc, page, prompt_hash, asset_index)——asset_index 区分同页多图。
    传 session 启用缓存；传 asset_index=None 行为同旧（整页渲染图，page 维度缓存）。
    返回条目数组（is_qualification True 已过滤）；视觉未配置返回 []；
    API 异常向上抛（调用方整页跳过）。"""
    if not settings.vision_api_key or not settings.vision_base_url:
        _logger.warning("[VLM图片判断] 视觉配置为空，跳过 → 返回[]")
        return []
    # When asset_index is provided, embed it in prompt_hash to distinct per-image cache
    base_hash = _prompt_hash(QUALIFICATION_PROMPT)
    if asset_index is not None:
        prompt_hash = _prompt_hash(QUALIFICATION_PROMPT + f"\n#asset={asset_index}")
    else:
        prompt_hash = base_hash
    if session is not None:
        cached = (session.query(VisionCache)
                  .filter(VisionCache.tenant_id == tenant_id,
                          VisionCache.document_id == document_id,
                          VisionCache.page == page,
                          VisionCache.prompt_hash == prompt_hash).first())
        if cached:
            raw_entries = _parse_json_array(cached.answer)
            filtered = [e for e in raw_entries if _is_qualification_entry(e)]
            _logger.info("[VLM图片判断] doc=%s page=%s asset=%s: 缓存命中，原始%d条→过滤后%d条",
                         document_id, page, asset_index, len(raw_entries), len(filtered))
            return filtered
    b64 = base64.b64encode(image_bytes).decode()
    payload = {
        "model": settings.vision_model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": QUALIFICATION_PROMPT},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
            ],
        }],
        "temperature": 0,
    }
    resp = httpx.post(f"{settings.vision_base_url.rstrip('/')}/chat/completions",
                      headers={"Authorization": f"Bearer {settings.vision_api_key}"},
                      json=payload, timeout=120)
    resp.raise_for_status()
    answer = resp.json()["choices"][0]["message"]["content"]
    if session is not None:
        session.add(VisionCache(tenant_id=tenant_id, document_id=document_id,
                                page=page, prompt_hash=prompt_hash, answer=answer))
        session.commit()
    raw_entries = _parse_json_array(answer)
    filtered = [e for e in raw_entries if _is_qualification_entry(e)]
    _logger.info("[VLM图片判断] doc=%s page=%s asset=%s: API调用完成，原始%d条→过滤后%d条",
                 document_id, page, asset_index, len(raw_entries), len(filtered))
    for e in filtered:
        _logger.debug("[VLM图片判断] 保留条目: name=%s category=%s confidence=%s",
                      e.get("name"), e.get("category"), e.get("confidence"))
    return filtered


def transcribe_image(session, doc, image_bytes: bytes, mime: str,
                     page: int = 1, context_text: str = "") -> str | None:
    """图片级 VLM 转述（M10 D3）：固定 prompt（TRANSCRIBE_PROMPT），
    结果按 (tenant, doc, page, prompt_hash) 复用 VisionCache——重复上传/重建
    命中缓存，不重复烧 API。

    图片文档固定 page=1（gif/tiff 多帧仅转述首帧、仅登记单资产——多帧
    支持留后续）；内嵌图 page=图片序号（与 extract_images 资产 index 一致）。

    context_text：图片周围文本（如所在页的原文片段），非空时使用增强 prompt，
    帮助 VLM 建立图片与文档上下文的关联（如产品图与产品描述的对应关系）。
    上下文改变会改变 prompt_hash，自动生成新缓存条目。

    返回值语义（调用方据此降级）：
    - 视觉 API 未配置 → None（纯图文档保持 pending / 内嵌图段落标注跳过）
    - API 调用失败 → 抛异常（调用方标注「转述失败」，不阻断文档）
    - 成功 → 转述文本（可能命中缓存）
    缓存写入不在此 commit（由调用方事务统一提交，ingest 原子性）。
    """
    if not settings.vision_api_key or not settings.vision_base_url:
        return None
    if context_text.strip():
        prompt = TRANSCRIBE_PROMPT_WITH_CONTEXT.format(
            path=doc.original_name or doc.path,
            context=context_text[:2000])
    else:
        prompt = TRANSCRIBE_PROMPT.format(path=doc.original_name or doc.path)
    prompt_hash = _prompt_hash(prompt)
    cached = (session.query(VisionCache)
              .filter(VisionCache.tenant_id == doc.tenant_id,
                      VisionCache.document_id == doc.id,
                      VisionCache.page == page,
                      VisionCache.prompt_hash == prompt_hash).first())
    if cached:
        return cached.answer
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
    return answer
