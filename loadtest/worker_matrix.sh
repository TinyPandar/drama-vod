#!/usr/bin/env bash
# 同一台机器上「worker 副本数 × FFmpeg 线程数」的转码吞吐（plan/capacity 第 4 步）。环境变量同 run.sh。
#   loadtest/worker_matrix.sh
#   COMBOS="1x0 2x0 4x0" JOBS=12 SECONDS_PER_JOB=30 loadtest/worker_matrix.sh
# COMBOS 每项是「副本数x线程数」，线程数 0 = 不限（ffmpeg 按核数自定，原行为）。每个组合重建 worker，
# 同时上传 JOBS 个同规格片源（720x1280 30 fps，SECONDS_PER_JOB 秒），记每分钟完成数、排队和转码时间、各容器 CPU。
# 结果目录名带 _w<副本>t<线程>。结束后恢复 1 个 worker、线程不限。
set -uo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
JOBS="${JOBS:-12}"; SECS="${SECONDS_PER_JOB:-30}"
for combo in ${COMBOS:-1x0 2x0 3x0 4x0 6x0 8x1 4x2 2x4}; do
  r="${combo%x*}"; t="${combo#*x}"
  WORKER_FFMPEG_THREADS="$t" docker compose up -d --no-deps --force-recreate --scale worker="$r" worker >/dev/null 2>&1
  sleep 10   # 等 worker 连上 MySQL / RabbitMQ
  echo "== workers=$(docker compose ps -q worker | wc -l | tr -d ' ') ffmpeg_threads=$t"
  RUN_TAG="w${r}t${t}" loadtest/run.sh transcode "$JOBS" "$SECS"
done
WORKER_FFMPEG_THREADS= docker compose up -d --no-deps --force-recreate --scale worker=1 worker >/dev/null 2>&1
