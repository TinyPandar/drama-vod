# drama-vod：短剧点播示例

[![CI](https://github.com/TinyPandar/drama-vod/actions/workflows/ci.yml/badge.svg)](https://github.com/TinyPandar/drama-vod/actions/workflows/ci.yml)
[![Compose live](https://github.com/TinyPandar/drama-vod/actions/workflows/compose-live.yml/badge.svg)](https://github.com/TinyPandar/drama-vod/actions/workflows/compose-live.yml)

一套用 Docker Compose 一条命令就能跑起来的点播系统，分两部分：

- **VOD Core 视频云**：Java 21 + Spring Boot 控制面（`vod-api`）加 Python/FFmpeg 转码 Worker。提供直传上传（含分片续传）、多码率 HLS 转码、播放签名与加密、多租户与 API Key、Webhook、用量配额和 Vue 管理控制台，接口在 `/api/v1`。
- **短剧 Demo**：视频云的第一个客户（FastAPI，`api/`），负责剧集、观众账号、金币解锁和手机 / 电脑都能用的播放页。上传、转码、播放都经视频云。

另有独立的推荐服务 `rec-service`（首页、相关推荐、看完换一部），不在播放链路上。

## 架构

```mermaid
flowchart LR
    viewer["观众：播放页 + hls.js"] --> nginx
    ops["租户 / 管理员：Vue 控制台"] --> nginx
    nginx["nginx :8080<br/>静态页与反代<br/>HLS 签名校验与缓存"] -->|/api| api["api<br/>短剧 Demo"]
    nginx -->|/api/v1| vod["vod-api<br/>视频云控制面"]
    nginx -->|HLS 回源| api
    api -->|播放 token、上传| vod
    vod -->|转码消息| mq[(RabbitMQ)]
    mq --> worker["worker<br/>FFmpeg 转码"]
    worker -->|读源片、写 HLS| minio[(MinIO)]
    api -->|读 HLS 分片| minio
    vod --> db[(MySQL / Redis)]
    api --> db
    worker --> db
    rec["rec-service :8088<br/>推荐，Demo 侧待接入"] --> db
```

媒体流程：**预签名直传 → RabbitMQ → FFmpeg 多码率 HLS → Nginx 签名校验与缓存 → hls.js 播放**。HLS 桶保持私有，Nginx 经 API 回源；付费集是 AES-128 加密的 HLS，播放时凭视频云签发的播放 token 取密钥。MySQL 保存业务数据，Redis 做热点缓存、计数和限流，Prometheus 是可选监控。

| 服务 | 技术 | 职责 |
|---|---|---|
| `nginx` | Nginx 1.27 | 唯一入口（8080）：播放页和控制台静态文件，反代 `/api`、`/api/v1`；HLS 签名校验与边缘缓存；预签名上传网关（9000） |
| `api` | Python 3.12 / FastAPI | 短剧 Demo：剧集、观众账号与金币、播放接口（向视频云要播放 token）；兼任 HLS 分片回源 |
| `vod-api` | Java 21 / Spring Boot | 视频云控制面：上传会话、资产生命周期（标题标签、删除、清理）、转码任务、播放 token、租户与 API Key、Webhook、用量与配额、管理后台 |
| `worker` | Python 3.12 / FFmpeg | 转码：多码率 HLS 和封面；租约 + 心跳防止重复处理，失败分类重试，过期产物清理 |
| `rec-service` | Python 3.12 / FastAPI | 推荐（内部接口，8088），见下文 |
| `mysql` · `redis` · `rabbitmq` · `minio` | | 业务数据 · 缓存与计数 · 转码消息 · 对象存储（源片和 HLS） |
| `prometheus` | | 可选监控（`--profile obs`） |

## 快速开始

需要 Docker 与 Compose 插件。dev 下不写 `.env` 也能起栈，缺的口令和密钥只会打警告；生产或共享环境照 [`.env.example`](.env.example) 生成 `.env`（不要提交）并设 `VOD_ENV=prod`，这时密钥为空或太短的服务会拒绝启动。

```bash
docker compose up -d --build
docker compose ps
docker compose --profile obs up -d prometheus   # 可选监控
```

| 地址 | 用途 |
|---|---|
| http://localhost:8080 | 短剧播放页（`?ep=1` 打开指定集；页头登录 / 注册，付费集用演示金币解锁） |
| http://localhost:8080/vod-console/ | 管理控制台（Vue；管理员账号来自 `VOD_ADMIN_USERNAME` / `VOD_ADMIN_PASSWORD`） |
| http://localhost:8080/console.html | 旧版静态控制台（只粘贴 API Key） |
| http://localhost:8080/api/... | 短剧 Demo API |
| http://localhost:8080/api/v1/... | 视频云 API |
| http://localhost:9000 | 预签名上传网关 |
| http://localhost:9001 | MinIO 控制台 |
| http://localhost:15672 | RabbitMQ 管理台 |
| http://localhost:9090 | Prometheus（需启用 `obs` profile） |
| http://localhost:8088 | 推荐服务（内部接口，需要 `X-Rec-Service-Key`） |

- 网页静态文件挂载自 `nginx/html`，改完刷新即可；改了 API 或 Worker 后运行 `docker compose up -d --build api worker vod-api`。
- 控制台源码在 `console/`，`npm ci && npm run build` 会更新 `nginx/html/vod-console/`（构建产物要一起提交，CI 会检查）。
- 手机访问用运行 Docker 那台主机的局域网地址。
- Docker 守护进程以 `--iptables=false` 运行时，叠加 `docker-compose.noiptables.yml`；普通 Docker Desktop / Linux 不需要。

## 目录结构

| 目录 | 内容 |
|---|---|
| `api/` | 短剧 Demo（FastAPI）：剧集、观众账号与金币、播放接口，以及旧版上传 / 播放接口和视频云适配层 |
| `vod-api/` | 视频云控制面（Java 21 / Spring Boot）、Flyway 迁移及测试 |
| `worker/` | 转码 Worker（Python / FFmpeg） |
| `rec-service/` | 推荐服务，见 [rec-service/README.md](rec-service/README.md) |
| `console/` | 管理控制台源码（Vue + TypeScript） |
| `nginx/` | Nginx 配置模板；`nginx/html/` 是短剧播放页和控制台静态文件 |
| `mysql/`、`rabbitmq/`、`prometheus/` | 数据库初始化、RabbitMQ 插件、Prometheus 抓取配置 |
| `scripts/` | 契约检查、测试脚本和需要整套 Compose 的验收脚本 |
| `loadtest/` | k6 压测与容量测量 |
| `docs/` | 决策记录、接口契约、容量模型、开发记录，见下文「文档」 |
| `docker-compose*.yml` | 本地编排，以及验收和压测用的叠加文件 |

## 测试与检查

两个 GitHub Actions 工作流：

- **CI**（`.github/workflows/ci.yml`）：push 到任意分支、向 `main` 提 PR 时跑，三个 job 并行。`vod-api` 用 `mysql:8.4` 服务容器跑 `mvn -B test`（MySQL 用例缺失或被跳过算失败）；`python` 跑 `contract_check.py`、全部 `scripts/test_*.py` 和 `rec-service` 的 pytest（任何脚本非零退出或出现 skipped 算失败）；`console` 跑 `npm ci && npm run build`，并检查提交的 `nginx/html/vod-console/` 没过期。每个 job 末尾还有静态检查（见下）。
- **Compose live**（`.github/workflows/compose-live.yml`）：push 到 `main`、`plan/**`、`fix/**`，向 `main` 提 PR，以及手动触发时，起整套 Compose 栈跑全部验收脚本；每天定时跑一次并加跑故障注入。密钥是运行时生成的随机值，不用 GitHub secrets。

两个工作流都不发布、不部署。

### 不需要 Docker 的检查

```bash
python -m pip install -r api/requirements.txt -r worker/requirements.txt httpx==0.28.1
python -m pip install -r rec-service/requirements-dev.txt
python scripts/contract_check.py
# 全部跑完，有任何一个失败就以非零退出（放在子 shell 里，exit 不会关掉当前终端）
(status=0; for f in scripts/test_*.py; do python "$f" || { echo "失败：$f"; status=1; }; done; exit $status)
python -m pytest -c rec-service/pytest.ini rec-service
```

- `test_poster.py`、`test_worker_reliability.py` 要本机 FFmpeg；`test_fencing_mysql.py` 要连 MySQL（`MYSQL_HOST` / `MYSQL_PORT` / `MYSQL_USER` / `MYSQL_PASSWORD`，可以连 Compose 里的 MySQL）。
- `scripts/nginx_local_check.py` 需要本机带 `secure_link` 模块的 nginx。
- 视频云：在 `vod-api/` 下 `mvn test`（Java 21 + Maven）。MySQL 用例用 `VOD_TEST_MYSQL_URL` / `VOD_TEST_MYSQL_USER` / `VOD_TEST_MYSQL_PASSWORD` 指向一个 MySQL 8.4；覆盖率报告在 `vod-api/target/site/jacoco/index.html`，`python scripts/jacoco_summary.py` 打印摘要。
- 控制台：在 `console/` 下 `npm ci && npm run build`（含 `vue-tsc` 类型检查）。

### 整套 Compose 验收

和 Compose live 工作流同样的栈和顺序。需要本机 FFmpeg；浏览器类脚本需要 Playwright 的 Chromium，或用 `CHROME_BIN` 指向本机 Chrome / Edge。

```bash
# 在仓库根目录；.env 写好口令、密钥和 VOD_ADMIN_USERNAME / VOD_ADMIN_PASSWORD（不要提交）
export COMPOSE_PROJECT_NAME=drama-vod-live
export COMPOSE_FILE=docker-compose.yml:docker-compose.platform-live.yml:docker-compose.media-live.yml:docker-compose.lifecycle-live.yml
docker compose up -d --build
python -m pip install pymysql boto3 playwright && python -m playwright install chromium
set -a; . ./.env; set +a
inside() {  # 早期脚本假设在 Compose 网络里，用 host 网络的一次性 worker 容器跑
  docker run --rm --network host --add-host nginx:127.0.0.1 --add-host mysql:127.0.0.1 \
    -e MYSQL_HOST=mysql -e MYSQL_USER=vod -e MYSQL_PASSWORD="$MYSQL_PASSWORD" -e MYSQL_DB=vod \
    -v "$PWD/scripts:/scripts:ro" drama-vod-live-worker python "/scripts/$1"
}
python scripts/e2e.py               # 短剧 Demo 端到端：上传、转码、账号、解锁、加密集解码
python scripts/playback_live.py     # 视频云播放链路
python scripts/platform_live.py     # 租户、API Key、Webhook、用量
python scripts/media_live.py        # 分片续传上传、封面
python scripts/lifecycle_live.py    # 资产删除、上传过期清理
inside core_live.py
inside drama_vod_live.py
python scripts/browser_check.py     # 真实浏览器里 hls.js 播放
python scripts/console_live.py      # 管理控制台，只通过界面操作
python scripts/player_live.py       # 播放页：免费集、登录、解锁、加密集
REC_BASE=http://127.0.0.1:8088 python scripts/rec_live.py
MYSQL_HOST=127.0.0.1 MYSQL_USER=root MYSQL_PASSWORD="$MYSQL_ROOT_PASSWORD" python scripts/test_fencing_mysql.py
python scripts/fault_inject.py      # 故障注入，约 15 分钟
```

`scripts/kill_recover_submit.py` 是手动的 Worker 强杀恢复演练，也用上面的 `inside` 方式跑。

### 静态检查

命令和 CI 相同，在仓库根目录跑；配置和 baseline 见 `vod-api/pom.xml`、`vod-api/spotbugs-exclude.xml`、`ruff.toml`、`console/eslint.config.js`。

```bash
# vod-api：排版（palantir-java-format）和 SpotBugs；排版不对时 mvn spotless:apply 自动改
(cd vod-api && mvn -B spotless:check && mvn -B compile spotbugs:check)
# Python：Ruff 版本固定在 requirements-lint.txt；排版不对时 ruff format api worker scripts rec-service 自动改
python -m pip install -r requirements-lint.txt
ruff format --check api worker scripts rec-service
ruff check api worker scripts rec-service
# 只报告：Ruff 自己的默认规则集（CI 写进步骤摘要，不失败）
ruff check --isolated --config 'src = ["api", "worker", "scripts", "rec-service"]' --target-version py312 --line-length 120 --exit-zero --statistics api worker scripts rec-service
# 控制台：ESLint，有警告也算失败；vue-tsc 仍在 npm run build 里
(cd console && npm ci && npm run lint)
```

格式化提交登记在 `.git-blame-ignore-revs`，本地 `git config blame.ignoreRevsFile .git-blame-ignore-revs` 后 `git blame` 会跳过它们。

### 压测

```bash
export MSYS_NO_PATHCONV=1 COMPOSE_PROJECT_NAME=drama-vod-cap COMPOSE_PATH_SEPARATOR=:
export COMPOSE_FILE=docker-compose.yml:loadtest/docker-compose.loadtest.yml
docker compose up -d --build
loadtest/run.sh fixtures 24 30      # 一次：24 个 30 秒片源 + 一部剧两集，等 READY
loadtest/baseline.sh                # 全部基线场景（约 35 分钟）；ONLY="play_core hls_hit" 只跑部分
loadtest/run.sh k6 play_core 64 60s # 单个场景：场景 并发 时长
```

压测工具是 k6，在容器里跑。容量模型和推算方法见 [docs/capacity.md](docs/capacity.md)，场景说明和历次实测见 [开发记录「容量与性能」](docs/history.md#分支方案容量与性能plancapacity)。

## 推荐服务（`rec-service/`）

和 `api/`、`worker/` 并列的推荐域服务，端口 8088，详细说明见 [rec-service/README.md](rec-service/README.md)，决策见 [docs/decisions.md](docs/decisions.md)「2026-12-06 新增推荐域服务，不拆 Core」。

- **不在播放链路上**：播放 token、HLS、密钥和 Nginx 回源都不经过它，推荐挂了不影响开播；`vod-api` 仍是模块化单体。
- **推荐单位是剧**：同剧下一集由 Demo 自己做（`ep_no + 1`），推荐服务负责首页、相关推荐和「看完一部换一部」。
- **数据隔离**：自己的 MySQL 库 `rec`（只建 `rec_*` 表）、Redis `rec:` 前缀、RabbitMQ `rec.events` 交换机，复用同一组容器。
- **在线链路**：多路召回（hot / new / i2i / tag / continue / explore）→ 去重 → 可配置的线性加权 → 重排（已看完下沉、相邻同标签上限、24 小时曝光疲劳、尾部探索）→ 游标分页。离线任务算热度、剧与剧的共现和用户画像。
- **降级**：单个召回通道失败就跳过，排序失败用召回分兜底，Redis 不可用就读 MySQL；推荐整体不可用时 Demo 退回 `/api/rank/hot`，再退 `/api/dramas`。
- **契约**：[`docs/contracts/rec-service.openapi.yaml`](docs/contracts/rec-service.openapi.yaml)，以及目录、行为事件两个 JSON Schema；HTTP 与 MQ 两条入口共用同一份 JSON。

```bash
docker compose up -d --build rec-service
curl -s localhost:8088/healthz
# 已有数据卷不会重跑 initdb，rec 库要手工建一次（见 rec-service/README.md「已有数据卷」）
```

## 已知边界

短剧 Demo：

- 账号只有用户名口令，没有找回口令、邮箱或手机验证，也没有真实支付；金币只在注册时发放，没有充值。会话 token 不能单独吊销（只能换 `DEMO_SESSION_SECRET` 或等过期）。
- 和视频云的对账靠轮询（默认每 5 秒），不用 Webhook：Demo 在内网，视频云的 SSRF 检查会拒绝内网回调地址。
- 换片后旧的视频云资产不会自动删除，可在控制台或用 `DELETE /api/v1/assets/{id}` 删。
- 旧 Demo 的读接口（`/hls/`、`/keys/{id}`、`/api/playback/`）只为迁到视频云之前发出的地址保留；旧剧集用 `api/migrate_core.py` 迁移，只处理 READY 的剧集。
- 播放计数定时回刷，不保证精确一次。
- 推荐服务还没接入：目录和行为事件的发送由 `api/` 负责，具体位置见 [rec-service/README.md](rec-service/README.md)。

播放与资产：

- Worker 只输出 HLS/TS，没有 fMP4/CMAF、H.265、Widevine/FairPlay DRM 或多 CDN 调度。
- iPhone / Safari 原生播放加密集的播放列表改写，只用 ffmpeg 不带请求头的方式验证过，没在真机上测过。
- 删除资产后，Nginx 边缘缓存里的播放列表和分片在缓存有效期内仍可能被拿到；没有 CDN 刷新。
- Phase 4 之前的固定前缀 `assets/v1/{id}/` 和旧 Demo 的 `assets/{id}/` 删资产时不会被清理。
- 软删除的资产和任务行永久保留；没有 `asset.deleted` Webhook 事件；V14 迁移之前创建的资产 `created_at` 不准。

验收与容量：

- `core_live.py`、`drama_vod_live.py`、`kill_recover_submit.py` 仍按「在 Compose 网络里运行」编写，要用上面的 `inside` 方式跑。
- 容量数字都来自一台开发机，换机器要重测，见 [docs/capacity.md](docs/capacity.md) 开头。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/decisions.md](docs/decisions.md) | 产品与协作决策记录（2026-11-15 起） |
| [docs/history.md](docs/history.md) | 开发记录：各轮分支方案与实现说明，按时间倒序 |
| [docs/phase-0-contract.md](docs/phase-0-contract.md) | 旧接口兼容约定，以及各阶段新增接口的状态码 |
| [docs/contracts/](docs/contracts/) | 当前 HTTP 接口的 OpenAPI、转码消息 Schema、HLS 签名测试向量、推荐服务契约 |
| [docs/capacity.md](docs/capacity.md) | 容量模型：实测底数、假设和推算 |
| [docs/design-qa.md](docs/design-qa.md) | 架构追问：每条指向代码、测试或压测数据，没有证据的注明「设计上」 |
| [docs/panda-vod-roadmap.html](docs/panda-vod-roadmap.html) | 路线图 |
| [docs/console-redesign/](docs/console-redesign/) | 管理控制台设计预览和验收截图 |
| [rec-service/README.md](rec-service/README.md) | 推荐服务：接口、配置、接入方式 |
| [.open_docs/](.open_docs/index.md) | 自动生成的项目 Wiki，按提交 `0f66e72` 编写，不含之后的容量、质量检测和推荐服务 |

## 协作约定

- 从 `main` 开分支。每一轮的分支方案（需求）和实现说明写在 [docs/history.md](docs/history.md) 最上面，README 只更新受影响的现状小节。
- 产品与协作上的决定记进 [docs/decisions.md](docs/decisions.md)。
- 口令和密钥只放在不提交的 `.env` 里，仓库、提交说明和报告里都不出现。
