"""QA 问答对定时清理（M18）：LLM 识别重复问答对并合并 + APScheduler 定时调度。

合并策略：
  1. 取租户全量 QaPair，构造 prompt 让 LLM 判断哪些问题语义重复
  2. LLM 返回 JSON 合并指令（每组重复 → 主记录 id + 待删除 id 列表）
  3. 执行合并：主记录的 doc_ids 取并集、answer_summary 取最长、hit_count 累加，
     冗余记录删除
  4. LLM 不可用或解析失败 → 安全降级（不合并，仅日志告警）

调度：APScheduler BackgroundScheduler 每小时执行一次，遍历所有租户。
"""
import json
import logging
import re

import httpx
from sqlalchemy.orm import Session

from docspace.config import settings
from docspace.db import session_scope
from docspace.models import QaPair, Tenant

_logger = logging.getLogger("docspace.qa_cleanup")

# LLM prompt：让模型判断哪些问题语义重复并输出合并指令
CLEANUP_PROMPT = (
    "以下是一个问答对库中的问题列表（每行格式: id. question）。"
    "请判断哪些问题在语义上是重复的（不同措辞但问的是同一件事）。"
    "将重复的问题分到同一组，每组选一个问题最完整/最清晰的作为主记录（keeper），其余标记为待合并。\n\n"
    "问题列表：\n{questions}\n\n"
    '请仅输出 JSON 数组，每个元素代表一组重复问题：\n'
    '[{{"keeper": <主记录id>, "merge": [<待合并id列表>]}}]\n'
    "如果没有任何重复，输出空数组 []。"
)


def _get_llm_config() -> tuple[str, str, str] | None:
    """返回 (base_url, api_key, model)；LLM 未配置则返回 None。"""
    api_key = settings.llm_api_key or settings.vision_api_key
    base_url = (settings.llm_base_url or settings.vision_base_url).rstrip("/")
    model = settings.llm_model or settings.text_model
    if not api_key or not base_url:
        return None
    return base_url, api_key, model


def _parse_json_array(answer: str) -> list[dict]:
    """从模型回答提取 JSON 数组（容错：裸对象包一层）。"""
    m = re.search(r"\[.*\]", answer, re.S)
    if m:
        try:
            v = json.loads(m.group(0))
            if isinstance(v, list):
                return [x for x in v if isinstance(x, dict)]
        except Exception:
            pass
    # 裸对象兼容
    m2 = re.search(r"\{.*\}", answer, re.S)
    if m2:
        try:
            d = json.loads(m2.group(0))
            if isinstance(d, dict):
                return [d]
        except Exception:
            pass
    return []


def cleanup_qa(session: Session, tenant_id: int) -> dict:
    """对指定租户的问答对执行 LLM 去重合并。

    返回 {"ok": bool, "merged_groups": int, "deleted": int, "error": str|None}。
    LLM 不可用或解析失败时返回 ok=False 且不修改任何数据。
    """
    llm = _get_llm_config()
    if llm is None:
        return {"ok": False, "merged_groups": 0, "deleted": 0,
                "error": "LLM 未配置，跳过合并"}
    base_url, api_key, model = llm

    pairs = session.query(QaPair).filter(QaPair.tenant_id == tenant_id).all()
    if len(pairs) < 2:
        return {"ok": True, "merged_groups": 0, "deleted": 0, "error": None}

    # 构造问题列表
    lines = [f"{p.id}. {p.question}" for p in pairs]
    prompt = CLEANUP_PROMPT.format(questions="\n".join(lines))

    try:
        resp = httpx.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={"model": model, "messages": [{"role": "user", "content": prompt}],
                  "temperature": 0},
            timeout=60,
        )
        resp.raise_for_status()
        answer = resp.json()["choices"][0]["message"]["content"]
    except Exception as e:
        _logger.warning("[QA清理] LLM 调用失败，跳过: %s", e)
        return {"ok": False, "merged_groups": 0, "deleted": 0,
                "error": f"LLM 调用失败: {e}"}

    groups = _parse_json_array(answer)
    if not groups:
        _logger.info("[QA清理] 租户 %s: 无重复问答对", tenant_id)
        return {"ok": True, "merged_groups": 0, "deleted": 0, "error": None}

    # 构建 id → QaPair 映射
    pair_map = {p.id: p for p in pairs}
    deleted_count = 0
    merged_groups = 0

    for group in groups:
        keeper_id = group.get("keeper")
        merge_ids = group.get("merge", [])
        if not keeper_id or not merge_ids:
            continue
        if keeper_id not in pair_map:
            continue
        keeper = pair_map[keeper_id]
        for mid in merge_ids:
            if mid == keeper_id or mid not in pair_map:
                continue
            victim = pair_map[mid]
            # 合并 doc_ids（取并集）
            try:
                k_ids = set(json.loads(keeper.doc_ids)) if keeper.doc_ids else set()
            except json.JSONDecodeError:
                k_ids = set()
            try:
                v_ids = set(json.loads(victim.doc_ids)) if victim.doc_ids else set()
            except json.JSONDecodeError:
                v_ids = set()
            merged = sorted(k_ids | v_ids)
            keeper.doc_ids = json.dumps(merged)
            # answer_summary 取较长者
            if len(victim.answer_summary or "") > len(keeper.answer_summary or ""):
                keeper.answer_summary = victim.answer_summary
            # snippet 取较长者
            if len(victim.snippet or "") > len(keeper.snippet or ""):
                keeper.snippet = victim.snippet
            # hit_count 累加
            keeper.hit_count += victim.hit_count
            # 删除冗余记录
            session.delete(victim)
            deleted_count += 1
        merged_groups += 1

    session.commit()
    _logger.info("[QA清理] 租户 %s: 合并 %d 组，删除 %d 条冗余",
                 tenant_id, merged_groups, deleted_count)
    return {"ok": True, "merged_groups": merged_groups, "deleted": deleted_count,
            "error": None}


def cleanup_all_tenants() -> list[dict]:
    """遍历所有租户执行 QA 合并清理。"""
    results = []
    with session_scope() as session:
        tenants = session.query(Tenant).all()
        tenant_ids = [t.id for t in tenants]
    for tid in tenant_ids:
        with session_scope() as session:
            result = cleanup_qa(session, tid)
            result["tenant_id"] = tid
            results.append(result)
    return results


# ---------- APScheduler 定时调度 ----------

_scheduler = None


def start_qa_cleanup_scheduler() -> None:
    """启动 QA 定时清理调度器（每小时执行一次，daemon 线程）。"""
    global _scheduler
    if _scheduler is not None:
        return
    try:
        from apscheduler.schedulers.background import BackgroundScheduler

        _scheduler = BackgroundScheduler(daemon=True)
        _scheduler.add_job(
            cleanup_all_tenants,
            "interval",
            hours=1,
            id="qa_cleanup",
            replace_existing=True,
        )
        _scheduler.start()
        _logger.info("[QA清理] 定时调度器已启动（每小时执行）")
    except ImportError:
        _logger.warning("[QA清理] APScheduler 未安装，跳过定时调度")


def stop_qa_cleanup_scheduler() -> None:
    """停止定时清理调度器（测试用）。"""
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
