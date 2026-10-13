#!/usr/bin/env bash
# 管理/MCP 54930，管理前端 54931，独立普通用户站点 54933（可配置）。
set -euo pipefail
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"
exec "$PROJECT_ROOT/.venv/bin/python" -m scripts.dev_server "${1:-start}"
