"""交付包静态校验：compose YAML 可解析、Dockerfile 关键指令、env 占位符。"""
from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"


def test_compose_parses_and_has_three_services():
    data = yaml.safe_load((DEPLOY / "docker-compose.yml").read_text(encoding="utf-8"))
    assert set(data["services"]) == {"mysql", "minio", "docspace"}
    # docspace 依赖 mysql/minio 健康检查
    assert "mysql" in data["services"]["docspace"]["depends_on"]
    assert "minio" in data["services"]["docspace"]["depends_on"]


def test_compose_env_requires_secrets():
    text = (DEPLOY / "docker-compose.yml").read_text(encoding="utf-8")
    assert "${MYSQL_PASSWORD:?必须设置}" in text or "${MYSQL_PASSWORD:?}" in text
    assert "DOCSPACE_ADMIN_SECRET" in text


def test_dockerfile_multi_stage_and_entrypoint():
    text = (DEPLOY / "Dockerfile").read_text(encoding="utf-8")
    assert text.count("FROM ") >= 2  # 多阶段
    assert 'CMD ["/entrypoint.sh"]' in text
    assert "ripgrep" in text and "poppler-utils" in text and "libreoffice" in text
    assert "nginx" in text


def test_env_example_has_placeholders():
    text = (DEPLOY / ".env.example").read_text(encoding="utf-8")
    assert "CHANGE_ME" in text
    assert "DOCSPACE_ADMIN_SECRET" in text


def test_nginx_proxies_api_and_mcp():
    text = (DEPLOY / "nginx.conf").read_text(encoding="utf-8")
    assert "location /api/" in text
    assert "location /mcp" in text
    assert "try_files" in text
    assert "client_max_body_size 0" in text


def test_nginx_splits_admin_console_from_mcp():
    """方案甲：管理后台与 MCP 拆端口——公网 80 只代理 /mcp 与 /assets，
    后台 SPA+/api 移到 8081（compose 默认仅绑宿主机回环）。"""
    text = (DEPLOY / "nginx.conf").read_text(encoding="utf-8")
    assert text.count("server {") == 3
    # 公网（容器内 80）server：有 MCP，无 /api 代理，其余路径 404
    mcp_server = text[text.index("server {"):text.index("server {", text.index("server {") + 1)]
    assert "listen 80" in mcp_server
    assert "location /mcp" in mcp_server
    assert "location /assets/" in mcp_server
    assert "location /api/" not in mcp_server
    assert "return 404" in mcp_server
    # 管理后台 server（8081）：SPA + /api + 图片预览
    admin_start = text.index("listen 8081")
    admin_server = text[admin_start:text.index("listen 8082")]
    assert "location /api/" in admin_server
    assert "try_files" in admin_server
    assert "location /assets/" in admin_server
    # 用户自助站 server（8082）
    user_server = text[text.index("listen 8082"):]
    assert "try_files" in user_server


def test_entrypoint_runs_upgrade_and_uvicorn():
    text = (DEPLOY / "entrypoint.sh").read_text(encoding="utf-8")
    assert "scripts.upgrade" in text
    assert "uvicorn" in text
    assert "nginx" in text
