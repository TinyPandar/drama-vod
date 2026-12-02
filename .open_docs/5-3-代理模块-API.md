# 代理模块 API

**导航**: [Wiki 目录](index.md) | 上一页: [配置模块 API](5-2-配置模块-API.md) | 下一页: [环境模块 API](5-4-环境模块-API.md)

<details>
<summary>相关源码文件</summary>

- `nginx/templates/default.conf.template`
- `vod-api/src/main/java/vod/web/V1Controller.java`、`PlaybackController.java`、`PlatformController.java`、`HealthController.java`
- `vod-api/src/main/java/vod/admin/AdminController.java`
- `vod-api/src/main/java/vod/key/KeyController.java`、`vod-api/src/main/java/vod/media/NativeHlsController.java`、`vod-api/src/main/java/vod/qoe/QoeController.java`
- `api/main.py`
- `docs/phase-0-contract.md`、`docs/contracts/openapi.yaml`

</details>

> **适用范围说明**：本页把「代理模块」理解为 Nginx 边缘及其背后的 HTTP 服务，列出经 `http://localhost:8080` 可访问的全部接口。路由规则见 [协议转换代理](2-4-协议转换代理.md)。状态码的完整约定以 `docs/phase-0-contract.md` 为准。

## 鉴权方式

| 类别 | 凭证 | 失败 |
|---|---|---|
| 租户接口 | `X-Api-Key: <key>` 或 `Authorization: Bearer <key>` | 401（无效 / 过期 / 撤销 / 租户停用）；403（scope 不足） |
| 管理接口 `/api/v1/admin/**` | `Authorization: Bearer vadm1.<JWT>` | 401 |
| Core token 接口 | `vpt1.` token（Bearer、`?token=` 或 body） | 401 |
| Demo 观众 | `Authorization: Bearer dsess1.…` | 401 / 403 |
| 公开 | 无 | — |

租户接口按租户限流，超限 429 `code: "rate_limited"` + `Retry-After`。

## vod-api：租户接口（`/api/v1`）

### 上传（scope `upload`）

| 方法与路径 | 请求 | 响应 / 要点 |
|---|---|---|
| `POST /api/v1/uploads` | 头 `Idempotency-Key`（可选）；body 可选 `mode`（`put` / `multipart`）、`content_type`、`filename`、`title`（≤200 字）、`tags`（≤10 个）、`encrypted` | put：`session_id`、`asset_id`、`put_url`、`expires_in`、`expires_at`；multipart：`session_id`、`asset_id`、`mode`、`part_size_bytes`、`max_parts`、`expires_in`、`expires_at` |
| `GET /api/v1/uploads/config` | — | `part_size_bytes`、`multipart_threshold_bytes`、`max_parts`、`max_parts_per_request`、`max_object_bytes`、两种会话有效期 |
| `POST /api/v1/uploads/{id}/parts` | `{"part_numbers":[1,2,…]}` | `parts:[{part_number,url}]`、`expires_in`、`session_expires_at`；put 会话 / 非 OPEN / 过期 409 |
| `GET /api/v1/uploads/{id}/parts` | — | `parts:[{part_number,etag,size}]`、`part_size_bytes` |
| `POST /api/v1/uploads/{id}/complete` | multipart 需 `{"parts":[{"part_number","etag"}]}` | 建任务；对象不存在 / 会话过期 409；类型 415；过大 413；空 422；存储配额 403；转码配额 429；组合被拒 400；存储不可用 503；重复调用返回同一任务 |
| `POST /api/v1/uploads/{id}/abort` | — | OPEN（含已过期）可取消，重复调用 200；COMPLETED 409；存储不可用 503 |

### 资产与播放（scope `asset`）

| 方法与路径 | 请求 | 响应 / 要点 |
|---|---|---|
| `GET /api/v1/assets` | `limit`、`cursor`、`status`（缺省不含 `DELETED`）、`q`（标题包含；纯数字也匹配 id）、`tag` | 按 id 倒序游标分页，`next_cursor`；每行含 `title`、`tags`、`created_at`、`poster_url` |
| `GET /api/v1/assets/{id}` | — | 资产详情，含 `updated_at`、`poster_url` |
| `PATCH /api/v1/assets/{id}` | `title`（空串或 null 清空）、`tags`（整体替换）；未知字段 400 | 修改后的详情 |
| `DELETE /api/v1/assets/{id}` | — | 软删除，`{id, status, deleted_at, deleted_reason}`；有进行中任务 409；重复调用 200 |
| `POST /api/v1/assets/{id}/playback-token` | 可选 `ttl_seconds`（≤0 为 400，超上限截断）、`viewer_id`（`[A-Za-z0-9_.:-]{1,64}`） | `asset_id`、`token`、`master_url`、`native_master_url`、`expires_at`、`encrypted`、`poster_url`；`no-store`；非 READY 409 |
| `GET /api/v1/assets/{id}/playback` | — | `master_url`、`expires_at`、`poster_url`（保留给 Demo 等调用方） |
| `POST /api/v1/assets/{id}/transcodes` | 头 `Idempotency-Key`；body 可选 `{"template": "名称"}` | 202 / 重放 200；同资产有进行中任务 409；模板不可见 404；源未上传完 409 |
| `GET /api/v1/templates` | — | 系统模板 + 本租户模板 |

### 任务（scope `job`）

| 方法与路径 | 要点 |
|---|---|
| `GET /api/v1/jobs` | 本租户任务列表 |
| `GET /api/v1/jobs/{id}` | 任务详情（含 `error_code`、`claim_version` 等） |
| `POST /api/v1/jobs/{id}/cancel` | `PENDING`/`RETRYING`/`RUNNING` → `CANCELLED`；已取消 200；`SUCCEEDED`/`FAILED` 409；锁冲突重试一次后 503 |
| `POST /api/v1/jobs/{id}/retry` | 头 `Idempotency-Key`；只接受 `FAILED`（默认含 `CANCELLED`）；同资产有其他进行中任务 409；202 / 重放 200 |

### Webhook 与用量（有效 Key 即可，不检查 scope）

| 方法与路径 | 要点 |
|---|---|
| `POST /api/v1/webhooks` | `url`、`events`；SSRF 检查不过 400；响应含只出现一次的 `secret` |
| `GET /api/v1/webhooks` | 列表，不含 secret |
| `POST /api/v1/webhooks/{id}/disable`、`…/enable` | 启用前重新做 SSRF 检查 |
| `GET /api/v1/webhook-deliveries` | `endpoint_id`、`job_id`、`limit` |
| `GET /api/v1/usage` | `days`（上限 `vod.usage.max-history-days`）；`day`、`storage_bytes`、`play_requests`、`transcode_jobs`、`quota`、`storage_used_bytes`、`concurrency`、`transcodes_today`、`history` |

## vod-api：管理接口（`/api/v1/admin`）

| 方法与路径 | 要点 |
|---|---|
| `POST /api/v1/admin/login` | `{username,password}` → `token`（`vadm1.`）、`expires_at`；按客户端 IP 限流；`no-store` |
| `GET /api/v1/admin/me` | 当前管理员 |
| `GET` / `POST /api/v1/admin/tenants` | 租户列表 / 创建 |
| `GET` / `PATCH /api/v1/admin/tenants/{id}` | 详情 / 修改 `name`、`status`、`storage_quota_bytes`、`max_concurrent_jobs`、`max_daily_transcodes`（null 回到默认，0 不限） |
| `GET` / `POST /api/v1/admin/tenants/{id}/keys` | 列表（无明文与哈希）/ 新建（`name`、`scopes`、`expires_at` 或 `ttl_seconds`），明文 `api_key` 只出现一次 |
| `POST /api/v1/admin/keys/{keyId}/revoke` | 撤销 |
| `POST /api/v1/admin/keys/{keyId}/rotate` | 轮换，可选 `grace_seconds`（0 = 旧 Key 立即撤销） |
| `GET /api/v1/admin/tenants/{id}/usage` | `days` |
| `GET /api/v1/admin/templates` | `tenant_id` 过滤 |
| `POST /api/v1/admin/tenants/{id}/templates` | 新建租户模板 |
| `PUT /api/v1/admin/templates/{templateId}` | 修改模板（系统模板默认只读） |
| `GET /api/v1/admin/webhook-deliveries` | `tenant_id`、`endpoint_id`、`job_id`、`limit` |

## vod-api：token 与公开接口

| 方法与路径 | 鉴权 | 要点 |
|---|---|---|
| `GET /api/v1/healthz` | 无 | 健康检查 |
| `GET /keys/v1/{assetId}` | Core token（Bearer 或 `?token=`） | 16 字节 key；各种不符 401，无 key 404；`no-store, private`；Nginx 限流、不记访问日志 |
| `GET /api/v1/native-hls/{assetId}/master.m3u8?token=` | Core token | 改写后的 master 列表 |
| `GET /api/v1/native-hls/{assetId}/media.m3u8?rendition=&token=` | Core token | 改写后的子列表 |
| `POST /api/v1/qoe` | body 里的 Core token（过期后宽限 `vod.qoe.token-grace-seconds`） | 事件 `startup` / `rebuffer`（`ms`）、`error`（`code`）、`ended`；204；超限 413；坏 JSON 400；token 无效 401 |
| `GET /actuator/prometheus` | 无（不经 Nginx 暴露） | Micrometer 指标 |

## api：短剧 Demo（`/api`）

| 方法与路径 | 鉴权 | 要点 |
|---|---|---|
| `POST /api/dramas` | 无 | `{title}` → `{drama_id}` |
| `GET /api/dramas` | 无 | 上架剧列表（含 `ready_episodes`） |
| `GET /api/dramas/{id}` | 无 | 剧 + 分集 |
| `POST /api/dramas/{id}/episodes` | 无 | `{ep_no, title, is_paid, price_coins}` → `{episode_id}` |
| `GET /api/episodes/{id}` | 无 | 集详情 |
| `POST /api/episodes/{id}/upload-url` | 无 | 路线 C：在 Core 开 put 会话；返回 Core `asset_id`、`put_url`、`expires_in` |
| `POST /api/assets/{id}/complete` | 无 | 转给 Core complete；未 PUT 409 |
| `GET /api/assets/{id}` | 无 | `asset.status`、`jobs[]`、`renditions[]`（Core 资产恒为空数组） |
| `POST /api/auth/register`、`POST /api/auth/login` | 无 | 用户名 3–32 位、口令 ≥8 位；返回会话 token；重名 409、口令错 401、失败过多 429 |
| `GET /api/me` | 会话 | 观众、余额、已解锁的集 |
| `POST /api/users/{id}/unlock` | 本人会话 | `{episode_id}`；扣 `price_coins`；余额不足 402 `insufficient_coins`；重复解锁不扣 |
| `GET /api/episodes/{id}/play` | 会话（`?user_id=` 必须一致） | `master_url`、`token`、`native_master_url`、`poster_url`、`encrypted`、`expires_at`、`next`、`via`；匿名付费集 401、未解锁 402、未就绪 409 |
| `POST /api/episodes/{id}/vod-upload`、`…/vod-complete`、`GET …/vod-play` | 同上 | 播放页使用的同类接口 |
| `GET /api/episodes/{id}/stats`、`GET /api/rank/hot`、`POST /api/admin/flush-play-counts` | 无 | 不属于兼容承诺 |
| `GET /keys/{assetId}` | 旧 token | 只服务旧地址 |
| `GET /api/playback/{assetId}/master.m3u8`、`…/media.m3u8` | 旧 token | 只服务旧资产 |

内部接口（不经 Nginx 直接对外）：`GET /healthz`、`GET /metrics`、`GET /internal/origin/{scope}/{asset}/{path}`（需 `X-Origin-Secret`，由 Nginx 回源使用）。

## Nginx：媒体与上传

| 路径 | 说明 |
|---|---|
| `GET /hls/v1/{sig}/{exp}/{asset}/{gen}/{file}` | Core 任务专属前缀（包括 `poster.jpg`）；403 / 410 |
| `GET /hls/v1/{sig}/{exp}/{asset}/{file}` | Core 固定前缀（Phase 4 之前的资产） |
| `GET /hls/{sig}/{exp}/{asset}/{file}` | 旧 Demo 资产 |
| `PUT http://localhost:9000/<预签名路径>` | 上传网关；只放行 PUT 和 OPTIONS，暴露 `ETag` |
| `GET /nginx_status` | `stub_status`，只允许本机与 172.16.0.0/12 |
