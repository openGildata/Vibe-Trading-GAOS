#!/usr/bin/env bash
# =============================================================
# Vibe-Trading-GAOS 一键更新/启动脚本（Linux 目标机器）
#
# 用法：
#   bash deploy.sh                       # 自动找脚本同目录下的 vibe-quant-gaos.tar
#   bash deploy.sh /path/to/vibe-quant-gaos.tar
#
# 可选环境变量：
#   PORT=8900      对外端口（容器内固定 8899，默认对外 8899）
#   CONFIG_FILE=... 配置文件（默认脚本上级目录的 config.toml）
#   DATA_DIR=...    本地 SQLite 数据目录（默认脚本上级目录的 data）
#
# 脚本流程：docker load 新镜像 → 删除旧容器 → 按标准参数启动 → 健康检查
# =============================================================
set -e

IMAGE="vibe-quant-gaos"
NAME="vibe-quant-gaos"
PORT="${PORT:-8899}"
TAR="${1:-$(dirname "$0")/vibe-quant-gaos.tar}"
CONFIG_FILE="${CONFIG_FILE:-$(dirname "$0")/../config.toml}"
DATA_DIR="${DATA_DIR:-$(dirname "$0")/../data}"

err() { echo "[错误] $*" >&2; exit 1; }

command -v docker >/dev/null 2>&1 || err "未检测到 docker，请先安装（无权限时加 sudo）"
[ -f "$TAR" ] || err "找不到镜像包：$TAR（可把 tar 路径作为第 1 个参数传入）"
[ -f "$CONFIG_FILE" ] || err "找不到配置文件：$CONFIG_FILE（可用 CONFIG_FILE 指定）"
mkdir -p "$DATA_DIR"

echo "==> [1/4] 加载镜像 $(basename "$TAR") ..."
docker load -i "$TAR" || err "docker load 失败"

echo "==> [2/4] 移除旧容器（不存在则跳过）..."
docker rm -f "$NAME" 2>/dev/null || true

echo "==> [3/4] 启动容器（对外端口 $PORT，日志分片 20MB × 5）..."
RUN_ARGS=(run -d --name "$NAME" --restart unless-stopped
  -p "${PORT}:8899"
  -v "${CONFIG_FILE}:/app/config.toml:ro"
  -v "${DATA_DIR}:/app/data"
  --log-opt max-size=20m --log-opt max-file=5)
echo "    配置 $CONFIG_FILE → /app/config.toml"
echo "    数据 $DATA_DIR → /app/data"
if [ -n "${VQ_TOKEN:-}" ]; then
  RUN_ARGS+=(-e "VQ_TOKEN=$VQ_TOKEN")
  echo "    已开启访问鉴权（VQ_TOKEN）"
fi
docker "${RUN_ARGS[@]}" "$IMAGE" >/dev/null || err "容器启动失败，请执行 docker logs $NAME 查看原因"

echo "==> [4/4] 等待服务就绪 ..."
if command -v curl >/dev/null 2>&1; then
  READY=0
  for _ in $(seq 1 20); do
    if curl -sf "http://127.0.0.1:${PORT}/" >/dev/null 2>&1; then READY=1; break; fi
    sleep 1
  done
  if [ "$READY" = "1" ]; then
    echo "    服务已就绪"
  else
    echo "    20 秒内未就绪（首次启动冷缓存会慢），最近日志："
    docker logs --tail 20 "$NAME" || true
  fi
else
  echo "    未安装 curl，跳过健康检查"
fi

echo
echo "✅ 部署完成"
[ -n "${VQ_TOKEN:-}" ] \
  && echo "   访问：http://<本机IP>:${PORT}/?token=${VQ_TOKEN}" \
  || echo "   访问：http://<本机IP>:${PORT}"
echo "   移动端：http://<本机IP>:${PORT}/m/"
echo "   日志：docker logs -f $NAME"
