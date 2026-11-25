#!/usr/bin/env bash
# 多实例共享限流额度验证（plan/capacity 第 4 步）。环境变量同 run.sh。
#   loadtest/ratelimit_share.sh            # 默认 REPLICAS="1 3"，租户额度 50 rps / 突发 200，32 并发压 30 秒
# 用真实的默认额度（不叠压测的大额度）重建 vod-api。额度在 Redis 里共享时，不管几个实例，放行数都应接近
# 突发 + 速率 × 时长 = 200 + 50 × 30 = 1700；如果每个实例各算各的，3 个实例会放行约 3 倍。
# 另外从每个实例的 /actuator/prometheus 读它自己返回了多少 200 / 429，证明请求确实分到了每个实例。
# 结束后按压测额度（loadtest/docker-compose.loadtest.yml 的默认）恢复 1 个实例。
set -uo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
ROOT_HOST="$(pwd -W 2>/dev/null || pwd)"
RPS="${RL_RPS:-50}"; BURST="${RL_BURST:-200}"; SECS="${RL_SECONDS:-30}"; VUS="${RL_VUS:-32}"
OUTDIR="data/capacity/results/$(date +%Y%m%d-%H%M%S)_ratelimit_share"
mkdir -p "$OUTDIR"

instance_counts() {  # 每个实例：/api/v1/assets/{assetId} 的 200 和 429 次数（进程启动以来）
  for cid in $(docker compose ps -q vod-api); do
    ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$cid")
    docker compose exec -T nginx wget -q -O - "http://$ip:8001/actuator/prometheus" 2>/dev/null \
      | awk -v ip="$ip" '/^http_server_requests_seconds_count/ && /uri="\/api\/v1\/assets\/\{assetId\}"/ {
          s = ($0 ~ /status="200"/) ? "200" : (($0 ~ /status="429"/) ? "429" : "other"); n[s] += $NF }
          END { printf "%s 200=%d 429=%d other=%d\n", ip, n["200"], n["429"], n["other"] }'
  done
}

for n in ${REPLICAS:-1 3}; do
  LOADTEST_TENANT_RPS="$RPS" LOADTEST_TENANT_BURST="$BURST" \
    docker compose up -d --no-deps --force-recreate --scale vod-api="$n" vod-api >/dev/null 2>&1
  for _ in $(seq 1 90); do
    up=0
    for cid in $(docker compose ps -q vod-api); do
      ip=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$cid")
      docker compose exec -T nginx wget -q -O /dev/null "http://$ip:8001/api/v1/healthz" 2>/dev/null && up=$((up + 1))
    done
    [ "$up" -ge "$n" ] && break; sleep 2
  done
  sleep 15   # nginx 重新解析 + 桶满（突发 / 速率 = 4 秒）
  docker run --rm --network "${COMPOSE_PROJECT_NAME}_default" -v "$ROOT_HOST/loadtest/k6:/scripts:ro" \
    -v "$ROOT_HOST/data/capacity:/data" -e SCENARIO=tenant_get -e VUS="$VUS" -e DURATION="${SECS}s" \
    -e OUT="/data/${OUTDIR#data/capacity/}/k6_vodapi$n.json" grafana/k6:latest run --quiet /scripts/vod.js
  {
    echo "== vod-api x$n, tenant limit ${RPS} rps / burst ${BURST}, ${VUS} VUs x ${SECS}s"
    python - "$OUTDIR/k6_vodapi$n.json" "$RPS" "$BURST" "$SECS" <<'EOF'
import json, sys
d = json.load(open(sys.argv[1])); m = d["metrics"]
ok = int(m["checks"]["values"]["passes"]); total = int(m["http_reqs"]["values"]["count"])
secs = d["state"]["testRunDurationMs"] / 1000
expect = float(sys.argv[3]) + float(sys.argv[2]) * secs
print(f"allowed(200)={ok} rejected={total - ok} total={total} run={secs:.1f}s expected_if_shared~{expect:.0f} ratio={ok / expect:.2f}")
EOF
    instance_counts
  } | tee -a "$OUTDIR/summary.txt"
done
docker compose up -d --no-deps --force-recreate --scale vod-api=1 vod-api >/dev/null 2>&1
