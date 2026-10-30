"""真实环境守卫和隔离管理员夹具，所有清理均依据本次记录的 ID。"""

import os
from pathlib import Path

from sqlalchemy.engine import make_url

from docspace.admin_auth import create_token
from docspace.config import settings

MANAGER_PASSWORD = "Treetop!Manager98760"


def validate_remote_environment():
    url = make_url(settings.db_url)
    assert url.get_backend_name() == "mysql" and url.database == "docspacemac"
    assert not settings.use_local_storage and settings.minio_bucket == "test"
    desktop = Path("/Users/csz/Desktop/环境配置整理.md")
    if desktop.exists():
        current = desktop.read_text()
        assert (
            url.host in current and url.password in current and settings.minio_endpoint in current
        )
    else:
        assert os.environ.get("DOCSPACE_RUN_REMOTE_TESTS") == "true", "需明确配置远端测试环境"
    assert settings.minio_key_prefix, "必须使用项目独立对象前缀"


def administrator_headers(env):
    return {
        "Authorization": "Bearer "
        + create_token(
            env["admin_id"],
            env["tenant"],
            "admin",
            settings.admin_secret,
            env.get("admin_version", 0),
        )
    }


def create_manager(env, departments=None, suffix="manager"):
    body = {
        "username": env["prefix"] + "_" + suffix,
        "role": "dept_admin",
        "password": MANAGER_PASSWORD,
        "department_ids": departments or [env["target"]],
    }
    response = env["client"].post("/api/admin/users", headers=administrator_headers(env), json=body)
    assert response.status_code == 200, response.text
    manager = response.json()["user"]
    manager["headers"] = {
        "Authorization": "Bearer "
        + create_token(manager["id"], env["tenant"], "dept_admin", settings.admin_secret)
    }
    return manager
