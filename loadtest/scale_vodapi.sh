#!/usr/bin/env bash
# vod-api 横向扩展（plan/capacity 第 4 步）：依次缩放到 REPLICAS 里的每个值，经 nginx（upstream vod_api_backend，
# resolve 每 10 秒重新解析、轮询到每个实例）压开播和租户 API。环境变量同 run.sh。
#   loadtest/scale_vodapi.sh                    # 默认 REPLICAS="1 2 3"，VUS_LIST="64 128"，结束后缩回 1
# 结果目录名带 _vodapi<N>；每个实例的 CPU 分别列在 summary.md 里，可看负载是否均匀。
set -uo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
DUR="${DUR:-60s}"

wait_healthy() {  # 所有实例都能从 nginx 容器里直连到
  local n="$1"
  for _ in $(seq 1 90); do
    ok=0
    for ip in $(docker compose ps -q vod-api | xargs -r docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}'); do
      docker compose exec -T nginx wget -q -O /dev/null "http://$ip:8001/api/v1/healthz" 2>/dev/null && ok=$((ok + 1))
    done
    [ "$ok" -ge "$n" ] && return 0
    sleep 2
  done
  echo "warn: only $ok of $n vod-api instances healthy" >&2
}

for n in ${REPLICAS:-1 2 3}; do
  docker compose up -d --no-deps --scale vod-api="$n" vod-api >/dev/null 2>&1
  wait_healthy "$n"
  sleep 15   # nginx 的 resolver valid=10s：等它把新实例解析进 upstream
  echo "== vod-api instances: $(docker compose ps -q vod-api | wc -l | tr -d ' ')"
  for v in ${VUS_LIST:-64 128}; do
    for s in ${SCENARIOS:-play_core tenant_get}; do
      RUN_TAG="vodapi$n" loadtest/run.sh k6 "$s" "$v" "$DUR"
    done
  done
done
docker compose up -d --no-deps --scale vod-api=1 vod-api >/dev/null 2>&1
