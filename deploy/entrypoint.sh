#!/bin/sh
set -e

# 等待 MySQL 就绪
echo "等待 MySQL 就绪..."
until mysqladmin ping -h"${MYSQL_HOST:-mysql}" -P"${MYSQL_PORT:-3306}" \
      -u"${MYSQL_USER:-docspace}" -p"${MYSQL_PASSWORD}" --silent 2>/dev/null; do
  sleep 2
done
echo "MySQL 就绪"

# 幂等升级（建表/补列/版本记录）
python -m scripts.upgrade

# 启动后端（后台）+ nginx（前台）
python -m uvicorn docspace.main:app --host 127.0.0.1 --port 8000 &
nginx -g "daemon off;"
