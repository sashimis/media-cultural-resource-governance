#!/bin/sh
# 威联通 Qu805 一键热升级 V2.4 并可选激活 Tailscale 零成本校外双轨访问脚本（零 NAS 重启）
set -eu

ROOT="${1:-/share/CACHEDEV1_DATA/MediaLibV2}"
SOCK=$(ls /var/run/docker.sock /var/run/system-docker.sock /share/CACHEDEV1_DATA/.qpkg/container-station/var/run/docker.sock /var/run/container-station/docker.sock 2>/dev/null | head -n 1)
DOCKER="/share/CACHEDEV1_DATA/.qpkg/container-station/bin/docker"

if [ -z "$SOCK" ] || [ ! -x "$DOCKER" ]; then
  echo "未找到 Container Station Docker 运行环境，请在威联通 SSH 下以管理员权限运行。" >&2
  exit 1
fi

export DOCKER_HOST="unix://$SOCK"
echo "[1/3] 重启应用容器（零 NAS 重启，保留 state/ 与 vault/ 全量数据）..."
"$DOCKER" restart arts-medialib-v2-medialib-1
sleep 3
curl -fsS http://127.0.0.1:8090/health && echo ""

if [ "${ENABLE_TAILSCALE:-0}" = "1" ]; then
  echo "[2/3] 启动 Tailscale 侧车网关..."
  cd "$ROOT"
  "$DOCKER" compose -f compose.yaml -f package/compose.tailscale.template.yaml up -d tailscale-gateway
  echo "[3/3] 请按以下日志扫码完成一次 Tailscale 授权，然后执行："
  echo "  DOCKER_HOST=unix://$SOCK $DOCKER exec arts-medialib-v2-tailscale-gateway-1 tailscale funnel --bg http://medialib:8080"
  "$DOCKER" logs --tail 25 arts-medialib-v2-tailscale-gateway-1 || true
else
  echo "[完成] V2.4 热升级已生效。如需启用零成本 Tailscale 校外访问，请附带 ENABLE_TAILSCALE=1 运行本脚本。"
fi
