import json

from sqlalchemy.orm import Session

from docspace.auth import UserContext
from docspace.models import Document, QaPair
from docspace.services import _visible_departments


def _visible_doc_ids(session: Session, user: UserContext) -> set[int]:
    dept_ids = [d.id for d in _visible_departments(session, user)]
    if not dept_ids:
        return set()
    return {d.id for d in session.query(Document).filter(Document.department_id.in_(dept_ids))}


def _bigrams(s: str) -> set[str]:
    s = s.strip()
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else {s}


def _overlap(q1: str, q2: str) -> float:
    """字符 bigram 重叠系数（零 LLM 的词法匹配）。"""
    a, b = _bigrams(q1), _bigrams(q2)
    if not a or not b:
        return 0.0
    return 2 * len(a & b) / (len(a) + len(b))


def record_qa(session: Session, user: UserContext, question: str, doc_ids: list[int],
              answer_summary: str = "", snippet: str = "") -> dict:
    """沉淀问答对：引用的文档须全部在用户可见范围内（权限继承）。

    原则：「有引用 = 权限继承，无引用 = 不允许存在」——doc_ids 为空则拒绝，
    杜绝无权限约束的问答对（空集合权限校验恒通过的跨部门泄密旁路）。
    """
    if not doc_ids:
        raise ValueError("doc_ids 不能为空，问答对必须引用可见文档")
    visible = _visible_doc_ids(session, user)
    if not set(doc_ids) <= visible:
        raise PermissionError("引用的文档超出可见范围，无法记录问答对")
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


def find_qa(session: Session, user: UserContext, question: str,
            threshold: float = 0.3) -> dict:
    """问答对库词法匹配：只命中引用的文档全部可见的问答对；命中计数 +1。

    M10 D9：每个 match 附带 images——命中问答对引用的文档（已过可见性校验）
    查 document_assets 签发短时效访问 URL；无资产 → 空列表。agent 一次调用
    拿「答案 + 图」，展示由 agent skill 完善（管理后台另走 /api/admin/docs/{id}/assets）。
    """
    from docspace.models import DocumentAsset
    from docspace.services import sign_asset_url

    visible = _visible_doc_ids(session, user)
    pairs = session.query(QaPair).filter(QaPair.tenant_id == user.tenant_id).all()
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
        score = _overlap(question, p.question)
        if score >= threshold:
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
