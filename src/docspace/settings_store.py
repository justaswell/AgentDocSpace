"""后台配置持久化（M11）：settings 表 与 settings 内存对象的双向同步。

背景：M11 之前 put_settings 只改内存 settings 单例，重启即失。
本模块提供：
  - load_settings_from_db(): 启动时调用，DB 中已保存的配置覆盖环境变量（DB 优先）；
  - save_settings(updates): 后台保存时写 DB + 同步内存（立即生效 + 重启保留）。
仅持久化后台可改的配置键（vision/llm/text/资质归集模式），其余配置仍走环境变量。
"""
import logging
import threading
import time

from docspace.config import settings
from docspace.db import session_scope

_logger = logging.getLogger("docspace.qualification")
from docspace.models import AppSetting

# 后台可改且需持久化的配置键 → (settings 属性, 类型)
PERSISTED_KEYS: dict[str, tuple[str, type]] = {
    "vision_base_url": ("vision_base_url", str),
    "vision_model": ("vision_model", str),
    "vision_api_key": ("vision_api_key", str),
    "llm_base_url": ("llm_base_url", str),
    "llm_model": ("llm_model", str),
    "llm_api_key": ("llm_api_key", str),
    "text_model": ("text_model", str),
    "qualification_recheck_mode": ("qualification_recheck_mode", str),
    "qualification_vlm_fallback": ("qualification_vlm_fallback", bool),
    # M18: Embedding 配置（QA 语义检索）
    "embedding_base_url": ("embedding_base_url", str),
    "embedding_api_key": ("embedding_api_key", str),
    "embedding_model": ("embedding_model", str),
}


# 枚举字段白名单：值必须在此集合内才接受（非法值忽略，保持原 put_settings 行为）
_ENUM_KEYS: dict[str, set[str]] = {
    "qualification_recheck_mode": {"ocr", "vlm", "off"},
}


def load_settings_from_db() -> None:
    """启动时把 DB 中已保存的配置覆盖到内存 settings（DB 优先于环境变量）。

    仅当 app_settings 表存在时生效（新库未跑 upgrade 前表可能不存在，
    静默跳过，避免启动失败）；表存在但无记录时保持环境变量默认值。
    """
    try:
        with session_scope() as session:
            rows = session.query(AppSetting).all()
    except Exception as e:
        _logger.warning("[配置] 从DB加载配置失败，保持环境变量: %s", e)
        return  # 表不存在/连不上库：保持环境变量配置
    for row in rows:
        key = row.key
        if key not in PERSISTED_KEYS:
            continue
        attr, typ = PERSISTED_KEYS[key]
        try:
            setattr(settings, attr, _coerce(row.value, typ))
        except (TypeError, ValueError) as e:
            _logger.warning("[配置] 跳过非法配置项 key=%s value=%s: %s", row.key, row.value, e)
            continue


def save_settings(updates: dict) -> None:
    """后台保存：写 DB（upsert）并同步内存，保证保存后立即生效。

    updates 中仅处理 PERSISTED_KEYS 内的键（未配置项忽略，保持向后兼容）；
    非法枚举值忽略（保持原 put_settings 行为）；
    写 DB 失败时仍先更新内存（当前会话可用），并向上抛出异常由调用方提示。
    """
    # 统一过滤：仅在 PERSISTED_KEYS 内且（非枚举或枚举值合法）的键才会处理
    accepted = {}
    for key, (attr, typ) in PERSISTED_KEYS.items():
        if key not in updates:
            continue
        raw = updates[key]
        if key in _ENUM_KEYS and raw not in _ENUM_KEYS[key]:
            continue  # 非法枚举值忽略
        accepted[key] = (attr, typ, raw)
    for key, (attr, typ, raw) in accepted.items():
        setattr(settings, attr, _coerce(raw, typ))  # 先改内存（即时生效）
    if not accepted:
        return
    try:
        with session_scope() as session:
            for key, (attr, _typ, _raw) in accepted.items():
                row = session.get(AppSetting, key)
                if row is None:
                    session.add(AppSetting(key=key, value=str(getattr(settings, attr))))
                else:
                    row.value = str(getattr(settings, attr))
            session.commit()  # session_scope 不自动提交，须显式落库
    except Exception:
        raise  # 落库失败：内存已改但重启丢失，交由调用方提示


def _coerce(value, typ: type):
    if typ is bool:
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)
    return typ(value)

def start_settings_reloader(interval: int = 30) -> threading.Thread:
    """M15: 周期从 DB 重载配置（多 worker 配置同步）。

    后台线程每隔 interval 秒调用 load_settings_from_db()，使管理后台保存的
    配置变更在所有 worker 上生效（不需重启）。daemon 线程，随进程退出。
    """
    def _loop():
        while True:
            try:
                time.sleep(interval)
                load_settings_from_db()
            except Exception:
                _logger.warning("[settings] periodic reload failed", exc_info=True)

    t = threading.Thread(target=_loop, name="settings-reloader", daemon=True)
    t.start()
    return t
