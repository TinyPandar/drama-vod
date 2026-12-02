#!/usr/bin/env bash
# 压测入口（plan/capacity）。在仓库根目录、栈已起好时运行：
#
#   export COMPOSE_PROJECT_NAME=drama-vod-cap
#   export COMPOSE_FILE=docker-compose.yml:loadtest/docker-compose.loadtest.yml
#   loadtest/run.sh fixtures                    # 一次：上传 24 个 30 秒片源 + Demo 两集，等 READY
#   loadtest/run.sh k6 play_core 64 60s          # 场景 并发 时长
#   loadtest/run.sh k6 hls_cold 64               # 冷缓存：清缓存 → 每个地址拉一次，重复 PASSES 轮
#   loadtest/run.sh transcode 8 30               # 一批 8 个 30 秒片源，上传到 READY
#
# 每次运行写到 data/capacity/results/<时间>_<名字>/：k6 摘要 JSON、docker stats 采样（stats.jsonl）、env.txt（机器与版本），
# 最后用 loadtest/summarize.py 打一行汇总。data/ 被 .gitignore 忽略；要入库的数字由人整理进文档。
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
ROOT_HOST="$(pwd -W 2>/dev/null || pwd)"          # Git Bash 下给 docker -v 用 Windows 路径
: "${COMPOSE_PROJECT_NAME:?set COMPOSE_PROJECT_NAME}"
NET="${COMPOSE_PROJECT_NAME}_default"
K6_IMAGE="${K6_IMAGE:-grafana/k6:latest}"
WARMUP="${WARMUP:-10s}"
PASSES="${PASSES:-5}"
STATS_EVERY="${STATS_EVERY:-2}"
PY="${PYTHON:-python}"
mkdir -p data/capacity/results

new_run() {
  RUN="data/capacity/results/$(date +%Y%m%d-%H%M%S)_$1${RUN_TAG:+_$RUN_TAG}"   # RUN_TAG：区分同场景的不同配置（如 api3）
  mkdir -p "$RUN"
  {
    echo "date: $(date -Iseconds)"
    echo "git: $(git rev-parse --short HEAD) $(git status --porcelain | wc -l | tr -d ' ') dirty files"
    docker info --format 'docker: {{.ServerVersion}} {{.OperatingSystem}} kernel={{.KernelVersion}} cpus={{.NCPU}} mem={{.MemTotal}}'
    echo "k6_image: $K6_IMAGE $(docker image inspect --format '{{index .RepoDigests 0}}' "$K6_IMAGE" 2>/dev/null || true)"
    echo "compose_file: ${COMPOSE_FILE:-docker-compose.yml}"
    docker compose ps --format '{{.Service}} {{.Name}} {{.Status}}'
  } > "$RUN/env.txt"
}

cpu_snap() {  # 各容器 cgroup 累计 CPU 微秒（精确平均核数用它算；docker stats --no-stream 是瞬时样本，会被健康检查之类的突发带偏）
  for c in $(docker compose ps -q); do
    n=$(docker inspect --format '{{.Name}}' "$c"); ts=$(date +%s.%N)
    u=$(docker exec "$c" cat /sys/fs/cgroup/cpu.stat 2>/dev/null | awk '/^usage_usec/{print $2}')
    echo "$1 $ts ${n#/} ${u:-0}"
  done >> "$RUN/cpu.txt"
}

stats_start() {  # 每 STATS_EVERY 秒采一次本项目全部容器的 CPU / 内存
  cpu_snap start
  ( while :; do
      ts=$(date +%s)
      docker stats --no-stream --format '{{json .}}' $(docker compose ps -q) $(docker ps -q --filter name=k6run) 2>/dev/null | sed "s/^/{\"ts\":$ts,\"s\":/; s/\$/}/"
      sleep "$STATS_EVERY"
    done ) > "$RUN/stats.jsonl" &
  STATS_PID=$!
}
stats_stop() { cpu_snap end; kill "$STATS_PID" 2>/dev/null || true; wait "$STATS_PID" 2>/dev/null || true; }

vodload() {
  docker compose run --rm --no-deps -v "$ROOT_HOST/loadtest:/loadtest:ro" -v "$ROOT_HOST/data/capacity:/data" \
    worker python /loadtest/vodload.py "$@"
}

k6() {  # k6 <scenario> <vus> [duration] [out-name]
  docker run --rm --name "${COMPOSE_PROJECT_NAME}-k6run-$RANDOM" --network "$NET" -v "$ROOT_HOST/loadtest/k6:/scripts:ro" -v "$ROOT_HOST/data/capacity:/data" \
    -e BASE="${LOAD_BASE:-http://nginx:8080}" -e SCENARIO="$1" -e VUS="$2" -e DURATION="${3:-60s}" -e OUT="${4:-}" -e API_KEY="${LOAD_API_KEY:-dev-demo-key}" \
    "$K6_IMAGE" run --quiet /scripts/vod.js
}

purge_cache() {
  docker compose exec -T nginx sh -c 'rm -rf /var/cache/nginx/hls/*'
  docker compose restart nginx >/dev/null
  for _ in $(seq 1 30); do docker compose exec -T nginx wget -q -O /dev/null http://127.0.0.1:8080/ && return; sleep 1; done
}

drain() {  # 等 nginx 容器里上一轮留下的 TIME_WAIT 回收（60 秒），保证每轮起点一致；COOLDOWN=0 跳过
  local left
  for _ in $(seq 1 "${COOLDOWN:-90}"); do
    left=$(docker compose exec -T nginx sh -c 'awk "NR>1 && \$4==\"06\"" /proc/net/tcp | wc -l' 2>/dev/null | tr -d '\r ')
    [ "${left:-0}" -lt 100 ] && return
    sleep 1
  done
  echo "warn: nginx still has ${left} TIME_WAIT sockets" >&2
}

case "${1:-}" in
  fixtures)
    vodload fixtures --assets "${2:-24}" --seconds "${3:-30}" ;;
  urls)
    vodload urls ;;
  k6)
    sc="$2"; vus="$3"; dur="${4:-60s}"
    new_run "${sc}_${vus}"
    if [[ "$sc" == hls_* ]]; then vodload urls > "$RUN/urls.log"; fi
    if [[ "$sc" == hls_cold ]]; then
      stats_start
      for p in $(seq 1 "$PASSES"); do
        purge_cache
        k6 hls_cold "$vus" "" "/data/${RUN#data/capacity/}/k6_pass$p.json" | tee -a "$RUN/k6.txt"
      done
      stats_stop
    else
      drain
      [[ "$sc" == hls_hit ]] && k6 hls_hit 8 "$WARMUP" >/dev/null       # 预热：把所有地址拉进缓存
      k6 "$sc" "$vus" "$WARMUP" > /dev/null                              # 同并发预热，丢弃结果（JIT、连接池）
      drain
      stats_start
      k6 "$sc" "$vus" "$dur" "/data/${RUN#data/capacity/}/k6.json" | tee "$RUN/k6.txt"
      stats_stop
    fi
    "$PY" loadtest/summarize.py "$RUN" | tee "$RUN/summary.md" ;;
  transcode)
    new_run "transcode_${2:-8}x${3:-30}s"
    stats_start
    vodload transcode --count "${2:-8}" --seconds "${3:-30}" --name "${RUN#data/capacity/}/transcode" | tee "$RUN/transcode.txt" || true
    stats_stop
    "$PY" loadtest/summarize.py "$RUN" | tee "$RUN/summary.md" ;;
  *)
    sed -n '2,12p' "$0"; exit 2 ;;
esac
