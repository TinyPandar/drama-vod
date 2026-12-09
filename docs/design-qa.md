# 设计追问问答（plan/capacity，2026-11-27）

每条回答后面的「证据」指向代码、测试、故障注入场景或压测数据；没有证据的说法标 **设计上**（按设计应当如此，没专门验证）或 **未验证**。
压测数字都来自一台开发机（i3-12100F 4 核 8 线程，Docker Desktop，k6 与被测栈同机），只能当相对值看，详见 `docs/capacity.md` 开头。

---

## 1. 为什么不拆成更细的微服务？

现在的边界是按「变化原因和扩展方式不同」划的，已经够用：

- **vod-api**（Java）：控制面——租户、Key、上传会话、资产、任务、模板、Webhook、用量。请求短、靠 MySQL，按 QPS 扩。
- **worker**（Python + FFmpeg）：CPU 密集的转码，按片源量扩，独立部署、独立 `--scale`。
- **nginx**：签名校验 + 缓存 + 上传网关，按带宽扩，本来就该在最靠近观众的地方。
- **Demo api**：客户，不是 Core 的一部分。

再细拆（比如把上传、播放授权、用量拆成独立服务）会带来跨服务事务和一致性问题：complete 要在一个事务里「占配额 + 改资产 + 建任务 + 写 outbox」（`UploadService` / `QuotaService` 的加锁顺序注释），拆开就得做分布式事务或补偿。压测也没有显示需要拆：

- 第 2 步修完以后，开播每请求只要约 0.63 ms vod-api CPU【实测，`docs/capacity.md` A1】，示例 2（10 万在线）也只要约 5 核；先撞墙的是带宽、转码 CPU 和 Demo 自己，不是控制面单体。
- 横向扩控制面不需要拆服务：vod-api 无状态（限流额度在 Redis 共享、Key 缓存是进程内且有失效上限），可以直接多实例（第 4 步：3 个实例合计放行 1697 次 = 1 个实例的 1698 次【实测】）。

**什么时候该拆**：某一块的扩展需求和其他部分明显背离、且有压测证据（例如用量统计写入量远超控制面其他请求）；或团队需要独立发布。目前**未出现**。

## 2. 为什么 worker 和 vod-api 共用数据库？代价是什么？什么时候该改？

**为什么**：任务状态机的正确性靠数据库的条件 UPDATE（围栏）。worker 领取、续租、成功提交、失败收尾都是「带 `claim_version` 的条件 UPDATE」，和 vod-api 的取消、重转在同一张表上靠行锁串行（`worker/fencing.py`、`TranscodeService`）。共库让「任务 SUCCEEDED + 资产 READY + 输出前缀切换 + Webhook 事件」能在**一个事务**里提交（`fencing.commit_success`），不需要分布式事务。证据：`scripts/test_fencing_mysql.py`（真 MySQL 8.4，34 个用例，含取消与成功事务的锁等待、GC 与提交不死锁）。

**代价**：
- 每台转码机都持有 MySQL 写权限，安全边界大（[开发记录「容量与性能」](history.md#分支方案容量与性能plancapacity)的「现状」已列）。**设计上**的问题，没有压测证据。
- MySQL 连接数随 worker 副本数增长：每个 worker 处理一个任务时用 1 条连接 + 心跳 / sweeper / GC 各自短连接（`worker/common.py` `db()` 每次新建）。第 4 步最多 8 个副本，没有遇到连接数问题【实测范围内】；几百个副本**未验证**。
- worker 的 SQL 要跟着 vod-api 的表结构演进（Flyway 在 vod-api 里），两边必须一起发布。

**什么时候该改**：worker 要跨机房 / 跨云部署、或接云端托管转码时（开发记录「容量与性能」的「尚未拍板」已写，等本轮数据后决定）。改法（**设计上**）：worker 只通过 vod-api 的内部接口（或消息）上报「领取 / 续租 / 完成 / 失败」，vod-api 在本地事务里执行现在 `fencing.py` 里那些条件 UPDATE；围栏语义不变，只是执行位置从 worker 搬到 vod-api。代价是多一跳和 vod-api 需要扛续租流量（每个在跑的任务每 `WORKER_HEARTBEAT_SECONDS` 一次）。

## 3. 数据库成为瓶颈时怎么办？

按代价从低到高（这一节都是**设计上**，本轮只实施了第 1 条）：

1. **先把热路径上的读写挪走**（已做，有前后数字）：
   - 开播用量：每次开播对同一行 `UPDATE` → Redis 累加、每 10 秒批量写回。开播从约 200 QPS 到约 2400–3000 QPS【实测，第 2 步 ①】。写回不丢不重有 H2 / MySQL / Redis 测试和栈上一致性核对（47646 次全对上）。
   - Key 鉴权：每请求一次 JOIN 查询 → 进程内缓存（ttl 5 秒）。`auth_only` 从 6017 到 11811 QPS，这部分 MySQL CPU 从 1.25 核到 0.01 核【实测，第 2 步 ④】。
   - 还没做、候选：开播的 `readyAsset` 主键查询（每 token 1 次，约 0.14 ms MySQL CPU【实测】）。要缓存就得像 Key 一样给出删除资产后的失效上限；目前数据没证明它是瓶颈，没做。
2. **读写分离**：控制台列表、用量历史、对账这些读放到只读副本；条件 UPDATE、围栏、配额必须留在主库。
3. **按租户拆库（分库分表）**：几乎所有表都带 `tenant_id`，任务 / 资产 / 会话的锁都在单租户范围内（`QuotaService.lockTenant`），按租户路由到不同库在模型上是可行的；跨租户的只有管理端列表和清理任务，需要改成逐库扫描。本轮不实现。
4. **流水表**（Webhook 投递、outbox、幂等键）已有保留期清理（`RetentionCleanup`），防止无限增长。

## 4. 怎么保证同一任务不会被两个 worker 都做成功？

**版本号围栏 + 每次 claim 专属输出前缀**：

- 领取：`UPDATE … SET status='RUNNING', claim_version=claim_version+1, locked_until=NOW()+租约 WHERE id=? AND (status IN ('PENDING','RETRYING') OR (status='RUNNING' AND locked_until<NOW()))`（`fencing.claim`）。租约内的重投不会抢（`test_lease_valid_blocks_claim_and_expired_lease_allows_it`）。
- 之后所有写入都带自己拿到的 `claim_version`：续租、改资产状态、失败收尾、成功提交（`fencing.py` 各函数）。版本变了（被接手、被取消、主动放弃）就写不进去（`StaleClaimCannotWrite`、`CancelFence`、`ReleaseLease`，真 MySQL）。
- 成功提交在一个事务里先写任务 SUCCEEDED（带版本），影响 1 行才写资产 READY 并把 `vod_output_prefix` 切到本次前缀（`commit_success`、`output_prefix.activate`）。每次 claim 写自己的前缀 `assets/v1/{asset}/{job}-{claim}/`，旧进程即使还在上传也只会写进自己的前缀，最后被判为垃圾、过宽限期删除（`OutputPrefixLifecycle`）。
- 故障注入：`dup`（2 个 worker + 每个任务额外投递 3 次 → 每个 (job, claim_version) 只有一个进程 `job_start`，每个任务 `job_done` 恰好一次）、`kill`、`cancel`、`gc`、`stop` 全部通过（第 3 步，7/7）。

## 5. worker 被杀 / 扩缩容时任务怎么办？

- **被 SIGKILL / 宕机**：消息没 ack，连接断开后 RabbitMQ 重投；任务行还是 RUNNING，租约（默认 1800 秒）过期后别的 worker 才能领到，sweeper 也会补投（`due_jobs`）。故障注入 `kill` 通过（`claim_version` ≥ 2）。代价是最坏要等一个租约。
- **正常停止 / 缩容（SIGTERM，本轮新增）**：不再领新任务；手上的任务在 `WORKER_STOP_GRACE_SECONDS`（默认 45）内做完就照常提交；做不完就杀 ffmpeg、把自己的 WRITING 前缀置 GARBAGE、`fencing.release_lease`（任务回 PENDING、`claim_version`+1、`attempts`−1）、消息 `nack(requeue)`，别的 worker 立即领。compose `stop_grace_period` 60 秒。
  - 证据：故障注入 `stop`（租约故意设 600 秒、宽限 5 秒，转码中 `docker stop`）：6.0 秒退出（exit 0），**6.2 秒**被另一个 worker 接手，20.8 秒 READY，`claim_version` 1→3，`attempts`=1，旧进程 `job_done`=0【实测】。空闲 worker `docker stop` 0.5 秒退出【实测】。
  - 单测：`GracefulShutdownTest` 8 个（宽限期到点杀 ffmpeg 并放弃、宽限期内完成照常提交、放弃失败按围栏丢失处理、停止后到达的消息退回不开工…）；`ReleaseLease` 4 个（真 MySQL：放弃后旧版本六种写入全被挡、别人立即领到、已取消的不能放）。
- **扩容**：`WORKER_REPLICAS` / `--scale` 起新副本，`prefetch_count=1`，新副本立刻从队列领。同机吞吐 1→2→3 个副本 +17% / +6%，之后不涨（宿主机满载）【实测，第 4 步】。按队列长度自动扩缩**只设计不实现**：用 RabbitMQ 的 `transcode` 队列深度（Prometheus 已抓 `rabbitmq_prometheus`）驱动副本数，缩容依赖上面的优雅退出。

## 6. 播放路径为什么能扛量？

- **分片拉取不碰后端**：`/hls/v1/{sig}/{exp}/{asset}/{gen}/…` 在 nginx 用 `secure_link` 校验签名和过期时间（`nginx/templates/default.conf.template`），缓存键不含签名，不同观众命中同一份缓存；产物按 claim 前缀不可变，`proxy_cache_valid` 长缓存、客户端 `immutable`，`proxy_cache_lock` 防止并发未命中击穿。实测命中路径约 9.1k 请求/秒时 nginx 只用约 1.5 核，上限被同机压测机卡住、**没测到 nginx 上限**【实测下限】。
- **开播（签 token）很轻**：修完后每请求约 0.63 ms vod-api CPU、0.14 ms MySQL CPU【实测】；签名是本地 HMAC，不调外部服务。
- **没扛量的部分（如实说明）**：
  - 冷缓存回源经 Demo 的 FastAPI（`api/main.py` `/internal/origin`），单副本约 100 对象/秒，4 副本约 210 对象/秒【实测】；新片首播或缓存淘汰时是薄弱点。
  - 出口带宽：1 万人在线约 26 Gbit/s【推算】，单台 nginx 不够，必须 CDN / 多边缘；签名方案（`secure_link`）是 CDN 也能做的标准做法，**设计上**可以平移。
  - 加密资产的取 key（`/keys/v1/`）每次都到 vod-api、按 IP 限流，**没压测**。

## 7. 限流在多实例下怎么工作？

`RateLimiter`（`vod-api/src/main/java/vod/ratelimit/RateLimiter.java`）是令牌桶，配了 `REDIS_URL` 时每个请求执行一次 Redis Lua：用 Redis 自己的 `TIME` 算补充的令牌、扣减、写回，整个脚本在 Redis 里原子执行，所以多个 vod-api 实例扣的是同一个桶。按**租户**限流（不是按 Key），同一租户的多把 Key 共享额度。Redis 出错时 fail-open 到进程内存桶（只对单实例有效）并打限频日志——这是有意的取舍：限流故障不应让全部租户 API 不可用。

证据：
- 第 4 步栈上实测（默认 50 rps / 突发 200，32 并发 × 30 秒，经 nginx 轮询）：1 个实例放行 1698 次；3 个实例合计放行 **1697** 次（559 / 562 / 576），与「突发 + 速率 × 时长 = 1700」一致，额度没有乘以 3【实测】。
- `RateLimitTest`（vod-api 单测）。
- 代价：每个租户请求多一次 Redis 往返。诊断显示关掉限流后 `auth_only` 从 6017 到 7766 QPS【实测】，即限流约占这条最短路径 23% 的吞吐；可接受，没优化。

## 8. 缓存与撤销之间的一致性取舍

本轮加了两处缓存 / 暂存，各自的取舍：

| 缓存 | 允许的延迟 | 精确生效的 | 配置 | 证据 |
|---|---|---|---|---|
| Key 鉴权（`ApiKeyCache`，进程内） | 别的实例上撤销 Key / 停用租户、或直接改库：**最多 ttl**（默认 5 秒） | Key 到期（`expires_at`）；本实例经管理接口撤销 / 轮换 / 停用（提交后立即清该租户）；未知 Key 不缓存 | `VOD_AUTH_KEY_CACHE_TTL_MS`，0 关闭 | `ApiKeyCacheTest`（可控时钟）、`ApiKeyCacheH2Test` / `ApiKeyCacheMysqlTest`（直接改库撤销 / 停用后 ≤ ttl + 0.5 秒变 401；1 秒后到期的 Key 在 2.2 秒时已 401） |
| 开播用量（Redis 暂存 + 写回） | 用量展示最多晚一个写回周期（默认 10 秒）；Redis 自身重启最多丢约 1 秒（AOF everysec） | 写回不丢不重：快照 id 与累加同事务，提交后才删快照 | `VOD_USAGE_PLAY_FLUSH_INTERVAL_MS`；Redis 不可用自动退回直接写库 | `PlayUsageFlusherH2Test` / `MysqlTest`（含两实例同写一个快照只算一次）、`RedisPlayCounterTest`、栈上 47646 次全对上 |

**没有缓存的**：资产状态（删除资产后开播立即 404，`deletedAssetIsNotPlayableImmediately`）；Demo 自己的 `ep:{id}` 缓存是之前就有的，由写入方删除。

**取舍的理由**：Key 缓存的 ttl 就是「撤销后最多还能用多久」的上限，和吞吐直接挂钩（ttl 0 = 原行为、每请求查库）。5 秒是开发默认，不是安全承诺；对撤销要求更严的部署可以调小或设 0，也可以**设计上**加 Redis pub/sub 的主动失效把跨实例延迟降到接近 0（本轮没做）。已签出的播放 token 和签名地址不受 Key 撤销影响，按自己的有效期（默认 600 秒）过期——这是原有语义，本轮没改。
