# 配置模块 API

**导航**: [Wiki 目录](index.md) | 上一页: [CLI 模块 API](5-1-CLI-模块-API.md) | 下一页: [代理模块 API](5-3-代理模块-API.md)

<details>
<summary>相关源码文件</summary>

- `vod-api/src/main/resources/application.yml`
- `vod-api/src/main/java/vod/security/SecretGuard.java`
- `vod-api/src/main/java/vod/storage/StorageConfig.java`
- `vod-api/src/main/java/vod/upload/UploadPolicy.java`、`UploadCleanup.java`
- `api/secret_guard.py`、`api/common.py`、`api/main.py`
- `worker/worker.py`（`env_int`、`env_float`）
- `nginx/entrypoint.d/05-vod-env.envsh`

</details>

配置读取分散在三种运行时里，没有统一的配置库。本页列出每种运行时的配置入口和对外行为。

## vod-api：`vod.*` 配置键

Spring 通过 `@Value("${vod.…}")` 注入。下表按前缀分组，列出读取它的主要类（统计自源码中的 `${vod.<组>.…}` 引用）。每个键的默认值与环境变量见 [环境变量](3-3-环境变量.md)。

| 前缀 | 键 | 读取方 |
|---|---|---|
| `vod.` | `env`、`hls-secret`、`play-token-secret`、`play-ttl-seconds`、`dev-api-key`、`amqp-url` | `SecretGuard`（`env`、`hls-secret`、`play-token-secret`）、`PlaybackService` / `PosterUrls`（`play-ttl-seconds`）、`DevCredentialSeeder`、`RabbitTranscodePublisher` |
| `vod.security` | `min-secret-length` | `SecretGuard` |
| `vod.playback` | `token-ttl-seconds`、`token-ttl-max-seconds` | `PlaybackService`、`PosterUrls` |
| `vod.qoe` | `token-grace-seconds`、`max-body-bytes`、`max-events`、`error-codes` | `QoeController`、`QoeMetrics` |
| `vod.upload` | `session-ttl-seconds`、`max-object-bytes`、`allowed-extensions`、`allowed-content-types`、`part-size-bytes`、`multipart-threshold-bytes`、`multipart-session-ttl-seconds`、`part-url-ttl-seconds`、`max-parts-per-request`、`cleanup-interval-ms`、`cleanup-initial-delay-ms`、`cleanup-batch-size`、`cleanup-claim-seconds`、`put-abandon-grace-seconds`、`assembled-retention-seconds` | `UploadPolicy`、`UploadCleanup` |
| `vod.asset` | `source-delete-grace-seconds`、`object-cleanup-interval-ms`、`object-cleanup-initial-delay-ms`、`object-cleanup-batch-size`、`object-cleanup-claim-seconds` | `AssetLifecycle`、`StorageObjectCleanup` |
| `vod.retention` | `webhook-days`、`outbox-days`、`idempotency-hours`、`batch-size`、`max-batches`、`interval-ms`、`initial-delay-ms` | `RetentionCleanup` |
| `vod.quota` | `default-storage-bytes`、`default-max-concurrent-jobs`、`default-max-daily-transcodes` | `QuotaService`、`UsageService` |
| `vod.admin` | `jwt-secret`、`jwt-ttl-seconds`、`jwt-leeway-seconds`、`seed-username`、`seed-password`、`max-key-ttl-seconds` | `AdminAuthService`、`AdminSecurityConfig`、`AdminUserSeeder`、`SecretGuard`、`TenantAdminService` |
| `vod.ratelimit` | `enabled`、`redis-url`、`redis-timeout-ms`、`client-ip-header`、`tenant.rate-per-second`、`tenant.burst`、`login.*`、`webhook.*` | `RateLimiter`、`AdminController` |
| `vod.usage` | `max-history-days` | `UsageService` |
| `vod.idempotency` | `ttl-seconds` | `IdempotencyStore` |
| `vod.jobs` | `retry-allow-cancelled` | `TranscodeService` |
| `vod.template` | `default-name`、`allow-system-edit` | `TemplateService` |
| `vod.webhook` | `dispatch-interval-ms`、`batch-size`、`max-attempts`、`base-backoff-seconds`、`max-backoff-seconds`、`backoff-jitter`、`claim-seconds`、`connect-timeout-ms`、`read-timeout-ms`、`max-response-bytes`、`dev-allow-http`、`dev-allow-private-hosts` | `WebhookDispatcher`、`WebhookTargetPolicy`、`LiveWebhookIo` |
| `vod.outbox` | `publish-interval-ms`、`batch-size`、`max-backoff-seconds`、`claim-seconds` | `OutboxPublisher` |
| `vod.metrics` | `refresh-interval-ms` | `JobMetrics` |
| `vod.api` | `page-size-default`、`page-size-max` | `V1Controller`、`PlatformController`、`AdminController` |
| `vod.s3` | `endpoint`、`public-endpoint`、`access-key`、`secret-key` | `StorageConfig` |

Spring 自身的配置：`server.port=8001`；`spring.datasource.*` 来自 `MYSQL_*`；`spring.flyway.baseline-on-migrate=true`、`baseline-version=0`；`management.endpoints.web.exposure.include=health,info,prometheus`。

### `SecretGuard`

启动时检查三把密钥：`HLS_SECRET`、`VOD_PLAY_TOKEN_SECRET`、`VOD_ADMIN_JWT_SECRET`。

| 条件 | 行为 |
|---|---|
| 非 dev，任一密钥为空、等于 `dev` 或短于 `vod.security.min-secret-length` | 抛 `IllegalStateException`，Spring 上下文起不来 |
| dev，存在弱密钥 | 打警告，继续启动 |
| dev，`VOD_PLAY_TOKEN_SECRET` 为空 | 退回 `dev` |
| dev，`VOD_ADMIN_JWT_SECRET` 为空 | 为本进程随机生成一把，重启后管理 token 失效 |
| 非 dev，设置了 Webhook dev 开关 | 拒绝启动 |

## api：Python 配置入口

| 符号 | 位置 | 行为 |
|---|---|---|
| `ENV` | `common.py` | 即 `os.environ.get` |
| 模块级常量 | `main.py` 顶部 | `VOD_ENV`、`MIN_SECRET_LENGTH`、`HLS_SECRET`、`TOKEN_SECRET`、`PLAY_URL_TTL`、`PUBLIC_UPLOAD_ENDPOINT`、`ORIGIN_SECRET`、`DEMO_*` 等在导入时读取一次 |
| `BASE` / `KEY` / `TIMEOUT` | `vod_client.py` | `VOD_API_BASE`、`VOD_API_KEY`、`VOD_API_TIMEOUT_SECONDS` |

数值项使用 `int(ENV(name) or 默认)` 写法，所以空字符串等同于未设置。

### `api/secret_guard.py`

| 函数 | 签名 | 行为 |
|---|---|---|
| `is_dev` | `is_dev(env)` | `env` 为 `None`、空白或（忽略大小写）`dev` 时为真 |
| `weak` | `weak(value, min_length)` | 为空、等于 `dev` 或长度小于 `max(1, min_length)` 时为真 |
| `dev_fallback` | `dev_fallback(value, env)` | dev 且值为空时返回 `dev`，否则原样返回 |
| `check_secrets` | `check_secrets(secrets, env, min_length, warn=print)` | `secrets` 是 `{变量名: 值}`；非 dev 有弱密钥抛 `RuntimeError`，dev 调用 `warn`；返回弱密钥名列表 |

`main.check_secrets()` 在 FastAPI `startup` 中调用，检查 `ORIGIN_SECRET`、`HLS_SECRET`、`TOKEN_SECRET`、`DEMO_SESSION_SECRET`。

## worker：Python 配置入口

| 函数 | 行为 |
|---|---|
| `env_int(name, default)` | `int(os.environ.get(name) or default)` |
| `env_float(name, default)` | `float(os.environ.get(name) or default)` |
| 布尔开关 | `WORKER_OUTPUT_GC_ENABLED`、`WORKER_POSTER_ENABLED` 取值为 `0`、`false`、`no`、`off`（忽略大小写）时关闭；`WORKER_LEGACY_ENABLED` 只有等于 1 才打开 |
| 派生规则 | `HEARTBEAT_SEC * 3 > LEASE_SEC` 时心跳压到 `LEASE_SEC // 3`；`gc_grace_seconds(grace, lease)` 保证清理宽限期不小于租约 |

## nginx：入口脚本函数

`nginx/entrypoint.d/05-vod-env.envsh` 被 nginx 镜像入口 source，内部函数：

| 函数 | 作用 |
|---|---|
| `vod_log` | 写 stderr，前缀 `05-vod-env:`，只写变量名不写值 |
| `vod_lower` | 转小写并去空白 |
| `vod_is_dev` | `VOD_ENV` 为空或 `dev` |
| `vod_weak` | 为空、等于 `dev` 或短于 `VOD_MIN_SECRET_LENGTH` |
| `vod_require NAME REGEX` | 值不匹配扩展正则就退出（容器启动失败） |

脚本结束时生成 `${VOD_NGINX_CONF_DIR:-/etc/nginx/conf.d}/00-vod-cors.conf`，并 `unset` 自己的临时变量。

## 前端：控制台配置

`console/vite.config.ts` 读取 `process.env.VOD_CONSOLE_PROXY`（开发代理目标）。运行时的分片大小、阈值等不写死在前端，而是由 `GET /api/v1/uploads/config` 下发；并发数（3）和每片重试次数（3）是前端常量（README「Phase 6」）。
