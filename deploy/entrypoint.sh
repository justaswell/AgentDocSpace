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
                    password=os.environ['MYSQL_PASSWORD'])
except Exception:
    sys.exit(1)
" 2>/dev/null; do
  sleep 2
done
echo "MySQL 就绪"

# 幂等升级（建表/补列/版本记录）
python -m scripts.upgrade

# 启动后端（后台）+ nginx（前台）
python -m uvicorn docspace.main:app --host 127.0.0.1 --port 8000 --workers 2 &
nginx -g "daemon off;"
