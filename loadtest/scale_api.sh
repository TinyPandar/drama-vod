#!/usr/bin/env bash
# api（Demo，兼分片回源）副本数对比：依次把 api 缩放到 REPLICAS 里的每个值，跑 Demo 开播和冷缓存回源。
#   loadtest/scale_api.sh                 # 默认 REPLICAS="1 2 4"，结束后缩回 1
#   REPLICAS="1 3" ONLY="hls_cold" loadtest/scale_api.sh
# 环境变量同 run.sh。结果目录名带 _api<N>。
set -uo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
for n in ${REPLICAS:-1 2 4}; do
  docker compose up -d --no-deps --scale api="$n" api >/dev/null 2>&1
  for _ in $(seq 1 60); do   # 每个副本都起来（/healthz 由 nginx 轮询到）
    up=$(docker compose ps api --format '{{.Status}}' | grep -c '^Up')
    [ "$up" -ge "$n" ] && break; sleep 2
  done
  sleep 20                   # api 启动建表 / 等依赖 + nginx 每 10 秒重新解析，让新副本进到轮询里
  echo "== api replicas: $(docker compose ps api -q | wc -l | tr -d ' ')"
  RUN_TAG="api$n" ONLY="${ONLY:-play_demo hls_cold}" loadtest/baseline.sh
done
docker compose up -d --no-deps --scale api="${API_REPLICAS:-1}" api >/dev/null 2>&1
