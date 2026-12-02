# 模型/Provider 配置

**导航**: [Wiki 目录](index.md) | 上一页: [环境变量](3-3-环境变量.md) | 下一页: [故障排查](3-5-故障排查.md)

<details>
<summary>相关源码文件</summary>

- `docker-compose.yml`
- `vod-api/src/main/java/vod/storage/StorageConfig.java`、`S3ObjectStorage.java`、`UnavailableStorage.java`
- `vod-api/src/main/java/vod/job/RabbitTranscodePublisher.java`
- `vod-api/src/main/java/vod/ratelimit/RateLimiter.java`
- `api/common.py`、`worker/common.py`
- `prometheus/prometheus.yml`、`rabbitmq/enabled_plugins`
- `vod-api/src/main/java/vod/webhook/`

</details>

> **适用范围说明**：本项目不接入任何 AI 模型供应商。按模板的备选含义，本页写作「**集成配置**」：系统依赖的外部服务（对象存储、消息队列、数据库、缓存、监控）以及租户侧的 Webhook 接收端如何配置和验证。

## 前置条件

| 依赖 | Compose 默认实现 | 替换时需要的能力 |
|---|---|---|
| 对象存储 | MinIO（`cgr.dev/chainguard/minio`） | S3 兼容 API：预签名 PUT、HEAD、Multipart（create / upload part / list parts / complete / abort）、批量删除；path-style 寻址 |
| 消息队列 | RabbitMQ 3.13 | AMQP 0-9-1、持久化队列、死信、单条消息 TTL |
| 数据库 | MySQL 8.4 | Flyway 迁移；SQL 同时兼容 H2 MySQL 模式 |
| 缓存 | Redis 7 | 可选的 Lua 脚本（限流） |
| 监控 | Prometheus | 可选 |

## 各集成的配置

### 对象存储（S3 / MinIO）

| 变量 | 说明 |
|---|---|
| `S3_ENDPOINT` | 服务内部访问地址（`http://minio:9000`） |
| `S3_PUBLIC_ENDPOINT`（vod-api）/ `PUBLIC_UPLOAD_ENDPOINT`（api） | 客户端看到的地址，用于计算预签名。**主机名必须与客户端实际访问的一致**，否则签名校验失败 |
| `S3_ACCESS_KEY` / `S3_SECRET_KEY` | 访问凭证 |
| `SOURCE_BUCKET` / `HLS_BUCKET` | `vod-source`（原片）、`vod-hls`（产物） |

实现要点：

- Python 端 boto3 固定 `region_name="us-east-1"`、SigV4、path-style（`common.py` 的 `s3()`）。
- vod-api 用 AWS SDK v2：创建 / 列出 / 完成 / 取消 multipart 走内网 client，预签名走公网 presigner。对象存储未配置时使用 `UnavailableStorage`（所有存储操作抛「未配置」）；存储不可用时，abort、complete 等接口返回 503。
- `api` 启动时自动创建两个桶，并删除 HLS 桶的桶策略，保持私有。
- 上传网关会隐藏 MinIO 自带的 CORS 头，由 Nginx 统一给出。

### 消息队列（RabbitMQ）

| 项 | 值 |
|---|---|
| 连接 | `AMQP_URL=amqp://guest:guest@rabbitmq:5672/%2F` |
| 队列 | `transcode`（主）、`transcode.retry`（`x-dead-letter-routing-key=transcode`）、`transcode.dlq`，均为 durable |
| 消息 | 持久化（`delivery_mode=2`），JSON；延迟用单条消息 `expiration` |
| 插件 | `rabbitmq/enabled_plugins` 启用 `rabbitmq_prometheus`，`:15692/metrics/per-object` 给出各队列深度 |
| Worker 预取 | `prefetch_count=1`，一个 Worker 同时只处理一条 |

vod-api 发布端关闭了 amqp-client 的自动恢复：发布失败或确认超时就丢弃连接，下次发布重连（README「路线 A」修复的连接泄漏问题）。

### 数据库（MySQL）

- 三个服务共用库 `vod`。旧 Demo 表由 `mysql/init.sql` 在首次初始化时创建；Core 的 `vod_*` 表由 vod-api 启动时的 Flyway 迁移创建（`baseline-on-migrate: true`）；Demo 路线 C 的新表由 `api` 启动时 `CREATE TABLE IF NOT EXISTS` 创建。
- **不要**在 JDBC URL 里打开 `useAffectedRows`：vod-api 的配额条件 UPDATE 依赖 Connector/J 默认的「匹配行数」语义（README「Phase 3」）。
- MySQL `TIMESTAMP` 不带小数位会把小数秒四舍五入，代码中凡是「现在」写入的排期时间都截到整秒或留空表示立即到期（README「路线 B」「Phase 5」）。

### 缓存（Redis）

| 用途 | 使用方 |
|---|---|
| 限流令牌桶（Lua，多实例共享） | vod-api（`VOD_RATELIMIT_REDIS_URL`，缺省取 `REDIS_URL`） |
| 播放计数、热榜、剧集缓存 `ep:{id}` | api、worker |

Redis 连不上时，vod-api 的限流退回进程内存桶，只打限频日志、不拒绝请求（fail-open）。

### 监控（Prometheus）

```bash
docker compose --profile obs up -d prometheus
```

打开 http://localhost:9090/targets ，应看到 `api`、`vod-api`、`rabbitmq`、`worker` 四个 job 都是 up。仓库不设告警阈值，也没有 Grafana 仪表盘。

### 租户侧：Webhook 接收端

1. `POST /api/v1/webhooks`，body 包含 `url` 和 `events`（事件名或 `*`，缺省订阅 succeeded / failed / cancelled）。地址和解析结果必须通过 SSRF 检查，否则 400。
2. 响应里的 `secret` 只出现一次，请保存。
3. 接收端校验：`X-Vod-Signature: sha256=hex(hmac_sha256(secret, body))`；按 `X-Vod-Event-Id` 去重；返回 2xx 表示成功。
4. 可以 `POST /api/v1/webhooks/{id}/disable` / `enable`（启用前重新做 SSRF 检查）。

## 验证清单

| 检查 | 命令 / 方法 | 期望 |
|---|---|---|
| 服务健康 | `docker compose ps` | mysql、redis、rabbitmq 为 healthy |
| 控制面 | `curl -fs localhost:8080/api/v1/healthz` | 200 |
| 对象存储 | 打开 http://localhost:9001 | 存在 `vod-source`、`vod-hls` |
| 消息队列 | http://localhost:15672 | 存在三个队列；`transcode.dlq` 长期堆积说明有失败任务 |
| 上传链路 | `python3 scripts/e2e.py` | 全部通过 |
| 指标 | 指标端点不经 Nginx 对外暴露；启用 `obs` 后在 Prometheus 中查询 `vod_jobs_backlog`、`vod_transcode_jobs_total`、`rabbitmq_queue_messages_ready` | 有数据 |
| Webhook | `scripts/platform_live.py`（叠加 `docker-compose.platform-live.yml`） | 收到签名正确的回调 |

## 常见模式

- **换成真实 S3**：设置 `S3_ENDPOINT`、`S3_PUBLIC_ENDPOINT`、凭证和桶名；确认支持 path-style，或评估改为 virtual-hosted 所需的代码改动（当前代码固定 path-style）。
- **多实例 vod-api**：必须配置 Redis，否则每个实例各自限流；Outbox、Webhook 投递、清理任务都已按条件 UPDATE 领取，可以多实例。
- **多 Worker**：`docker compose up -d --scale worker=N`；租约与围栏保证同一任务只有一份结果。
- **Demo 接收 Core 通知**：当前用轮询对账而非 Webhook，因为 Demo 在内网（`http://api:8000`），会被 SSRF 检查拒绝；改用 Webhook 需要 Demo 有公网 HTTPS 地址（README「路线 C · 已知边界」）。
