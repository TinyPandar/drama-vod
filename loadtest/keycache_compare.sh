#!/usr/bin/env bash
# ApiKeyFilter 缓存的诊断与前后对比（plan/capacity 第 2 步）。环境变量同 run.sh，COMPOSE_FILE 需叠加 loadtest/docker-compose.loadtest.yml。
#   loadtest/keycache_compare.sh
# 1. 诊断：缓存关（ttl=0），直打 vod-api：healthz（不鉴权）/ auth_only（只鉴权）/ tenant_get / play_core；
#    再关掉限流跑一次 auth_only，把「查 Key 表」和「限流 Redis Lua」拆开。
# 2. 对比：缓存开（ttl=5000）同样几组；经 nginx 的 tenant_get / play_core 缓存关 / 开各一次。
# 结束后恢复 ttl=5000、限流开。结果目录名带 _kc0 / _kc0rl0 / _kc5000。
set -uo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
VUS="${VUS:-64}"; DUR="${DUR:-60s}"

recreate() {  # recreate <key-cache-ttl-ms> <ratelimit-enabled>
  LOADTEST_KEY_CACHE_TTL_MS="$1" LOADTEST_RATELIMIT_ENABLED="$2" docker compose up -d --no-deps vod-api >/dev/null 2>&1
  for _ in $(seq 1 60); do
    docker compose exec -T nginx wget -q -O /dev/null http://vod-api:8001/api/v1/healthz 2>/dev/null && break; sleep 2
  done
  sleep 5
}
direct() { LOAD_BASE=http://vod-api:8001 RUN_TAG="$1" loadtest/run.sh k6 "$2" "$VUS" "$DUR"; }
edge()   { RUN_TAG="$1" loadtest/run.sh k6 "$2" "$VUS" "$DUR"; }

recreate 0 true
direct kc0 healthz
for s in auth_only tenant_get play_core; do direct kc0 "$s"; done
for s in tenant_get play_core; do edge kc0 "$s"; done

recreate 0 false
direct kc0rl0 auth_only

recreate 5000 true
for s in auth_only tenant_get play_core; do direct kc5000 "$s"; done
for s in tenant_get play_core; do edge kc5000 "$s"; done
