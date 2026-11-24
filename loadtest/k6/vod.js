// k6 压测场景（plan/capacity）。由 loadtest/run.sh 在 Compose 网络里的 grafana/k6 容器中运行，经 nginx 打栈：
//
//   SCENARIO=play_core   POST /api/v1/assets/{id}/playback-token        （直接调 Core 开播）
//   SCENARIO=play_demo   GET  /api/episodes/{id}/play                    （经 Demo 开播：Demo → Core，含下一集预签）
//   SCENARIO=tenant_get  GET  /api/v1/assets/{id}                        （租户 API：Key 鉴权 + 限流 + 一次资产读）
//   SCENARIO=hls_hit     随机拉 master / 子列表 / 分片（先预热，期望全部 HIT）
//   SCENARIO=hls_cold    清空缓存后，每个地址只拉一次（期望全部 MISS，回源 FastAPI → MinIO）
//
// 闭环模型：VUS 个虚拟用户不停发请求、没有思考时间，测的是该并发下的最大吞吐和延迟。
// 环境变量：VUS、DURATION（hls_cold 不用）、OUT（摘要 JSON 路径）、API_KEY（缺省开发默认 dev-demo-key）。
import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';
import exec from 'k6/execution';

const BASE = __ENV.BASE || 'http://nginx:8080';
const KEY = __ENV.API_KEY || 'dev-demo-key';
const SCENARIO = __ENV.SCENARIO;
const VUS = parseInt(__ENV.VUS || '16', 10);
const DURATION = __ENV.DURATION || '60s';

const fx = JSON.parse(open('/data/fixtures.json'));
const hls = SCENARIO.startsWith('hls_') ? JSON.parse(open('/data/hls_urls.json')).urls : [];
const cacheStatus = new Counter('cache_status');   // tag: status=HIT/MISS/...

const scenarios = {
  hls_cold: { executor: 'shared-iterations', vus: VUS, iterations: hls.length || 1, maxDuration: '10m' },
};
export const options = {
  scenarios: { main: scenarios[SCENARIO] || { executor: 'constant-vus', vus: VUS, duration: DURATION } },
  summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
  discardResponseBodies: SCENARIO.startsWith('hls_'),
  // 只为让摘要按 tag 拆出子指标（命中 / 未命中计数、按请求类型的延迟），不作为通过条件
  thresholds: SCENARIO.startsWith('hls_') ? {
    'cache_status{status:HIT}': ['count>=0'], 'cache_status{status:MISS}': ['count>=0'],
    'http_req_duration{name:segment}': ['max>=0'], 'http_req_duration{name:playlist}': ['max>=0'],
  } : {},
};

function pick(arr) { return arr[Math.floor(Math.random() * arr.length)]; }

const run = {
  play_core() {
    const id = pick(fx.core_assets);
    const r = http.post(`${BASE}/api/v1/assets/${id}/playback-token`, '{}',
      { headers: { 'X-Api-Key': KEY, 'Content-Type': 'application/json' }, tags: { name: 'playback-token' } });
    check(r, { '200 + token': (x) => x.status === 200 && x.body.indexOf('"token"') >= 0 });
  },
  play_demo() {
    const ep = fx.demo_episodes[0].episode_id;   // 第 1 集：Demo 会为第 1、2 集各向 Core 签一次
    const r = http.get(`${BASE}/api/episodes/${ep}/play`, { tags: { name: 'demo-play' } });
    check(r, { '200 + token': (x) => x.status === 200 && x.body.indexOf('"token"') >= 0 });
  },
  tenant_get() {
    const id = pick(fx.core_assets);
    const r = http.get(`${BASE}/api/v1/assets/${id}`, { headers: { 'X-Api-Key': KEY }, tags: { name: 'asset-get' } });
    check(r, { '200': (x) => x.status === 200 });
  },
  // 诊断：只过 ApiKeyFilter（查 Key 表 + 一次限流），控制器只返回配置，不再读库
  auth_only() {
    const r = http.get(`${BASE}/api/v1/uploads/config`, { headers: { 'X-Api-Key': KEY }, tags: { name: 'auth-only' } });
    check(r, { '200': (x) => x.status === 200 });
  },
  // 诊断：不过鉴权、不读库，量 vod-api（Tomcat + Spring）本身的上限
  healthz() {
    const r = http.get(`${BASE}/api/v1/healthz`, { tags: { name: 'healthz' } });
    check(r, { '200': (x) => x.status === 200 });
  },
  hls_hit() {
    const u = pick(hls);
    const r = http.get(BASE + u, { tags: { name: u.endsWith('.m3u8') ? 'playlist' : 'segment' } });
    check(r, { '200': (x) => x.status === 200 });
    cacheStatus.add(1, { status: r.headers['X-Cache-Status'] || 'none' });
  },
  hls_cold() {
    const u = hls[exec.scenario.iterationInTest];
    const r = http.get(BASE + u, { tags: { name: u.endsWith('.m3u8') ? 'playlist' : 'segment' } });
    check(r, { '200': (x) => x.status === 200 });
    cacheStatus.add(1, { status: r.headers['X-Cache-Status'] || 'none' });
  },
};

export default function () { run[SCENARIO](); }

export function handleSummary(data) {
  const out = {};
  if (__ENV.OUT) out[__ENV.OUT] = JSON.stringify(data, null, 1);
  const d = data.metrics.http_req_duration.values;
  const reqs = data.metrics.http_reqs.values;
  const failed = data.metrics.http_req_failed.values;
  const line = `${SCENARIO} vus=${VUS} reqs=${reqs.count} rps=${reqs.rate.toFixed(1)} ` +
    `p50=${d.med.toFixed(1)}ms p95=${d['p(95)'].toFixed(1)}ms p99=${d['p(99)'].toFixed(1)}ms ` +
    `err=${(failed.rate * 100).toFixed(2)}%\n`;
  out.stdout = line;
  return out;
}
