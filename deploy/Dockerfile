# ===== Stage 1: 前端构建 =====
FROM node:20-alpine AS web
WORKDIR /web
COPY web/package.json ./
RUN npm install --registry=https://registry.npmmirror.com
COPY web/ ./
RUN npm run build

# ===== Stage 2: 后端 + 静态托管 =====
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

# 系统依赖：rg（搜索）、poppler-utils（PDF 渲染）、LibreOffice（老格式）、
# libgomp（ONNX Runtime 运行库，RapidOCR 需要）、nginx（静态+反代）
RUN apt-get update && apt-get install -y --no-install-recommends \
        ripgrep poppler-utils libreoffice-writer libreoffice-calc libreoffice-impress nginx \
        libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple

COPY src/ ./src/
COPY scripts/ ./scripts/
COPY --from=web /web/dist ./web/dist

COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY deploy/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 80
CMD ["/entrypoint.sh"]
