# 环境模块 API

**导航**: [Wiki 目录](index.md) | 上一页: [代理模块 API](5-3-代理模块-API.md) | 下一页: [配置 Schema](5-5-配置-Schema.md)

<details>
<summary>相关源码文件</summary>

- `api/common.py`、`worker/common.py`
- `api/vod_client.py`、`api/accounts.py`、`api/origin_path.py`
- `worker/job_route.py`、`worker/fencing.py`、`worker/output_prefix.py`、`worker/output_gc.py`
- `worker/retry_policy.py`、`worker/hls_verify.py`、`worker/key_provider.py`、`worker/transcode_template.py`

</details>

> **适用范围说明**：本仓库没有名为「环境模块」的组件。本页记录 Python 侧为业务代码提供**运行环境与基础能力**的公共模块：连接与队列拓扑（`common.py`）、Core 客户端、账号与路径工具，以及 Worker 的围栏、前缀、清理、重试、校验等模块。函数签名取自源码。

## `common.py`（api 与 worker 各一份）

| 符号 | 签名 / 值 | 说明 |
|---|---|---|
| `ENV` | `os.environ.get` | |
| `SOURCE_BUCKET` / `HLS_BUCKET` | `vod-source` / `vod-hls`（可由同名变量覆盖） | |
| `Q_MAIN` / `Q_RETRY` / `Q_DLQ` | `transcode` / `transcode.retry` / `transcode.dlq` | 队列名冻结 |
| `log` | `log(event, **kw)` | 一行一条 JSON（`ts`、`event` 与关键字参数），`ensure_ascii=False`，立即 flush |
| `db` | `db()` | PyMySQL 连接：`autocommit=True`、`DictCursor`、`utf8mb4` |
| `rds` | `rds()` | Redis 客户端，`decode_responses=True` |
| `s3` | `s3(endpoint=None)` | boto3 S3 客户端：SigV4、path-style、`us-east-1`；`endpoint` 缺省取 `S3_ENDPOINT` |
| `mq_channel` | `mq_channel()` → `(conn, ch)` | 建连接并声明三个 durable 队列；`transcode.retry` 死信回 `transcode` |
| `transcode_message` | `transcode_message(job_id, asset_id, trace_id)` | 返回消息 v1；**两份拷贝必须一致**（`contract_check.py` 比对） |
| `publish` | `publish(ch, queue, body, delay_ms=None)` | 持久化 JSON 消息；`delay_ms` 写入单条 `expiration` |
| `wait_for` | `wait_for(name, fn, tries=60)` | 依赖未就绪时每 2 秒重试，记 `wait_dependency`，超过次数抛 `RuntimeError` |

## api 专用模块

### `vod_client.py`

| 函数 | 调用的 Core 接口 |
|---|---|
| `call(method, path, body=None, transport=None)` | 通用调用，返回 `(status, payload)`；连接失败、超时、非 JSON 转成 `(502, {"detail": …})` |
| `open_upload(transport=None, encrypted=False, title=None, tags=None, filename=None)` | `POST /api/v1/uploads` |
| `complete_upload(session_id, transport=None)` | `POST /api/v1/uploads/{id}/complete` |
| `asset(asset_id, transport=None)` | `GET /api/v1/assets/{id}` |
| `jobs(transport=None)` | `GET /api/v1/jobs` |
| `playback(asset_id, transport=None)` | `GET /api/v1/assets/{id}/playback` |
| `playback_token(asset_id, ttl_seconds=None, viewer_id=None, transport=None)` | `POST /api/v1/assets/{id}/playback-token` |

`transport` 参数用于在测试中注入假实现（`test_vod_client.py`）。

### `accounts.py`

| 函数 | 说明 |
|---|---|
| `valid_username(name)` / `valid_password(pw)` | 用户名匹配 `[A-Za-z0-9_.-]{3,32}`；口令 8–128 位 |
| `hash_password(password, iterations=200000, salt=None)` | PBKDF2-HMAC-SHA256，每人随机盐 |
| `verify_password(password, stored)` | 校验 |
| `issue_session(user_id, secret, ttl_seconds, now=None)` → `(token, exp)` | 签发会话：`dsess1.<base64url(JSON{u, exp})>.<HMAC-SHA256 hex>` |
| `verify_session(token, secret, now=None)` → `user_id` 或 `None` | 校验签名与过期 |
| `bearer(authorization)` | 从 `Authorization` 头取 Bearer 值 |

### `origin_path.py`

`object_key(scope, asset_id, file_path)`：`scope` 只能是 `legacy` 或 `v1`；`asset_id` 必须是数字；路径不能以 `/` 开头、不能含 `\`、`..`、空段或 `.` 段，否则抛 `ValueError`。返回 `assets/{id}/…`（legacy）或 `assets/v1/{id}/…`（v1）。

## worker 专用模块

### `job_route.py`

| 函数 | 说明 |
|---|---|
| `origin_of(msg)` | 消息带 `origin: "core"` 为 Core，其余一律当旧链路 |
| `job_table(origin)` | `vod_transcode_job` 或 `transcode_job` |
| `generation(job_id, claim_version)` | `"{job_id}-{claim_version}"` |
| `hls_prefix(origin, asset_id, job_id=None, claim_version=None)` | Core：`assets/v1/{a}/{gen}/`（必须给 job 与版本）；旧链路：`assets/{a}/` |
| `is_generation_prefix(prefix, asset_id=None)` | 是否任务专属前缀（清理只认这种） |
| `updates_episode(origin)` | 旧链路成功时还要更新剧集 |
| `accepts(origin, legacy_enabled)` | 路线 C：旧链路消息默认丢弃 |

### `fencing.py`

| 函数 | 说明 |
|---|---|
| `claim(c, origin, job_id, worker_id, lease_seconds)` | `PENDING`/`RETRYING` 可抢；`RUNNING` 只在租约过期后可抢 |
| `fence_held(c, origin, job_id, version)` | 任务仍为 `RUNNING` 且版本未变 |
| `renew_lease(c, origin, job_id, version, lease_seconds)` | 续租；同一秒内重复续租影响 0 行时回查围栏 |
| `mark_transcoding(conn, c, origin, asset_id, job_id, version)` | 显式事务：先 `SELECT … FOR UPDATE` 锁任务行，再把资产改为 `TRANSCODING` |
| `update_asset_status(c, origin, asset_id, job_id, version, status)` | 资产状态 + 围栏一起更新，返回影响行数 |
| `commit_success(c, origin, job_id, version, asset_id, prefix, dur_ms, width, height, renditions=(), episode_id=None, poster_key=None)` | 成功事务的写入部分；调用方负责 begin / commit / rollback |
| `record_failure(c, origin, job_id, version, final, error, error_code=None, delay_ms=None)` | 写 `RETRYING` 或 `FAILED` |
| `apply_failure(c, origin, asset_id, job_id, version, job_changed, final)` | 失败收尾；围栏已丢时什么都不写 |
| `insert_event(c, job_id, event_type, reason=None)` | 在调用方事务里写 `vod_webhook_event` |
| `due_jobs(c, origin, pending_age_seconds)` | 补偿扫描要重新投递的任务 |

### `output_prefix.py` 与 `output_gc.py`

| 函数 | 说明 |
|---|---|
| `insert_writing(c, asset_id, job_id, version, prefix)` | 上传前登记 `WRITING` |
| `activate(c, asset_id, prefix)` | 成功事务内：自己 `ACTIVE`、同资产其他 `GARBAGE`；返回 True 才能提交 |
| `discard(c, prefix)` | 未提交成功的前缀 `WRITING → GARBAGE` |
| `promote_stale_writing(c)` | 过时的 `WRITING`（版本落后、任务不在 RUNNING、任务不存在）→ `GARBAGE` |
| `due_garbage(c, grace_seconds, limit)` | 过了宽限期的 `GARBAGE` |
| `still_deletable(c, row)` | 删前复核：仍是 GARBAGE、是该资产的专属前缀、不是当前 `hls_prefix` |
| `delete_prefix(s3c, bucket, prefix, asset_id, batch)` | 分页列出并批量删除；部分失败抛异常，下轮重试 |
| `mark_deleted(c, row_id)` | 置 `DELETED` |
| `gc_pass(c, s3c, bucket, grace_seconds, limit, batch, log=…)` → `(前缀数, 对象数, 跳过数)` | 一轮清理 |

### `retry_policy.py`

| 符号 | 说明 |
|---|---|
| `JobError(code, message, retryable=None)` | 可分类的失败；`retryable` 缺省按 `NON_RETRYABLE` 判断 |
| `FenceLost` | 围栏丢失 |
| `classify(exc)` → `(error_code, retryable)` | 认不出的异常按可重试处理 |
| `backoff_ms(attempt, base_ms, max_ms, jitter, rnd=random.random)` | `min(max, base × 2^(attempt-1))`，再按 jitter 随机缩短 |
| `plan_failure(origin, attempts, max_attempts, exc, base_ms, max_ms, jitter, rnd=…)` → `(final, error_code, delay_ms)` | 不可重试或次数用完即 final |

### `hls_verify.py`、`key_provider.py`、`transcode_template.py`

| 符号 | 说明 |
|---|---|
| `verify_hls(root, renditions, encrypted)` | 本地产物校验（拒绝半成品） |
| `local_manifest(root)` → `{相对路径: 字节数}` | 本地清单 |
| `verify_remote(local, remote, prefix)` | 上传后核对远端（名字、大小、无多余对象） |
| `key_uri(origin, asset_id)` | 旧链路 `/keys/{id}`，Core `/keys/v1/{id}` |
| `PlaintextKeyStore.get_or_create(…)` | `INSERT IGNORE` + 回读，重试复用同一把 key |
| `transcode_template.parse_ladder(raw)` / `load(c, job_id)` | 解析与读取模板，详见 [模型选择与 IP 检测](2-5-模型选择与-IP-检测.md) |
