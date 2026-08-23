#!/usr/bin/env bash
# ============================================================
# AgentDocSpace 本机开发统一启动脚本
#
# 端口标准（54930 段）：
#   54930  后端（MCP + 管理 API，uvicorn，监听 0.0.0.0）
#   54931  前端（Vite 管理后台，/api /mcp /assets 代理到 54930）
#
# 用法：
#   bash scripts/dev_start.sh            # 启动（幂等：已运行则跳过）
#   bash scripts/dev_start.sh restart    # 完整重启（先停后启）
#   bash scripts/dev_start.sh stop       # 停止全部服务
#   bash scripts/dev_start.sh status     # 查看运行状态与访问地址
# ============================================================
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

BACKEND_PORT=54930
FRONTEND_PORT=54931
LOGDIR="$ROOT/.smoke"
mkdir -p "$LOGDIR"

# ---------- 工具函数 ----------

backend_pids() { ps aux | grep '[u]vicorn docspace.main:app' | grep -v bwrap | awk '{print $2}' || true; }
frontend_pids() { ps aux | grep '[v]ite --host' | grep -v grep | awk '{print $2}' || true; }

port_in_use() { ss -tln 2>/dev/null | grep -q ":$1 "; }

stop_all() {
  local pids
  pids="$(backend_pids) $(frontend_pids)"
  if [ -n "$(echo "$pids" | tr -d ' ')" ]; then
    # shellcheck disable=SC2086
    kill -9 $pids 2>/dev/null || true
    sleep 2
    echo "[stop] 已停止旧进程"
  else
    echo "[stop] 无运行中的服务"
  fi
}

# ---------- 动作分发 ----------

case "${1:-start}" in
  stop)
    stop_all
    exit 0
    ;;
  restart)
    stop_all
    ;;
  status)
    echo "== 端口状态 =="
    port_in_use $BACKEND_PORT && echo "后端  $BACKEND_PORT 运行中" || echo "后端  $BACKEND_PORT 未运行"
    port_in_use $FRONTEND_PORT && echo "前端  $FRONTEND_PORT 运行中" || echo "前端  $FRONTEND_PORT 未运行"
    exit 0
    ;;
  start) ;;
  *)
    echo "用法: $0 [start|restart|stop|status]" >&2
    exit 1
    ;;
esac

# ---------- 1. 依赖检查 ----------

[ -x .venv/bin/uvicorn ] || { echo "[error] 缺少 .venv（依赖未安装），请先执行: python -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2; exit 1; }
[ -d web/node_modules ] || { echo "[error] 缺少 web/node_modules，请先执行: cd web && npm install" >&2; exit 1; }

# ---------- 2. 基础设施检查（MySQL / MinIO） ----------

echo "== 基础设施检查 =="
if ! .venv/bin/python - <<'EOF' 2>/dev/null
import pymysql
pymysql.connect(host='127.0.0.1', user='root', password='root', port=3306, connect_timeout=3).close()
EOF
then
  echo "[error] MySQL(127.0.0.1:3306) 不可达，请先启动（本机服务或 docker compose up -d）" >&2
  exit 1
fi
echo "  MySQL  127.0.0.1:3306  OK"
if ! curl -sf --max-time 3 http://127.0.0.1:9000/minio/health/live >/dev/null; then
  echo "[error] MinIO(127.0.0.1:9000) 不可达，请先启动（本机服务或 docker compose up -d）" >&2
  exit 1
fi
echo "  MinIO  127.0.0.1:9000  OK"

# ---------- 3. 端口占用检查 ----------

if port_in_use $BACKEND_PORT || port_in_use $FRONTEND_PORT; then
  echo "[info] 端口被占用，使用 restart 可先停旧进程再启动（端口不变）"
fi

# ---------- 4. 启动后端（54930） ----------

if port_in_use $BACKEND_PORT; then
  echo "[skip] 后端已运行在 $BACKEND_PORT"
else
  echo "[start] 启动后端 → 0.0.0.0:$BACKEND_PORT（日志 .smoke/backend.log）"
  PYTHONPATH=src nohup .venv/bin/uvicorn docspace.main:app \
    --host 0.0.0.0 --port $BACKEND_PORT >> "$LOGDIR/backend.log" 2>&1 &
fi

# ---------- 5. 启动前端（54931） ----------

if port_in_use $FRONTEND_PORT; then
  echo "[skip] 前端已运行在 $FRONTEND_PORT"
else
  echo "[start] 启动前端 → 0.0.0.0:$FRONTEND_PORT（日志 .smoke/vite.log）"
  (cd web && VITE_API_TARGET="http://localhost:$BACKEND_PORT" \
    nohup npm run dev -- --host 0.0.0.0 --port $FRONTEND_PORT >> "$LOGDIR/vite.log" 2>&1 &)
fi

# ---------- 6. 健康检查（最多等 60s） ----------

echo "== 健康检查 =="
for _ in $(seq 1 60); do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:$BACKEND_PORT/mcp" || true)
  if [ "$code" = "401" ]; then echo "  后端 $BACKEND_PORT  OK（401 = 鉴权拦截，正常）"; break; fi
  sleep 1
done
for _ in $(seq 1 60); do
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:$FRONTEND_PORT/" || true)
  if [ "$code" = "200" ]; then echo "  前端 $FRONTEND_PORT  OK"; break; fi
  sleep 1
done

# ---------- 7. 输出访问地址 ----------

WSL_IP=$(ip -4 addr show eth0 2>/dev/null | grep -oP 'inet \K[0-9.]+' | head -1 || true)
echo ""
echo "==================== 访问地址（端口标准 54930 段） ===================="
echo "  管理后台（本机）     http://localhost:$FRONTEND_PORT"
echo "  管理后台（局域网）   http://<Windows主机IP>:$FRONTEND_PORT   （WSL 内网 IP: ${WSL_IP:-未知}）"
echo "  MCP 端点            http://localhost:$BACKEND_PORT/mcp"
echo "  MCP 端点（局域网）  http://<Windows主机IP>:$BACKEND_PORT/mcp"
echo "========================================================================"
echo ""
echo "[提示] 局域网访问需 Windows 主机 portproxy + 防火墙放行（本机已配置 54930/54931）。"
if grep -qE '^DOCSPACE_PUBLIC_BASE_URL=.*(localhost|127\.0\.0\.1)' .env 2>/dev/null; then
  echo "[警告] .env 中 DOCSPACE_PUBLIC_BASE_URL 指向 localhost——本机直连可用，"
  echo "       但局域网 agent 拿到的图片签名 URL 将无法访问。"
  echo "       如需局域网使用请改为: DOCSPACE_PUBLIC_BASE_URL=http://<Windows主机IP>:$BACKEND_PORT（改后重启）"
fi
echo ""
echo "完成。"
