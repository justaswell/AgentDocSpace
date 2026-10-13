#!/bin/sh
set -e

# 等待 MySQL 就绪（pymysql 探活，不依赖 mysql-client）
echo "等待 MySQL 就绪..."
until python -c "
import pymysql, sys, os
try:
    pymysql.connect(host=os.environ.get('MYSQL_HOST', 'mysql'),
                    port=int(os.environ.get('MYSQL_PORT', 3306)),
                    user=os.environ.get('MYSQL_USER', 'docspace'),
                    password=os.environ['MYSQL_PASSWORD'],
                    database=os.environ['MYSQL_DATABASE'])
except Exception:
    sys.exit(1)
" 2>/dev/null; do
  sleep 2
done
echo "MySQL 就绪"

# 幂等升级（建表/补列/版本记录）
python -m scripts.upgrade

# 启动后端（后台）+ nginx（前台）
# 注意：必须 --workers 1。多个 worker 进程会各自启动一份后台任务
# （APScheduler 每小时 QA 清理、配置周期重载、归集线程），导致定时任务重复执行、
# 归集互斥判断失效——本地开发单进程所以看不出来，云端才会反复出错。
# MCP 工具是同步函数，FastMCP/Starlette 会在线程池里并发执行，
# 单进程即可支撑并发，不需要多 worker。
python -m uvicorn docspace.main:app --host 127.0.0.1 --port 8000 --workers 1 &
MAIN_PID=$!
python -m uvicorn docspace.account_app:app --host 127.0.0.1 --port 8001 --workers 1 &
ACCOUNT_PID=$!
nginx -g "daemon off;" &
NGINX_PID=$!
cleanup() { kill "$MAIN_PID" "$ACCOUNT_PID" "$NGINX_PID" 2>/dev/null || true; }
trap cleanup EXIT INT TERM
# 任一服务退出即退出容器，让编排层重启；防止只剩静态页面但业务已经停止。
while kill -0 "$MAIN_PID" 2>/dev/null && kill -0 "$ACCOUNT_PID" 2>/dev/null && kill -0 "$NGINX_PID" 2>/dev/null; do
  sleep 2
done
exit 1
