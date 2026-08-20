# deploy/ 改动清单（部署必需项）

> 本文档记录 `deploy/` 目录相对 committed HEAD 必须存在的 9 处改动。
> 缺一不可（除 #9 为加速项），直接从 HEAD 重建会得到跑不起来的坏镜像。
> 部署前对照本清单逐条确认，确保工作区已包含全部改动。

---

## 必需改动（8 处）

### 1. Dockerfile — `PYTHONPATH=/app/src`

**改动**：`ENV` 行追加 `PYTHONPATH=/app/src`

**不改会怎样**：`docspace` 包在 `/app/src/docspace`，`WORKDIR` 是 `/app`。无 `PYTHONPATH` 时 `uvicorn docspace.main:app` 找不到包，启动即崩。

**当前状态**：
```dockerfile
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/src
```

---

### 2. Dockerfile — `apt 加 libgl1`

**改动**：`apt-get install` 行追加 `libgl1`

**不改会怎样**：`python:3.13-slim` 不含 `libGL.so.1`，`cv2` import 失败 → `rapidocr_onnxruntime` 整体不可用 → OCR 全链路坏（本次归集效果差的根因）。`libgl1` 经 Depends 拉入 `libgldispatch0`，补齐 cv2 缺的两个 `.so`。

**当前状态**：
```dockerfile
        libgomp1 fonts-noto-cjk libgl1 \
```

**历史教训**：OCR 失败被 `except Exception: ocr_text_str = ""` 静默吞掉，无日志，问题长期不可见。现已补全全链路日志，`docker compose logs docspace | grep 'docspace.qualification'` 可见分支走向。

---

### 3. Dockerfile — `rm -f /etc/nginx/sites-enabled/default`

**改动**：`COPY nginx.conf` 之后加 `RUN rm -f /etc/nginx/sites-enabled/default`

**不改会怎样**：`python:3.13-slim` 的 nginx 包自带 `sites-enabled/default` 默认 server，抢占 80 端口，导致 `/mcp`、`/api` 全返回 404。

**当前状态**：
```dockerfile
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
# 删除 nginx 默认站点模板（避免与 conf.d/default.conf 冲突）
RUN rm -f /etc/nginx/sites-enabled/default
```

---

### 4. entrypoint.sh — MySQL 探活 `mysqladmin` → `pymysql`

**改动**：将 `mysqladmin ping` 替换为 `python -c "import pymysql..."` 探活

**不改会怎样**：`python:3.13-slim` 无 `mysql-client`，`mysqladmin` 命令不存在，容器永远卡在"等待 MySQL 就绪"。

**当前状态**：
```sh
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
```

---

### 5. docker-compose.yml — `build` 指定 context + dockerfile

**改动**：`build: ..` 改为 `build: { context: .., dockerfile: deploy/Dockerfile }`

**不改会怎样**：原 `build: ..` 让 compose 找 `../Dockerfile`（项目根目录），该文件不存在，`compose build` 直接失败。

**当前状态**：
```yaml
    build:
      context: ..
      dockerfile: deploy/Dockerfile
```

---

### 6. docker-compose.yml — 显式传 MYSQL_HOST/PORT/USER/PASSWORD/DATABASE

**改动**：在 docspace 服务的 `environment` 中显式添加 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER`、`MYSQL_PASSWORD`、`MYSQL_DATABASE`

**不改会怎样**：entrypoint 的 pymysql 探活只从环境变量读 `MYSQL_HOST` 等，而原 compose 只给了 `DOCSPACE_DB_URL`（一个拼好的 URL），探活脚本拿不到单独的 host/password → 连不上 → 卡住。

**当前状态**：
```yaml
      MYSQL_HOST: mysql
      MYSQL_PORT: "3306"
      MYSQL_USER: ${MYSQL_USER:-docspace}
      MYSQL_PASSWORD: ${MYSQL_PASSWORD:?必须设置}
      MYSQL_DATABASE: ${MYSQL_DATABASE:-docspace}
```

---

### 7. docker-compose.yml — `DOCSPACE_PUBLIC_BASE_URL` 必填

**改动**：添加 `DOCSPACE_PUBLIC_BASE_URL: ${DOCSPACE_PUBLIC_BASE_URL:?必须设置为公网访问地址}`

**不改会怎样**：资产签名 URL 中的 `public_base_url` 默认 `127.0.0.1`，所有图片加载失败（浏览器访问的是公网 IP，URL 里却是 127.0.0.1）。`:?` 语法确保不设则 compose 直接报错，不会跑到运行时才发现。

**当前状态**：
```yaml
      DOCSPACE_PUBLIC_BASE_URL: ${DOCSPACE_PUBLIC_BASE_URL:?必须设置为公网访问地址}
```

**使用方式**：在 `.env` 文件中添加：
```
DOCSPACE_PUBLIC_BASE_URL=http://<公网IP>:8080
```

---

### 8. nginx.conf — `/assets/` 反代到后端

**改动**：添加 `location /assets/` 块，`proxy_pass` 到 `127.0.0.1:8000`

**不改会怎样**：`/assets/` 请求落到 `location /` 的 `try_files $uri $uri/ /index.html`，返回 `index.html` 而非图片数据。资质详情/文档预览中所有图片破图。

**当前状态**：
```nginx
    location /assets/ {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
```

---

## 改善项（1 处）

### 9. Dockerfile — apt 换清华源 sed

**改动**：`apt-get install` 前加 `sed` 将 `deb.debian.org` 替换为 `mirrors.tuna.tsinghua.edu.cn`

**不改会怎样**：国内官方源慢/易超时，但不影响功能正确性。纯属加速构建。

**当前状态**：
```dockerfile
RUN sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null \
    || sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list 2>/dev/null \
    || true
```

> `2>/dev/null || ... || true` 兼容 Debian trixie 的新旧两种 sources 格式（`debian.sources` 或 `sources.list`），不存在的文件不报错。

---

## 部署前检查清单

```
[ ] #1  Dockerfile: ENV 含 PYTHONPATH=/app/src
[ ] #2  Dockerfile: apt-get install 含 libgl1
[ ] #3  Dockerfile: 有 rm -f /etc/nginx/sites-enabled/default
[ ] #4  entrypoint.sh: 探活用 pymysql（不是 mysqladmin）
[ ] #5  docker-compose.yml: build 指定 context + dockerfile
[ ] #6  docker-compose.yml: 环境变量含 MYSQL_HOST/PORT/USER/PASSWORD/DATABASE
[ ] #7  docker-compose.yml: 环境变量含 DOCSPACE_PUBLIC_BASE_URL（带 :? 校验）
[ ] #8  nginx.conf: 有 location /assets/ proxy_pass
[ ] #9  Dockerfile: apt 换清华源 sed（可选，加速构建）
[ ] .env: DOCSPACE_PUBLIC_BASE_URL=http://<公网IP>:8080
```

## 重建命令

```bash
cd deploy
docker compose up -d --build
```

## 重建后验证

```bash
# ① cv2 + rapidocr import
docker exec deploy-docspace-1 python -c "import cv2, rapidocr_onnxruntime; print('import ok')"

# ② 前端 + MCP 可达
curl -I http://127.0.0.1:8080/ | head -1              # 期望 200
curl -s -X POST http://127.0.0.1:8080/mcp \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <API_KEY>" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"verify","version":"1"}}}'

# ③ 资产图片可达
curl -I http://127.0.0.1:8080/assets/1/1/0001.png?token=test&expires=0 | head -1  # 期望 403（token 无效）而非 200（返回 html）
```
