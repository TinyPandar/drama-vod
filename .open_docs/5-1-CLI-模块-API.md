# CLI 模块 API

**导航**: [Wiki 目录](index.md) | 上一页: [参考](5-参考.md) | 下一页: [配置模块 API](5-2-配置模块-API.md)

<details>
<summary>相关源码文件</summary>

- `scripts/dlq.py`
- `api/migrate_core.py`
- `scripts/fault_inject.py`
- `scripts/e2e.py`、`scripts/console_live.py`、`scripts/platform_live.py`、`scripts/browser_check.py`
- `scripts/kill_recover_submit.py`

</details>

> **适用范围说明**：仓库没有独立的 CLI 程序或 CLI 库。本页把几个带参数的脚本当作「CLI 模块」，列出它们的参数、内部函数、输出与退出码，便于二次开发或在自动化中调用。按任务组织的用法见 [命令参考](3-1-命令参考.md)。

## `scripts/dlq.py`

运维工具，不是租户 API。在 Worker 镜像里运行，复用 `worker/common.py` 的连接。

### 参数

```text
dlq.py list   [--limit N=100]
dlq.py replay --job-id ID [--limit N=1000]
```

### 函数

| 函数 | 作用 |
|---|---|
| `parse(body)` | 解析 DLQ 消息体 |
| `is_core_message_for(msg, job_id)` | 判断消息是否是某个 Core 任务的 |
| `peek(ch, queue, limit)` | 读取消息但不确认（之后放回） |
| `job_state(c, msg)` | 查询消息对应任务在库里的状态 |
| `list_dlq(ch, conn, queue, limit)` | `list` 子命令：列出消息与库内状态，全部放回 |
| `replay_job(conn, job_id, message_fn)` | 只接受 `FAILED` 的 Core 任务：以库为准重置任务与资产、写新 outbox |
| `drop_from_dlq(ch, queue, job_id, limit)` | 提交后再把该任务的旧消息从 DLQ 移除 |
| `main(argv=None)` | 入口，返回退出码 |

### 退出码

| 码 | 含义 |
|---|---|
| 0 | 成功 |
| 2 | `replay` 的任务不符合条件（不是 `FAILED` 的 Core 任务，或资产已删除） |

## `api/migrate_core.py`

在 `api` 容器内运行，导入 `main` 模块复用 Demo 的 Core 适配逻辑。

### 参数

```text
migrate_core.py [--dry-run]
```

### 函数

| 函数 | 作用 |
|---|---|
| `candidates(conn)` | 选出 `episode.core_asset_id IS NULL`、旧资产 `READY`、且没有 `PENDING` / `SWITCHED` 的 `episode_core_upload` 的剧集 |
| `object_key_of(put_url, bucket)` | 从 Core 返回的 `put_url` 解析出目标对象键 |
| `migrate_one(row)` | 开 Core 上传会话（付费集加密）→ 源桶内服务端复制旧原片 → complete |
| `run(dry_run=False, out=print)` | 遍历候选并汇总结果 |

退出码：有失败为 1，否则 0。可以重复运行。迁移中途失败的剧集，需要等它的 Core 上传会话过期被清理后再运行（README「路线 C · 已知边界」）。

## `scripts/fault_inject.py`

### 场景

| 场景 | 函数 | 验证的行为 |
|---|---|---|
| `kill` | `scenario_kill` | 转码中强杀 Worker，另一个 Worker 在租约过期后接手 |
| `dup` | `scenario_dup` | 同一任务重复投递，只产出一份结果 |
| `minio` | `scenario_minio` | 任务 `RUNNING` 后停 MinIO，直到 Worker 报 `job_error` 或任务终态再恢复；最终 `READY` 或带 `error_code` 的 `FAILED` |
| `rabbitmq` | `scenario_rabbitmq` | RabbitMQ 停机期间 outbox 退避，恢复后发布成功 |
| `cancel` | `scenario_cancel` | 取消正在跑的任务，Worker 杀掉 FFmpeg、不写结果 |
| `gc` | `scenario_gc` | 两个 Worker 同一任务只有一个前缀 `ACTIVE`，垃圾前缀在缩短的宽限期后被删 |

### 运行方式与环境

- 在仓库根目录、Compose 已起好时运行；需要本机 ffmpeg 和 PyMySQL。
- 用缩短的租约 / 心跳重建 Worker 并 `--scale worker=2`，结束时恢复为 1 个 Worker（`--no-restore` 跳过）。
- 独立项目名的栈先 `export COMPOSE_PROJECT_NAME=…`；宿主端口改过时同时设 `HTTP_PORT` / `MYSQL_PORT`。
- 数据库口令从环境变量 `MYSQL_PASSWORD` 或 `.env` 读取，不打印。

参数表见 [命令参考](3-1-命令参考.md#scriptsfault_injectpy)。

### 主要辅助函数

`dotenv(name)`、`compose(*args)`、`http(method, path, …)`、`db()` / `one(sql)`、`job(id)`、`asset_status(id)`、`wait(fn, timeout)`、`worker_events(since)`（解析 Worker JSON 日志）、`worker_env(args)`、`scale_workers(n, env)`、`mp4(path, seconds)`（生成测试视频）、`upload` / `complete` / `submit`、`publish_duplicates`、`hls_object_count(prefix)`、`prefixes_of(job_id)`。

## 验收脚本的公共约定

| 项 | 约定 |
|---|---|
| 基础地址 | `e2e.py --base`（默认 `http://localhost:8080`）；`platform_live.py`、`console_live.py` 读 `VOD_BASE`，缺省 `http://localhost:${HTTP_PORT:-8080}` |
| 凭证 | 从环境变量或 `.env` 读（`dotenv()` 辅助函数）；`console_live.py` 缺管理员种子时直接退出并提示 |
| 输出 | 每项检查一行，最后汇总通过数 |
| 退出码 | 全部通过 0，否则 1 |
| 浏览器 | `CHROME_BIN` 指定可执行文件；`console_live.py --headed` 有界面运行、`--shots DIR` 保存截图 |

### `scripts/e2e.py`

```text
e2e.py [--base URL=http://localhost:8080] [--seconds 12] [--timeout 300]
```

`--seconds` 是生成测试视频的时长，`--timeout` 是等待转码的上限。脚本只用标准库，外加本机 ffmpeg / ffprobe。

### `scripts/browser_check.py`

用 `CHROME_BIN`（默认 `google-chrome`）以 `--headless=new` 启动浏览器，经 DevTools 协议打开播放页，检查 hls.js 播放、首帧、切档和预加载。需要 `websocket-client`。

### 早期脚本

`core_live.py`、`drama_vod_live.py`、`kill_recover_submit.py` 把 `BASE` 固定为 `http://nginx:8080`，需要在 Compose 网络或 host 网络的一次性容器里运行（见 [命令参考](3-1-命令参考.md)）。
