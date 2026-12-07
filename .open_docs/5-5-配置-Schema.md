# 配置 Schema

**导航**: [Wiki 目录](index.md) | 上一页: [环境模块 API](5-4-环境模块-API.md) | 下一页: [高级主题](6-高级主题.md)

<details>
<summary>相关源码文件</summary>

- `docker-compose.yml`、`.github/workflows/compose-live.yml`
- `docs/contracts/transcode-message.v1.schema.json`
- `docs/contracts/hls-sign-vectors.json`
- `docs/phase-0-contract.md`（「Webhook 事件」「播放签名」）
- `vod-api/src/main/resources/db/migration/V1__core.sql` ～ `V14__asset_lifecycle.sql`
- `mysql/init.sql`
- `nginx/entrypoint.d/05-vod-env.envsh`

</details>

本页汇总项目里所有「有固定结构」的配置与数据：`.env`、消息、事件、token，以及 Core 数据库结构。

## `.env` Schema

| 键 | 必填 | 格式 | 说明 |
|---|---|---|---|
| `MYSQL_ROOT_PASSWORD` | 是 | 字符串 | MySQL root 口令 |
| `MYSQL_PASSWORD` | 是 | 字符串 | 应用账号 `vod` 的口令 |
| `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` | 是 | 字符串 | MinIO 凭证，同时作为 S3 访问密钥 |
| `PUBLIC_UPLOAD_ENDPOINT` | 推荐 | URL | 客户端访问上传网关的地址 |
| `HLS_SECRET`、`TOKEN_SECRET`、`ORIGIN_SECRET`、`VOD_PLAY_TOKEN_SECRET`、`VOD_ADMIN_JWT_SECRET`、`DEMO_SESSION_SECRET` | 非 dev 必填 | ≥ `VOD_MIN_SECRET_LENGTH`；`HLS_SECRET` / `ORIGIN_SECRET` 只允许 `A-Za-z0-9._~+/=:-` | 推荐 `openssl rand -hex 32` |
| `VOD_ADMIN_USERNAME` / `VOD_ADMIN_PASSWORD` | 用控制台时 | 字符串；非 dev 下口令短于最小长度不建号 | 管理员种子 |
| `VOD_ENV` | 否 | `dev` 或其他 | 缺省 `dev` |
| `HTTP_PORT` / `UPLOAD_PORT` | 否 | 端口 | 缺省 8080 / 9000 |
| 其他 `VOD_*`、`WORKER_*`、`DEMO_*` | 否 | 见 [环境变量](3-3-环境变量.md) | |

示例见 [配置文件](3-2-配置文件.md#env)。

## 转码消息 v1

`docs/contracts/transcode-message.v1.schema.json`（JSON Schema 2020-12）：

```json
{
  "type": "object",
  "additionalProperties": true,
  "required": ["schema_version", "job_id", "asset_id", "trace_id"],
  "properties": {
    "schema_version": { "const": 1 },
    "job_id":   { "type": "integer", "minimum": 1 },
    "asset_id": { "type": "integer", "minimum": 1 },
    "trace_id": { "type": ["string", "null"] }
  }
}
```

- 适用于 `transcode`、`transcode.retry`、`transcode.dlq` 三个队列。
- Core 发布的消息额外带 `"origin": "core"`（Schema 允许附加字段），Worker 据此选择任务表；没有该字段一律当旧链路。
- 消费者必须忽略未知字段，并接受缺少 `schema_version` 的旧消息。

## Webhook 事件 payload

```json
{
  "event_id": 101,
  "event_type": "transcode.succeeded",
  "occurred_at": "…",
  "tenant_id": 3,
  "job_id": 12,
  "asset_id": 9,
  "claim_version": 2
}
```

| 事件 | 额外字段 |
|---|---|
| `transcode.requested` | `reason`：`upload` / `retranscode` / `retry` |
| `transcode.succeeded` | — |
| `transcode.failed` | `error_code` |
| `transcode.cancelled` | `reason: "cancelled"` |

请求头：`X-Vod-Signature: sha256=<hex(hmac_sha256(secret, body))>`、`X-Vod-Event`、`X-Vod-Event-Id`、`X-Vod-Delivery-Id`、`X-Vod-Delivery-Attempt`。每次重试发送完全相同的字节。可以加字段，事件名冻结。

## token 与签名格式

| 名称 | 格式 |
|---|---|
| Core 播放 token | `"vpt1." + b64url({"t":tenant,"a":asset,"exp":exp[,"v":viewer]}) + "." + b64url(hmac_sha256(VOD_PLAY_TOKEN_SECRET, "vpt1." + payload))`（紧凑 JSON、无填充） |
| 管理 JWT | `"vadm1." + b64url({"alg":"HS256","typ":"JWT","kid":"v1"}) + "." + b64url(claims) + "." + b64url(hmac_sha256(VOD_ADMIN_JWT_SECRET, 前两段))`；校验 `aud` / `iss` / `exp`，拒绝 `alg=none` |
| Demo 会话 | `"dsess1." + b64url({"u":user,"exp":exp}) + "." + hex(hmac_sha256(DEMO_SESSION_SECRET, …))` |
| 旧 Demo 播放 token | `b64({"u": user, "a": asset, "exp": exp}) + "." + hex(hmac_sha256(TOKEN_SECRET, payload))`（`json.dumps` 默认分隔符、保留 `=` 填充） |
| HLS 签名 | `b64url(md5("{exp}/v1/{asset}/{gen} {HLS_SECRET}"))` 去掉 `=`；固定前缀与旧链路去掉相应段，见 [协议转换细节](6-2-协议转换细节.md) |

签名向量：`docs/contracts/hls-sign-vectors.json`。

## 数据库 Schema（Core）

```mermaid
erDiagram
    vod_tenant ||--o{ vod_api_credential : has
    vod_tenant ||--o{ vod_media_asset : owns
    vod_tenant ||--o{ vod_transcode_template : defines
    vod_tenant ||--o{ vod_webhook_endpoint : registers
    vod_tenant ||--o{ vod_usage_daily : accumulates
    vod_media_asset ||--o{ vod_upload_session : "uploaded via"
    vod_media_asset ||--o{ vod_transcode_job : "transcoded by"
    vod_media_asset ||--o{ vod_output_prefix : "has outputs"
    vod_media_asset ||--o| vod_content_key : "encrypted with"
    vod_media_asset ||--o{ vod_asset_tag : tagged
    vod_media_asset }o--|| vod_storage_object : "source object"
    vod_transcode_template ||--o{ vod_transcode_job : "used by"
    vod_webhook_event ||--o{ vod_webhook_delivery : "delivered as"
    vod_webhook_endpoint ||--o{ vod_webhook_delivery : receives

    vod_tenant {
        bigint id PK
        varchar name
        varchar status
        bigint storage_quota_bytes
        bigint storage_used_bytes
        int max_concurrent_jobs
        int max_daily_transcodes
    }
    vod_api_credential {
        bigint id PK
        bigint tenant_id
        char key_hash UK
        varchar key_prefix
        varchar scopes
        varchar status
        timestamp expires_at
        timestamp revoked_at
    }
    vod_media_asset {
        bigint id PK
        bigint tenant_id
        varchar status
        tinyint encrypted
        varchar hls_prefix
        varchar poster_key
        varchar title
        timestamp deleted_at
        varchar deleted_reason
    }
    vod_upload_session {
        bigint id PK
        bigint asset_id
        varchar status
        varchar upload_mode
        varchar multipart_upload_id
        varchar object_key
        timestamp expires_at
    }
    vod_transcode_job {
        bigint id PK
        bigint asset_id
        varchar profile
        varchar status
        int claim_version
        int attempts
        timestamp locked_until
        varchar error_code
        bigint template_id
    }
    vod_output_prefix {
        bigint id PK
        bigint asset_id
        bigint job_id
        int claim_version
        varchar prefix UK
        varchar status
    }
```

### 表与关键约束

| 表 | 引入 | 关键约束 / 字段 |
|---|---|---|
| `vod_tenant` | V1、V8、V12 | 配额列 NULL 取全局默认 |
| `vod_api_credential` | V1、V7、V12 | `uk_key_hash`；`expires_at` NULL 不过期 |
| `vod_media_asset` | V1、V2、V5、V13、V14 | `source_bucket` / `source_key` / `source_size` 与 `vod_storage_object` 同事务双写 |
| `vod_upload_session` | V1、V6、V13 | `uk_tenant_idem (tenant_id, idempotency_key)`；`(status, expires_at)` 索引 |
| `vod_transcode_job` | V1、V2、V9、V12 | `uk_asset_profile (asset_id, profile)`；重转 / 重试复用同一行 |
| `vod_outbox` | V1、V4、V9 | `attempts`、`next_attempt_at`、`locked_until`、`locked_by`、`published_at` |
| `vod_webhook_endpoint` | V3、V12 | `secret` 明文（已知风险）、`events`、`disabled_at` |
| `vod_webhook_delivery` | V3、V12 | `event_id`、`next_attempt_at`、`locked_*`、`last_error`、`delivered_at` |
| `vod_usage_daily` | V3 | 主键 `(tenant_id, usage_day)` |
| `vod_storage_object` | V5、V14 | `uk_bucket_key (bucket, object_key)`；`role`；`delete_after`、`deleted_at`、`cleanup_until` |
| `vod_content_key` | V10 | 主键 `asset_id`；`key_hex`、`iv_hex`（开发用明文） |
| `vod_output_prefix` | V11 | `uk_output_prefix (prefix)`；状态 `WRITING/ACTIVE/GARBAGE/DELETED` |
| `vod_admin_user` | V12 | `uk_admin_username`；`password_hash`（BCrypt） |
| `vod_transcode_template` | V12 | `uk_template_tenant_name (tenant_id, name)`；`ladder_json`、`audio_kbps`、`video_codec` 默认 `h264`、`container` 默认 `hls_ts` |
| `vod_idempotency_key` | V12 | `uk_idempotency (tenant_id, operation, idem_key)`；`fingerprint` |
| `vod_webhook_event` | V12 | 状态默认 `PENDING`；`locked_*`、`dispatched_at` |
| `vod_asset_tag` | V14 | `uk_asset_tag (asset_id, tag)` |

旧 Demo / 旧 Core 表由 `mysql/init.sql` 创建：`drama`、`episode`、`video_asset`、`asset_rendition`、`transcode_job`、`content_key`、`user_unlock`、`episode_play_stat`。

## 校验规则汇总

| 对象 | 规则 | 位置 |
|---|---|---|
| 上传 `mode` | `put` / `multipart`，其他值 400 | `V1Controller`、`UploadService` |
| `title` / `tags` | 标题 ≤200 字；标签 ≤10 个，每个 1–32 字符（文字、数字、`_`、`.`、`-`），去重保序 | `AssetMetadata` |
| `part_numbers` | 1..10000，去重排序，单次 ≤ `max_parts_per_request` | `MultipartUploads` |
| `viewer_id` | `[A-Za-z0-9_.:-]{1,64}` | `PlaybackService` |
| 模板梯队 | 名称「数字 + p」，短边正偶数，码率正数 | `TemplateService`、`transcode_template.parse_ladder` |
| API Key scope | `upload` / `asset` / `job` / `*` | `TenantAdminService`（新建 Key 时校验）；各控制器按接口要求检查 |
| Webhook URL | 每个解析地址都是公网单播 | `WebhookUrlGuard` |
| QoE 错误码 | 白名单外归 `other` | `QoeMetrics` |
| Nginx 可调项 | 正则校验，不合法则容器退出 | `05-vod-env.envsh` |
