#!/usr/bin/env bash
# 单机基线矩阵（plan/capacity 第 1 步）。前提：栈已起好、loadtest/run.sh fixtures 已跑过；环境变量同 run.sh。
#   loadtest/baseline.sh            # 全部场景，约 40 分钟
#   ONLY="play_core play_demo" loadtest/baseline.sh
# 经 nginx 的是产品路径；direct_* 绕过 nginx 直打 vod-api:8001，只用来区分「vod-api 本身」和「nginx 这一层」的上限。
set -uo pipefail
cd "$(dirname "$0")/.."
DUR="${DUR:-60s}"
want() { [ -z "${ONLY:-}" ] || [[ " $ONLY " == *" $1 "* ]]; }
for v in 16 64; do want play_core  && loadtest/run.sh k6 play_core  "$v" "$DUR"; done
for v in 16 64; do want play_demo  && loadtest/run.sh k6 play_demo  "$v" "$DUR"; done
for v in 16 64; do want tenant_get && loadtest/run.sh k6 tenant_get "$v" "$DUR"; done
for v in 16 64; do want direct && LOAD_BASE=http://vod-api:8001 loadtest/run.sh k6 tenant_get "$v" "$DUR"; done
for v in 16 64; do want direct && LOAD_BASE=http://vod-api:8001 loadtest/run.sh k6 play_core  "$v" "$DUR"; done
for v in 16 64 256; do want hls_hit && loadtest/run.sh k6 hls_hit "$v" "$DUR"; done
for v in 16 64; do want hls_cold && PASSES="${PASSES:-3}" loadtest/run.sh k6 hls_cold "$v"; done
want transcode && loadtest/run.sh transcode 8 30
exit 0
