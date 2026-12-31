# syntax=docker/dockerfile:1
#
# Vibe-Trading-GAOS 单镜像：后端、PC 前端与移动端前端全部内置。
# 业务数据与行情缓存存本地 SQLite（/app/data），挂载卷即可持久化。
#
# 所有地址与凭据集中在 config.toml；也可用 VQ_* 环境变量覆盖。
# 镜像内不保存任何密钥。示例见 docker-compose.yml 与 config.toml。

# ── 1. 构建移动端（Vite + Vue 3）──────────────────────────────
FROM node:22-slim AS mobile-build

WORKDIR /build/mobile
COPY mobile/package.json mobile/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY mobile/ ./

# 移动端与后端同源挂载在 /m/
ARG VITE_BASE=/m/
ENV VITE_BASE=${VITE_BASE}
RUN npm run build

# ── 2. 运行时镜像 ─────────────────────────────────────────────
FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai \
    VQ_HOST=0.0.0.0 \
    VQ_PORT=8899

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static
COPY strategies ./strategies
COPY config.toml run.py reset_data.py ./
COPY --from=mobile-build /build/mobile/dist ./mobile_dist

RUN mkdir -p /app/data

EXPOSE 8899

# 用根路径探测：/api/* 在配置 VQ_TOKEN 后会要求鉴权，不适合做健康检查
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8899/', timeout=3).status == 200 else 1)"

CMD ["python", "run.py"]
