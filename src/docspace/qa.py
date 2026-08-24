import json
import logging
import math

import httpx
from sqlalchemy.orm import Session

from docspace.auth import UserContext
from docspace.config import settings
from docspace.models import Document, QaPair
from docspace.services import _visible_departments

_logger = logging.getLogger("docspace.qa")

# Embedding 语义相似度阈值
RECORD_MERGE_THRESHOLD = 0.85  # record_qa 合并阈值：超过此值视为同一问题
FIND_THRESHOLD_EMBEDDING = 0.5  # find_qa embedding 命中阈值
FIND_THRESHOLD_BIGRAM = 0.3    # find_qa bigram 命中阈值（降级时用）


def _visible_doc_ids(session: Session, user: UserContext) -> set[int]:
    dept_ids = [d.id for d in _visible_departments(session, user)]
    if not dept_ids:
        return set()
    return {d.id for d in session.query(Document).filter(Document.department_id.in_(dept_ids))}


def _bigrams(s: str) -> set[str]:
    s = s.strip()
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else {s}


def _overlap(q1: str, q2: str) -> float:
    """字符 bigram 重叠系数（零 LLM 的词法匹配，降级用）。"""
    a, b = _bigrams(q1), _bigrams(q2)
    if not a or not b:
        return 0.0
    return 2 * len(a & b) / (len(a) + len(b))


# ---------- Embedding 语义检索 ----------

def _embedding_available() -> bool:
    """检查 embedding API 是否已配置。"""
    return bool(settings.embedding_api_key and settings.embedding_base_url)


def _compute_embedding(text: str) -> list[float] | None:
    """调用 embedding API 计算向量（OpenAI 兼容端点）。
    返回 float 列表；API 不可用或调用失败时返回 None（降级 bigram）。"""
    if not _embedding_available():
        return None
    try:
        resp = httpx.post(
            f"{settings.embedding_base_url.rstrip('/')}/embeddings",
            headers={"Authorization": f"Bearer {settings.embedding_api_key}"},
            json={"model": settings.embedding_model, "input": text},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        return data["data"][0]["embedding"]
    except Exception as e:
        _logger.warning("[QA] embedding 计算失败，降级 bigram: %s", e)
        return None


def _cosine_similarity(v1: list[float], v2: list[float]) -> float:
    """余弦相似度。"""
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    dot = sum(a * b for a, b in zip(v1, v2))
    norm1 = math.sqrt(sum(a * a for a in v1))
    norm2 = math.sqrt(sum(b * b for b in v2))
    if norm1 == 0 or norm2 == 0:
        return 0.0
    return dot / (norm1 * norm2)


def _serialize_embedding(vec: list[float]) -> str:
    return json.dumps(vec)


def _deserialize_embedding(s: str | None) -> list[float] | None:
    if not s:
        return None
    try:
        return json.loads(s)
    except (json.JSONDecodeError, TypeError):
        return None


# ---------- record_qa ----------

def record_qa(session: Session, user: UserContext, question: str, doc_ids: list[int],
              answer_summary: str = "", snippet: str = "") -> dict:
    """沉淀问答对：引用的文档须全部在用户可见范围内（权限继承）。

    原则：「有引用 = 权限继承，无引用 = 不允许存在」——doc_ids 为空则拒绝，
    杜绝无权限约束的问答对（空集合权限校验恒通过的跨部门泄密旁路）。

    M18: embedding 可用时，先用余弦相似度找已存在的近似问答对（阈值 0.85），
    找到则合并（doc_ids 取并集，answer_summary/snippet 取非空较长者，hit_count 累加），
    未找到则新建并存储 embedding。embedding 不可用时保持旧逻辑（精确字符串匹配）。
    """
    if not doc_ids:
        raise ValueError("doc_ids 不能为空，问答对必须引用可见文档")
    visible = _visible_doc_ids(session, user)
    if not set(doc_ids) <= visible:
        raise PermissionError("引用的文档超出可见范围，无法记录问答对")

    # embedding 链路：语义近似合并
    emb = _compute_embedding(question) if _embedding_available() else None
    if emb is not None:
        pairs = session.query(QaPair).filter(QaPair.tenant_id == user.tenant_id).all()
        best_pair = None
        best_score = 0.0
        for p in pairs:
            p_emb = _deserialize_embedding(p.embedding)
            if p_emb is None:
                # 存量数据无 embedding，用 bigram 兜底比较
                score = _overlap(question, p.question)
            else:
                score = _cosine_similarity(emb, p_emb)
            if score > best_score:
                best_score = score
                best_pair = p
        if best_pair is not None and best_score >= RECORD_MERGE_THRESHOLD:
            # 合并到已存在的近似问答对
            existing_ids = set(json.loads(best_pair.doc_ids)) if best_pair.doc_ids else set()
            merged_ids = sorted(existing_ids | set(doc_ids))
            best_pair.doc_ids = json.dumps(merged_ids)
            if len(answer_summary) > len(best_pair.answer_summary or ""):
                best_pair.answer_summary = answer_summary
            if len(snippet) > len(best_pair.snippet or ""):
                best_pair.snippet = snippet
            best_pair.hit_count += 1
            session.commit()
            return {"ok": True, "question": best_pair.question, "merged": True}
        # 未找到近似项 → 新建
        pair = QaPair(tenant_id=user.tenant_id, question=question,
                      doc_ids=json.dumps(doc_ids), answer_summary=answer_summary,
                      snippet=snippet, embedding=_serialize_embedding(emb))
        session.add(pair)
        session.commit()
        return {"ok": True, "question": question}

    # bigram 降级链路：精确字符串匹配（旧逻辑）
    pair = (session.query(QaPair)
            .filter(QaPair.tenant_id == user.tenant_id, QaPair.question == question).first())
    if pair is None:
        pair = QaPair(tenant_id=user.tenant_id, question=question,
                      doc_ids=json.dumps(doc_ids), answer_summary=answer_summary,
                      snippet=snippet)
        session.add(pair)
    else:
        pair.doc_ids = json.dumps(doc_ids)
        pair.answer_summary = answer_summary
        pair.snippet = snippet
    session.commit()
    return {"ok": True, "question": question}


# ---------- find_qa ----------

def find_qa(session: Session, user: UserContext, question: str,
            threshold: float = 0.3) -> dict:
    """问答对库语义匹配：只命中引用的文档全部可见的问答对；命中计数 +1。

    M18: embedding 可用时，用余弦相似度替代 bigram（阈值 0.5）；
    embedding 不可用时降级回 bigram Dice 系数（阈值 0.3）。
    存量数据懒加载：首次被检索到且 embedding 可用时补算 embedding。

    M10 D9：每个 match 附带 images——命中问答对引用的文档（已过可见性校验）
    查 document_assets 签发短时效访问 URL；无资产 → 空列表。agent 一次调用
    拿「答案 + 图」，展示由 agent skill 完善（管理后台另走 /api/admin/docs/{id}/assets）。
    """
    from docspace.models import DocumentAsset
    from docspace.services import sign_asset_url

    visible = _visible_doc_ids(session, user)
    pairs = session.query(QaPair).filter(QaPair.tenant_id == user.tenant_id).all()

    # embedding 链路
    query_emb = _compute_embedding(question) if _embedding_available() else None
    use_embedding = query_emb is not None

    matches = []
    for p in pairs:
        try:
            doc_ids = set(json.loads(p.doc_ids))
        except json.JSONDecodeError:
            continue
        if not doc_ids:
            continue  # 存量脏数据兜底：无引用问答对不参与命中（防查询绕过）
        if not doc_ids <= visible:
            continue  # 权限继承：问答对引用的文档须全部可见

        if use_embedding:
            p_emb = _deserialize_embedding(p.embedding)
            if p_emb is None:
                # 懒加载：存量数据首次被检索到时补算 embedding
                p_emb = _compute_embedding(p.question)
                if p_emb is not None:
                    p.embedding = _serialize_embedding(p_emb)
                else:
                    p_emb = []
            score = _cosine_similarity(query_emb, p_emb) if p_emb else 0.0
            hit = score >= FIND_THRESHOLD_EMBEDDING
        else:
            # bigram 降级
            score = _overlap(question, p.question)
            hit = score >= threshold

        if hit:
            p.hit_count += 1
            assets = (session.query(DocumentAsset)
                      .filter(DocumentAsset.document_id.in_(doc_ids))
                      .order_by(DocumentAsset.document_id, DocumentAsset.index).all())
            matches.append({
                "question": p.question,
                "answer_summary": p.answer_summary,
                "doc_ids": sorted(doc_ids),
                "snippet": p.snippet,
                "hit_count": p.hit_count,
                "score": round(score, 3),
                "images": [sign_asset_url(a) for a in assets],
            })
    session.commit()
    matches.sort(key=lambda m: -m["score"])
    return {"question": question, "matches": matches}
