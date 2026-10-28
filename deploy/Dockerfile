# ===== Stage 1: 前端构建 =====
FROM node:20-alpine AS web
WORKDIR /web
COPY web/package.json ./
RUN npm install --registry=https://registry.npmmirror.com
COPY web/ ./
RUN npm run build && npm run build:account

# ===== Stage 2: 后端 + 静态托管 =====
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/src
WORKDIR /app

# 系统依赖：rg（搜索）、poppler-utils（PDF 渲染）、LibreOffice（老格式 + 矢量图转位图）、
# libgomp（ONNX Runtime 运行库，RapidOCR 需要）、nginx（静态+反代）、
# fonts-noto-cjk（中文字体，PDF 渲染/LibreOffice 转换需要）、
# tzdata（容器时区，否则 UTC 会导致资质有效期判定差 8 小时）、
# libcairo2（cairosvg 渲染 svg → PNG 的原尺寸转换，缺它则退回 LibreOffice）
# 切换 apt 源为清华镜像（加速国内构建）
RUN sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources 2>/dev/null \
    || sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list 2>/dev/null \
    || true
RUN apt-get update && apt-get install -y --no-install-recommends \
        ripgrep poppler-utils libreoffice-writer libreoffice-calc libreoffice-impress nginx \
        libgomp1 fonts-noto-cjk libgl1 tzdata libcairo2 \
    && rm -rf /var/lib/apt/lists/*

# 容器时区（compose 可用 TZ 覆盖）
ENV TZ=Asia/Shanghai

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple

COPY src/ ./src/
COPY scripts/ ./scripts/
COPY --from=web /web/dist ./web/dist
COPY --from=web /web/dist-account ./web/dist-account

COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
# 删除 nginx 默认站点模板（避免与 conf.d/default.conf 冲突）
RUN rm -f /etc/nginx/sites-enabled/default
COPY deploy/entrypoint.sh /entrypoint.sh
# Windows 检出/拷贝可能带 CRLF，会让 shebang 变成 /bin/sh\r 直接 exec 失败，这里统一转 LF
RUN sed -i 's/\r$//' /entrypoint.sh /etc/nginx/conf.d/default.conf && chmod +x /entrypoint.sh

EXPOSE 80
CMD ["/entrypoint.sh"]
