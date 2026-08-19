"""M11 后台配置持久化测试：settings 表读写 + DB 覆盖环境变量 + 非法值忽略。"""
import httpx
import pytest

from docspace.config import settings
from docspace.db import get_engine, init_engine, session_scope
from docspace.main import app
from docspace.models import AppSetting, Base
from docspace.seed import seed_demo
from docspace.settings_store import load_settings_from_db, save_settings


@pytest.fixture()
def seeded(tmp_path):
    init_engine(f"sqlite:///{tmp_path}/test.db")
    Base.metadata.create_all(get_engine())
    with session_scope() as session:
        return seed_demo(session)


def _client():
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://localhost:8000")


async def _admin_token(c):
    r = await c.post("/api/admin/login",
                     json={"username": "admin", "password": "admin123"})
    return r.json()["token"]


async def test_put_settings_persists_to_db(seeded):
    """PUT /settings 后配置写入 app_settings 表，重启后可加载。"""
    async with _client() as c:
        token = await _admin_token(c)
        r = await c.put("/api/admin/settings",
                        headers={"Authorization": f"Bearer {token}"},
                        json={"vision_base_url": "http://db-host/v1",
                              "vision_model": "db-vlm",
                              "qualification_recheck_mode": "vlm",
                              "qualification_vlm_fallback": True})
        assert r.status_code == 200
    with session_scope() as session:
        rows = {row.key: row.value for row in session.query(AppSetting).all()}
    assert rows["vision_base_url"] == "http://db-host/v1"
    assert rows["vision_model"] == "db-vlm"
    assert rows["qualification_recheck_mode"] == "vlm"
    assert rows["qualification_vlm_fallback"] == "True"


def test_load_settings_from_db_overrides_env(seeded):
    """DB 中已保存的配置覆盖环境变量（DB 优先）。"""
    # 先写入 DB 记录（模拟上次后台保存）
    save_settings({"vision_base_url": "http://db-host/v1",
                   "vision_api_key": "db-key",
                   "text_model": "db-text"})
    # 模拟重启：内存被环境变量重置后，load 从 DB 恢复
    settings.vision_base_url = "http://env-host/v1"
    settings.vision_api_key = ""
    settings.text_model = "env-text"
    load_settings_from_db()
    assert settings.vision_base_url == "http://db-host/v1"
    assert settings.vision_api_key == "db-key"
    assert settings.text_model == "db-text"


def test_save_rejects_invalid_enum(seeded):
    """非法 qualification_recheck_mode 值被忽略（不落库、不改内存）。"""
    save_settings({"qualification_recheck_mode": "bad-mode"})
    assert settings.qualification_recheck_mode != "bad-mode"
    with session_scope() as session:
        row = session.get(AppSetting, "qualification_recheck_mode")
        assert row is None


def test_load_skips_missing_table(tmp_path):
    """app_settings 表不存在时 load 静默跳过（不抛错，保持环境变量）。"""
    init_engine(f"sqlite:///{tmp_path}/no_settings.db")  # 不建任何表
    settings.vision_base_url = "http://env-host/v1"
    load_settings_from_db()  # 不应抛异常
    assert settings.vision_base_url == "http://env-host/v1"


def test_load_ignores_unknown_keys(seeded):
    """DB 中非白名单键被忽略，不影响 settings。"""
    with session_scope() as session:
        session.add(AppSetting(key="some_unknown_key", value="x"))
    settings.vision_base_url = "http://env-host/v1"
    load_settings_from_db()
    assert settings.vision_base_url == "http://env-host/v1"