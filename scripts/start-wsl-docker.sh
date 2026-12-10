#!/usr/bin/env bash
# 本地 Docker 部署 weber 平台全部服务（WSL2 / Docker Desktop + Git Bash 均可用）
# 用法：bash scripts/start-wsl-docker.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
cd "$ROOT_DIR"

echo "==> 启动 weber 平台容器（首次会拉取/构建镜像，耗时较长）"
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build --wait

echo ""
echo "==> 容器状态"
docker compose -f docker-compose.yml -f docker-compose.local.yml ps

echo ""
echo "==> 后端健康检查"
for i in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8000/api/health >/dev/null 2>&1; then
    echo "后端已就绪：http://127.0.0.1:8000/api/health"
    break
  fi
  if [ "$i" -eq 30 ]; then
    echo "后端 30 次探测仍未就绪，请查看日志：docker compose logs backend"
    exit 1
  fi
  sleep 2
done

echo ""
echo "平台入口：http://127.0.0.1:5173"
