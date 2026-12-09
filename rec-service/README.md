# rec-service — 推荐域服务

独立进程（Python 3.12 + FastAPI），推荐单位是**剧**，不是集。同剧下一集仍由 Demo 自己做（`ep_no + 1`）；
rec 只负责首页、相关推荐、以及「看完一部剧之后换一部」。

- 只写自己的库 `rec`（`rec_*` 表），不碰 `vod` 的业务表。
- 复用同一个 Redis / RabbitMQ，但只用 `rec:` 前缀的 key 和自己的 `rec.events` 交换机。
- 播放链路（play token / HLS / AES key）与它零依赖：rec 挂了不影响开播。
- 决策记录见 [`docs/decisions.md`](../docs/decisions.md)「2026-12-06 新增推荐域服务，不拆 Core」。

## 流程

```
Demo (api/) ──目录 upsert──▶ rec_drama_doc
            ──行为事件────▶ rec_behavior_event  ──离线任务──▶ rec_heat / rec_i2i / rec_user_profile
                                                        │
                                                    Redis rec:*
                                                        │
Demo (api/) ──POST /v1/recommend──▶ 召回(并行) → 合并去重 → 加权排序 → 重排(多样性/疲劳/已完成) → 响应
```

召回通道（都是 drama_id）：

| 通道 | 数据 | 说明 |
|---|---|---|
| R1 Hot | `rec:heat` ZSET | 行为加权热度（完成 / 解锁权重大于开播），离线衰减 |
| R2 New | `rec:new` ZSET | ONLINE 剧按 `published_at`；缺失时按 `drama_id` 倒序 |
| R3 I2I | `rec:i2i:{drama}` ZSET | 离线简化 Swing（共现用户 / sqrt(两侧用户数)） |
| R4 Tag | 用户偏好 ∩ 剧标签 | **这一轮默认关闭**：Demo 没有 tags 列，目录里一个标签都没有就自动关 |
| R5 Continue | `rec_behavior_event` | 未看完的剧，带 `start_episode_no` |
| R6 Explore | 目录长尾 | 小比例随机，放在尾部 |

排序（Phase 1，可配置线性加权，不是模型）：

```
score = w_c*p_click + w_f*p_finish + w_n*p_next + w_p*p_pay + w_h*heat' + w_r*freshness
```

`p_*` 都是带贝叶斯平滑的统计代理（先验强度 20）。`FeatureVector` + `Scorer` 是留给 LR / LightGBM 的接缝：
换模型只替换 `Scorer`，召回与重排不动。

重排：去重 → 已看完降权下沉（related / next 直接过滤）→ 24h 曝光疲劳降权 → 相邻同标签 ≤ 2 → 尾部少量探索。

## 接口

全部要 `X-Rec-Service-Key`（服务 token，来自 `REC_SERVICE_KEY`）。**不接受观众会话**
（`Authorization: Bearer dsess1.…` 在这里无效），观众鉴权由 Demo 做，解出 `user_id` 再传，匿名时传 null。

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/healthz` | compose healthcheck；MySQL 不可达返回 503 |
| GET | `/metrics` | Prometheus |
| POST | `/v1/recommend` | `scene=home\|related\|next`；related / next 必填 `seed_drama_id` |
| POST | `/v1/events` | 行为事件批量上报，`event_id` 幂等 |
| POST | `/v1/catalog/upsert` | 剧目投影 upsert，按 `drama_id` 幂等 |

完整字段见 [`docs/contracts/rec-service.openapi.yaml`](../docs/contracts/rec-service.openapi.yaml)。

空结果也是 200 + `items: []`，并带 `degraded=true`、`fallback="hot"`：调用方按
`/api/rank/hot` → `/api/dramas` 的顺序退回。`related` / `next` 缺 `seed_drama_id` 或游标解析失败是 400。

## 跑测试

不连 MySQL / Redis / RabbitMQ（内存 store + 内存 cache）：

```bash
cd rec-service
python3 -m pip install -r requirements-dev.txt
python3 -m pytest                     # 105 个用例
```

HTTP 契约快照（仓库根目录，检查响应字段集合与错误码没跑偏）：

```bash
python3 scripts/test_rec_contract.py
```

静态检查（与 CI 相同，仓库根目录）：

```bash
ruff format --check api worker scripts rec-service
ruff check api worker scripts rec-service
```

## 用 Compose 跑

```bash
# 仓库根目录；.env 参见 .env.example（REC_SERVICE_KEY 在 dev 下可留空）
docker compose up -d --build mysql redis rabbitmq rec-service
curl -s localhost:8088/healthz

curl -s -X POST localhost:8088/v1/catalog/upsert \
  -H 'Content-Type: application/json' \
  -H "X-Rec-Service-Key: ${REC_SERVICE_KEY:-dev-rec-key}" \
  -d '{"drama_id":1,"title":"测试剧","status":"ONLINE","total_episodes":12}'

curl -s -X POST localhost:8088/v1/recommend \
  -H 'Content-Type: application/json' \
  -H "X-Rec-Service-Key: ${REC_SERVICE_KEY:-dev-rec-key}" \
  -d '{"scene":"home","limit":5}'
```

**已有数据卷**：`docker-entrypoint-initdb.d` 只在全新数据卷上跑一次，`rec` 库若不存在需要手工建（用 root）：

```bash
docker compose exec mysql mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -e \
  "CREATE DATABASE IF NOT EXISTS rec DEFAULT CHARACTER SET utf8mb4; GRANT ALL PRIVILEGES ON rec.* TO 'vod'@'%'; FLUSH PRIVILEGES;"
docker compose restart rec-service      # 启动时自动建表（sql/001_schema.sql，幂等）
```

离线任务（热度 / I2I / 画像）默认由服务进程内定时跑（`REC_JOBS_ENABLED=1`，间隔 `REC_JOBS_INTERVAL_SECONDS`）；
也可以当一次性任务跑：

```bash
docker compose run --rm rec-service python -m app.jobs --once
```

不带 `--once` 时 `python -m app.jobs` 在前台常驻，每 `REC_JOBS_INTERVAL_SECONDS` 跑一轮，适合单独起一个 jobs 容器。

## 配置

全部来自环境变量，仓库里没有真实密钥。完整列表见 [`.env.example`](../.env.example)。常用的：

| 变量 | 默认 | 说明 |
|---|---|---|
| `REC_SERVICE_KEY` | 空 | 服务 token。dev 下为空退回 `dev-rec-key` 并警告；非 dev 为空或短于 `REC_MIN_KEY_LENGTH` **拒绝启动** |
| `REC_MYSQL_DB` | `rec` | 自己的库名 |
| `REC_REDIS_PREFIX` | `rec:` | 所有 key 的前缀 |
| `REC_MQ_EXCHANGE` | `rec.events` | 自己的 topic 交换机 |
| `REC_MQ_ENABLED` | `1` | 关掉就只走 HTTP 入口（本地调试方便） |
| `REC_WEIGHTS` | 空 | JSON，只覆盖要改的场景 / 特征，例如 `{"home":{"heat":0.8},"next":{"finish":2.0}}`；场景只能是 `home` / `related` / `next`，写错直接拒绝启动 |
| `REC_TAG_CHANNEL` | `auto` | `auto`（有标签才开）/ `off` / `force` |
| `REC_IMPRESSION_DECAY` | `0.45` | 24h 内展示过的剧的分数系数 |
| `REC_MAX_ADJACENT_SAME_TAG` | `2` | 相邻同标签上限 |
| `REC_CONTINUE_BOOST` | `1.25` | 首页里 continue（接着看）的分数倍数 |
| `REC_COMPLETED_DOWNWEIGHT` | `0.15` | 已看完的剧的分数系数 |
| `REC_EXPLORE_RATIO` | `0.1` | 尾部探索比例；设 0 关闭 R6 |
| `REC_HEAT_HALF_LIFE_DAYS` | `3` | 离线热度里每条行为按自身年龄衰减的半衰期（天） |
| `REC_STATS_CACHE_SECONDS` | `30` | 全站行为聚合（排序特征）在进程内缓存的秒数；0 = 每个请求都查库 |

## Demo 侧需要接的地方（另一位 owner）

本服务已经实现「收」的一侧（HTTP + MQ，都幂等）。`api/` 需要接的是「发」的一侧：

1. **目录事件 `rec.catalog.upsert`**（或 `POST /v1/catalog/upsert`）——在三个写路径之后发：
   建剧（Demo 建剧默认 `ONLINE`）、建集、这一集转码变 `READY`。
   `is_paid` / `free_episode_count` 由 Demo 从 `episode` 表汇总（**不是 drama 表的列**）；
   `tags` 可选，这一轮通常为空。改封面 / 下架目前没有 HTTP 接口，等写路径出现再接。
   **不要往 vod-api 里加这个钩子**。
2. **行为事件 `rec.behavior.v1`**（或 `POST /v1/events`）：`impression`、`cover_click`、`play_start`、
   `progress`、`complete`、`next_ep`、`unlock`、`rec_click`。`unlock` 在现有
   `POST /api/users/{uid}/unlock` 成功之后转发，不是新的播放器上报路径。
3. **推荐接口**：`GET /api/recommend/*` 可由 Demo 聚合成自己的响应；匿名时 `user_id` 传 null。

最小客户端示例见 `examples/demo_client.py`（只用标准库，不依赖 `api/` 的实现）。

## 目录

```
rec-service/
  app/
    api.py          FastAPI 路由、鉴权、healthz / metrics、启动装配
    config.py       环境变量与默认权重
    models.py       请求 / 响应 / 事件模型（对外契约）
    service.py      在线编排：召回 → 排序 → 重排 → 分页
    recall.py       R1–R6 多路召回（并行 + 单通道失败跳过）
    ranking.py      FeatureVector / FeatureBuilder / LinearScorer（换模型的接缝）
    ingest.py       目录 upsert 与事件入库（HTTP / MQ 共用）
    mq.py           RabbitMQ 消费者
    jobs.py         离线任务：热度 / I2I / 画像（进程内定时或 `--once`）
    mysql_store.py  MySQL 实现（rec 库）
    memory_store.py 内存实现（测试）
    cache.py        Redis 读写（全部 rec: 前缀，失败只记日志）
  sql/
    initdb/010_create_database.sql   建库授权（MySQL 容器 initdb 用）
    001_schema.sql                   表结构（应用启动时迁移，幂等）
  tests/            pytest
  Dockerfile
```

## 依赖注意

`requirements.txt` 里的 `cryptography` 是**运行时必需**的：MySQL 8 默认用 `caching_sha2_password` 认证，pymysql 走这条路径要用它做 RSA 加密，缺了服务在 compose 里一启动就退出，而单元测试（内存 store）不会发现。`api/`、`worker/` 也有同一个依赖，版本保持一致；`tests/test_requirements.py` 会静态检查这一点。
