# CLI 系统

**导航**: [Wiki 目录](index.md) | 上一页: [架构设计](2-架构设计.md) | 下一页: [配置系统](2-2-配置系统.md)

<details>
<summary>相关源码文件</summary>

- `scripts/dlq.py`
- `api/migrate_core.py`
- `scripts/fault_inject.py`
- `scripts/kill_recover_submit.py`
- `scripts/*.py`（检查与验收脚本）
- `docker-compose.yml`
- `README.md`（「检查」「Phase 3」「路线 A」「路线 C」）

</details>

> **适用范围说明**：本仓库**没有**一个统一的命令行程序（没有 `bin/`、没有 `console_scripts` 入口，也没有 `argparse` 子命令汇总的主程序）。服务都以容器方式运行。本页把仓库里真实存在的命令行入口整理成一个「CLI 体系」：Compose 命令、运维脚本、检查脚本和构建命令。

## 入口一览

| 类别 | 入口 | 运行位置 | 用途 |
|---|---|---|---|
| 编排 | `docker compose …` | 仓库根目录 | 起停服务、看日志、扩容 Worker |
| 运维 | `scripts/dlq.py` | Worker 容器内（挂载 `scripts/`） | 查看、重放死信队列里的 Core 任务 |
| 运维 | `api/migrate_core.py` | `api` 容器内 | 把旧链路上的剧集迁到 Core |
| 故障演练 | `scripts/fault_inject.py` | 宿主机（Compose 已启动） | kill / dup / minio / rabbitmq / cancel / gc 六个场景 |
| 故障演练 | `scripts/kill_recover_submit.py` | Compose 网络内 | 提交任务后退出，供手动杀 Worker 观察恢复 |
| 检查 | `scripts/contract_check.py`、`scripts/test_*.py` | 宿主机，不需要 Docker（`test_fencing_mysql.py` 需要 MySQL） | 契约与单元测试 |
| 验收 | `scripts/e2e.py`、`scripts/*_live.py`、`browser_check.py` | 宿主机，需要 Compose 栈 | 端到端与浏览器验收 |
| 构建 | `mvn test`、`npm ci && npm run build` | `vod-api/`、`console/` | Java 测试、控制台构建 |

完整参数见 [命令参考](3-1-命令参考.md) 与 [CLI 模块 API](5-1-CLI-模块-API.md)。

## 命令路由

### 运维脚本如何连接服务

运维脚本不经过 HTTP 接口，而是直接复用服务自己的模块和连接：

```mermaid
flowchart LR
    subgraph WorkerContainer["worker 容器（docker compose run）"]
        DLQ["scripts/dlq.py"] --> WC["worker/common.py<br/>db() · mq_channel() · publish()"]
    end
    subgraph ApiContainer["api 容器（docker compose exec）"]
        MIG["migrate_core.py"] --> MAIN["main.py · vod_client.py"]
    end
    WC --> MySQL[(MySQL)]
    WC --> MQ[[RabbitMQ]]
    MAIN --> VAPI["vod-api /api/v1"]
    MAIN --> S3[(MinIO 源桶)]
```

- `dlq.py` 用 `argparse` 子命令 `list` / `replay`。`replay` 只接受库里 `FAILED` 的 Core 任务，以数据库为准重置任务与资产、写新 outbox，提交后再从 DLQ 移除原消息；遇到已删除资产拒绝重放。不符合条件时退出码 2。
- `migrate_core.py` 导入 `main` 模块复用 Demo 的 Core 适配逻辑：为每个待迁剧集在 Core 开上传会话，在源桶里服务端复制旧原片，再调 complete。可重复运行。
- `fault_inject.py` 通过 `docker compose` 子进程停启容器、临时改 Worker 环境变量，然后通过 HTTP 调 Core API 并检查结果。

### 检查脚本的组织方式

- `scripts/test_*.py` 是 `unittest` 风格或断言脚本，CI 逐个运行，**任何非零退出或输出中出现 `skipped=` 都算失败**（`.github/workflows/ci.yml`）。
- `*_live.py` 和 `e2e.py` 打印每一项检查和最终通过数，全过时退出码 0，否则 1。

## 典型命令流程

**日常起停**

```bash
docker compose up -d --build
docker compose logs -f worker
docker compose up -d --scale worker=2        # Worker 横向扩容
docker compose down                          # 保留数据卷
```

**处理死信**

```bash
docker compose run --rm --no-deps -v "$PWD/scripts:/scripts:ro" worker python /scripts/dlq.py list
docker compose run --rm --no-deps -v "$PWD/scripts:/scripts:ro" worker python /scripts/dlq.py replay --job-id 12
```

**迁移旧剧集到 Core**

```bash
docker compose exec api python migrate_core.py --dry-run   # 只列出要迁的集
docker compose exec api python migrate_core.py             # 真迁
```

还在转码中的旧任务需要先设 `WORKER_LEGACY_ENABLED=1` 排空。

**故障注入**

```bash
python3 scripts/fault_inject.py                          # 全部场景
python3 scripts/fault_inject.py --only kill,cancel       # 指定场景
```

## 与配置、环境和服务的集成点

| 脚本 | 读取的配置 | 连接的服务 |
|---|---|---|
| `dlq.py` | 容器内 `MYSQL_*`、`AMQP_URL`（来自 Compose 的 `x-app-env`） | MySQL、RabbitMQ |
| `migrate_core.py` | `api` 容器环境（`VOD_API_BASE`、`VOD_API_KEY`、S3 变量） | vod-api、MinIO、MySQL |
| `fault_inject.py` | 宿主机环境、`.env` | Docker、Nginx `:8080` |
| `platform_live.py` / `console_live.py` | `VOD_BASE`、`HTTP_PORT`、`VOD_ADMIN_USERNAME` / `VOD_ADMIN_PASSWORD`（环境变量或 `.env`） | Nginx、MySQL（可选） |
| `core_live.py`、`drama_vod_live.py`、`kill_recover_submit.py` | 按「在 Compose 网络内运行」编写，`BASE=http://nginx:8080` | 需用 host 网络的一次性 Worker 容器运行（见 README「路线 A」） |
