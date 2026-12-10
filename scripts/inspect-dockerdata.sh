#!/usr/bin/env bash
# 探查 Docker Desktop 数据盘的 data/docker 目录
set -uo pipefail

echo "==> 挂载含 data/docker 的 1T 数据盘"
sudo mkdir -p /mnt/dockerdata
MOUNTED=0
while read -r name size fstype mount; do
  [ "$fstype" = "ext4" ] || continue
  [ -n "$mount" ] && continue
  sudo mount -o ro "$name" /mnt/dockerdata 2>/dev/null || continue
  if [ -d /mnt/dockerdata/data/docker ]; then
    echo "  命中：$name ($size)"
    MOUNTED=1
    break
  fi
  sudo umount /mnt/dockerdata 2>/dev/null
done < <(lsblk -rpno NAME,SIZE,FSTYPE,MOUNTPOINT)
[ "$MOUNTED" -eq 1 ] || { echo "未找到 data/docker 目录"; exit 1; }

ROOT=/mnt/dockerdata/data/docker
echo ""
echo "==> $ROOT 目录结构"
sudo ls -la "$ROOT" | head -60

echo ""
echo "==> Docker data-root 特征目录（overlay2/containers/volumes/image/networks）"
sudo find "$ROOT" -maxdepth 3 -type d \( -name overlay2 -o -name containers -o -name volumes -o -name image -o -name networks \) 2>/dev/null | head -40

echo ""
echo "==> 镜像/容器/卷规模"
for d in overlay2 containers image volumes; do
  if [ -d "$ROOT/$d" ]; then
    echo "  $d: $(sudo ls "$ROOT/$d" 2>/dev/null | wc -l) 项, $(sudo du -sh "$ROOT/$d" 2>/dev/null | cut -f1)"
  fi
done

echo ""
echo "==> daemon.json（看 storage-driver / containerd）"
sudo cat "$ROOT/daemon.json" 2>/dev/null || echo "  无 daemon.json"

echo ""
echo "==> containerd 存储"
sudo find /mnt/dockerdata/data/containerd -maxdepth 2 -type d 2>/dev/null | head -20

echo ""
echo "==> 卸载"
sudo umount /mnt/dockerdata && echo "已卸载"
