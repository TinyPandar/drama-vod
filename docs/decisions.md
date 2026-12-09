# 决策记录

本文件从 2026-11-15 起记录产品与协作决策。此前各阶段的方案写在对应分支的 README 里，这里不补写或改写那些历史决定。

## 2026-11-15 管理控制台改版方向与协作边界

**决定**

- 管理控制台这一轮先做界面改版，做成标准后台：左侧一列导航切页，右侧展示内容。登录页独立，登录后再进入这套布局。
- 导航分组已定：管理端为「租户与 Key」「模板」；租户端为「资产」「任务」「Webhook」「用量与配额」。当前页要高亮。右侧页头要能看出当前管理员和已选用的租户上下文，但不展示 Key 明文。
- 现有管理功能和租户功能都保留，不因改版丢失（上传与续传、取消 / 重试 / 重转、试播、Key 明文只显示一次等）。
- 未登录、未选 Key、Key 过期或失效时，页面给出明确说明和正确入口，不要把接口返回的 `unauthorized（401）` 当作主要提示。前端引导不能绕过服务端权限。
- 不改后端接口、鉴权与数据模型，不改旧「短剧场」播放页，不在本轮扩展 OAuth、完整 RBAC 或新业务。
- 本轮在 `plan/console-redesign` 只提交需求文档（README 分支方案和本决策记录）。界面视觉方案由 Fable 出，Frank 拍板；开发仍由 Frank 自行驱动 Claude 在该分支进行。没有 Frank 的明确指令，不自动启动设计或开发。
- 配色、字体家族、是否使用现成 UI 组件库等视觉与技术选型，Frank 尚未选定，不能写成已批准。（本条记录时的状态；同日确认见下一条。）

**原因**

- 检查现有控制台时，入口挤在顶部一行，看起来简陋；管理员登录后进入资产页，权限模型（管理登录与租户 Key 分开）没有被界面讲清楚，容易直接看到 401。
- Frank 明确要求先把后台整理成标准的左右布局，并按既有流程从 `main` 开分支、把需求写进该分支 README，而不是只在聊天里贴一段说明。
- 视觉方案交给 Fable，避免在需求里擅自指定配色或组件库；实现仍按既有分工，需求文档不写业务代码、不写技术设计，也不在这一步直接委派设计或开发。

**排除**

- 不把这一轮做成功能扩展或后端改造。
- 不把只出现在聊天里的说明当成已经落盘的需求。
- 不把未拍板的配色、UI 库或实现架构写成既定方案。

**未定**

- 配色、字体家族、圆角和装饰风格。
- 是否引入现成 UI 组件库、用哪一套。
- 侧栏在窄屏上的具体收纳方式。
- 「短剧场」入口在控制台里的具体位置。
- 除已定侧栏分组以外的其他视觉细节。

以上是本条记录时的状态。同日稍后 Frank 已确认 Fable 设计稿，对应未定项以下一条为准，不再把本条「未定」当作当前结论。

## 2026-11-15 Frank 批准 Fable 设计为实现基准

**决定**

- Frank 审阅 `docs/console-redesign/` 的设计预览后表示「风格可以，按这个做」。该稿成为把改版落到真实 Vue 控制台的实现基准：沿用预览，不另外扩做深色模式。
- 已确认的视觉与交互约定：
  - 浅色后台，主色靛蓝 `#3451D1`（同时代表管理登录），租户 Key 用青绿 `#0B7A75`，两种身份全程用颜色加文字区分。
  - 系统字体（苹方 / 微软雅黑 / Segoe UI），不加载外部字体；不引入大型或现成 UI 组件库。
  - 窄屏侧栏收成左侧抽屉（设计稿以宽度不超过 860 为收纳点）；「短剧场」入口放在侧栏最底部，标注「旧播放页」，不改旧播放页本身。
  - 状态用中文徽标，并在旁边保留接口原值（如「可播放 READY」）。
- 此前上一条及 README「尚未拍板 / 等 Frank 确认的事」里的对应未定项，以此条为准，视为已确认。
- 下一步是在本分支 `plan/console-redesign` 把已批准样式接入 `console/` 下现有控制台，覆盖全部已有页面与功能，走真实接口，而不是再出一套静态稿。开发仍由 Frank 自行驱动 Claude；没有他的明确指令，不自动启动实现，不合并到 `main`。

**原因**

- 设计预览已按先前确定的侧栏结构给出登录、租户与 Key、资产列表和统一规范；风格确认之后，实现阶段不应再把配色、字体、组件库、窄屏收纳和短剧场位置当作未选项。
- 预览稿没有做深色模式，Frank 要求按这个做，因此不额外扩展深色。

**排除**

- 不把静态设计稿本身当成已经落地的产品界面。
- 不借风格确认重开视觉方向，或改回原来的黑金色。
- 不在确认风格的同时改后端、加新业务或扩展权限系统。

**未定**

- 样式如何接到现有 `console/`（模块怎么拆、公共部件怎么抽等）由实现者用 pstack 的 architect 出至少两套、对齐现有前端的方案，Frank 拍板后再写代码。若方案要新增依赖、改变产品行为或改后端，仍须先问 Frank。
- 选用 Key、模板、任务、Webhook、用量、资产详情等页面没有单独设计稿，实现时沿用已确认的同一套规范，不另开视觉方向。

## 2026-11-18 按 A → B → C 推进下一阶段

**决定**

- 用户要求把下一阶段路线里的 A、B、C 三段都做完：A 是在整套 Compose 栈上真跑此前各阶段没跑过的检查（含控制台真实后端验收）并接进 CI；B 是资产生命周期（删除、孤儿对象与僵尸上传清理、Webhook 记录保留期、资产元数据与搜索）；C 是让短剧 Demo 真正成为 Core 的客户（Demo 用户登录、付费集走 Core 加密资产、iPhone 原生播放、收掉旧转码与播放链路）。
- 三段各开一个分支、各自在 README 写分支方案和实现说明，沿用既有协作规则：不合并到 `main`、不 force-push、不把密钥写进仓库。分支依次叠起来：`plan/live-verify`（A，从 `main` = `c102205`）→ `plan/asset-lifecycle`（B，从 A）→ `plan/demo-on-core`（C，从 B），合并时按 A → B → C 的顺序。
- 开发机没有 Docker：用 colima + Docker CLI 的独立二进制放在仓库外的 `.phase3-tools/dockerkit/`，不装进系统，和此前 MinIO、MySQL、JDK 的做法一致。

**原因**

- 此前每个阶段的「没跑」清单都卡在开发机没有 Docker 上；不先在真实栈上跑通，B、C 的改动就没有可靠的回归基线。
- 叠分支而不是三条并行分支：A 修掉的问题和新增的验收脚本 B、C 都要用；三段都在 README 顶部加章节，并行分支合并时必然冲突。

**排除**

- 不借这一轮重写 Worker、换消息队列、改消息 v1，不做 DRM / KMS / 多 CDN / 微服务拆分。
- 不把 E（运营与安全）、D（开发者体验）、F（媒体进阶）里的内容塞进这三段。

## 2026-11-19 路线 C 改变 Phase 0 冻结的 Demo 接口语义

**决定**

- Demo 拆成视频云的客户之后，`upload-url` / `complete` / `GET /api/assets/{id}` 落到 Core，`asset_id` 变成 Core 资产 id、源对象键换成 Core 的键；`play` 的观众改由 Demo 会话决定，`?user_id=` 不再单独算数，匿名看付费集新增 401；`unlock` 要本人会话并扣金币。逐条写在 `docs/phase-0-contract.md` 末尾。
- 旧 Demo 转码链路默认停用，旧读接口保留到切换前发出的地址过期；已有旧剧集用迁移工具搬到 Core。
- 保留过渡开关 `DEMO_ALLOW_USER_ID_PARAM`（默认关）和 `WORKER_LEGACY_ENABLED`（默认关），只用于切换期。

**原因**

- Phase 0 文档本身就写明这些条目要冻结到「Demo 改完」「Demo 拆出去」为止；路线 C 就是这一步。不改语义就只能让 Demo 继续绕开视频云，或继续让任何人凭 `user_id` 看付费集。

**排除**

- 不做真实支付、充值、找回口令；不在这一步删除旧原片和旧 HLS 产物。

## 2026-11-21 A、B、C 合并；下一轮做容量与性能（`plan/capacity`）

**决定**

- 路线 A、B、C 在另一台 Windows 开发机（Docker Desktop，8 核 / 16 GB）上逐个从零起栈复验，各分支声称的结果全部复现后，按 A → B → C 快进合并到 `main`（`c102205` → `0f66e72`）。
- 项目定位明确为**面向更高容量与并发而设计**、并且要经得起追问，不以当前 Demo 流量为设计目标。
- 下一轮开 `plan/capacity`，从 `main` = `0f66e72` 出：压测基线、用前后对比数字修瓶颈、Worker 数量可配置与优雅退出、vod-api / worker 横向扩展实测、容量模型文档、设计追问问答。需求写在 README「分支方案：容量与性能」。

**原因**

- 正确性已有故障注入、真 MySQL 并发测试和 Compose live CI 作证据，容量和性能还没有任何实测数字。
- Worker 已经能 `--scale`，但缩容会直接杀掉进行中的任务（默认租约 1800 秒才被接手），同机多副本也没有限制 FFmpeg 线程数。

**排除**

- 这一轮不拆服务、不换队列或数据库、不上 Kubernetes / 自动扩缩、不接云端托管转码。
- Worker 改为不直接写库，等压测结果出来再决定是否单开一轮。

## 2026-12-02 静态质量检测（`plan/quality-ci`）

**决定**

- 下一轮单独开 `plan/quality-ci`，从当时最新的 `main` = `3c730db`（`3c730dbfb7b4a37d7d67af61f20414ced51c1e61`，`plan/capacity` 已于 2026-12-02 合并）出：补上仓库现在缺的静态质量门禁（风格、明显 bug 模式、基本 lint），不是补测试。需求写在 README「分支方案：静态质量检测」。
- Frank 确认本轮「全上」，指下面这组已经建议过的工具，不是把 Sonar、覆盖率百分比门禁、CVE 卡构建一并上：
  - Java（vod-api，Java 21 / Spring Boot）：SpotBugs + Spotless；JaCoCo 先出报告，CI 不按百分比卡死。选 SpotBugs 而不是先上 Error Prone 或再叠 FindSecBugs，是因为规则面宽、Java 生态常用，先不上更重的编译器插件。选 Spotless 而不是 Checkstyle / Palantir，是为了自动排版，避免先上一套只报不改的风格检查。JaCoCo 先报告、不卡百分比（例如 80%），是为了先看清楚盖了什么，避免被无意义的数字卡死。
  - Python：Ruff，覆盖 `api/`、`worker/`、`scripts/`。选它而不是 flake8 + black + isort，或 pylint，是因为一个工具就能覆盖格式和 lint，快，而且已经是主流。
  - 前端控制台本轮补上 ESLint；现有 `vue-tsc --noEmit` 已经跑在 `npm run build` 里，不要拆掉。
- 接到现有 `.github/workflows/ci.yml` 的三个 job（`vod-api` / `python` / `console`），本地命令与 CI 一致。
- 落地顺序：先在本分支用当前代码跑出问题清单（规模、类型），再决定哪些规则立刻让 CI 失败、哪些先记 baseline；不要一上来就把现有代码卡死。格式化若产生大量改动，应单独可审查，不要跟逻辑改动混在一起。
- 项目口径仍是模块化单体（vod-api + worker + nginx + Demo 客户）。

**原因**

- 现有 CI 已经覆盖 vod-api 的 `mvn test`、Python 契约与 `scripts/test_*.py`、控制台 `npm run build`（含 vue-tsc），但仓库里还没有风格检查和静态分析。
- 质量检测和容量、浏览器脚本稳定性是不同的事，应单开一轮，避免和业务改动或本来就脆的 live 检查缠在一起。

**排除**

- 不上 Sonar：跟现有 CI 重复、接入成本高，本轮用不着。
- 不卡覆盖率百分比，不用 CVE / 依赖漏洞扫描把构建卡死。
- 不修 `browser_check.py`，不改 Compose live 工作流；那类红灯不计入本轮验收。
- 不做转码画质检测（VMAF / SSIM）。
- 不借机重写业务，不把项目写成微服务。

**未定**

- ESLint 的预设规则集。
- Spotless 的具体排版风格。
- 第一轮大量自动格式化如何分提交。
- 问题清单出来后，哪些规则立刻让 CI 失败，哪些先记 baseline。

以上由实现者出方案，Frank 拍板后再开对应门禁或提交格式化改动。插件版本和具体接法由实现者设计，不在本条里写死。

## 2026-12-02 Frank 拍板静态质量检测的四个未定项（`plan/quality-ci`）

**决定**

- 实现者按上一条的要求先在当前代码上跑出问题清单、每项给出至少两套方案（README「静态质量检测」实现说明），Frank 当天拍板，四项都选推荐方案「甲」：
  - ESLint 预设：与 create-vue 官方脚手架一致，`eslint-plugin-vue` 的 `flat/essential` + typescript-eslint 的 `recommended`（不读类型信息）。现有命中 4 条：2 条手修（`session.ts` 三元当语句、`UsageView.vue` 未用的 import），Icon、Notice 两个单词组件名在配置里豁免。`npm run lint` 用 `--max-warnings 0`。
  - Spotless 排版风格：palantir-java-format（4 空格、120 列），主代码和测试都管。
  - 第一轮格式化的分提交：配置 → 每种格式化各一个纯机械提交（`spotless:apply`、`ruff format`、`ruff check --fix`）→ 手工小修 → `.git-blame-ignore-revs` 登记三个机械提交 → 开门禁。
  - 门禁：噪音规则关掉，小存量当轮清零，其余存量按位置精确记 baseline，新增一律让 CI 失败。具体是：SpotBugs 只查主代码、Medium 及以上，全局关掉 EI_EXPOSE_REP / EI_EXPOSE_REP2 / CT_CONSTRUCTOR_THROW，其余 12 条按「类 + 方法 + 规则」写进 `vod-api/spotbugs-exclude.xml`；Spotless `spotless:check`；Ruff `ruff format --check` + `ruff check`（`E4,E7,E9,F,B,I`），B023 / E741 / E731 存量用 `ruff.toml` 的 `per-file-ignores` 记 baseline，Ruff 0.17 默认规则集只在 CI 里打印统计；ESLint 如上；JaCoCo 只出报告。
- 同时拍板：`ruff format` 行宽 120；Ruff 剩下的 F841 1 条和 B904 5 条手修，不记 baseline。
- 三个 CI job 原有步骤不动，静态检查追加在各 job 末尾，本地命令与 CI 相同，写在 README。

**原因**

- 问题清单显示现有代码没有需要马上改的真 bug：SpotBugs 99 条里 87 条是 Spring 构造注入一类的噪音，其余 12 条逐条看过；ESLint 官方预设只有 4 条；Ruff 的 `E4,E7,E9,F,B,I` 在格式化和安全自动修之后只剩 17 条。所以可以当轮把门禁开起来，而不必把大量存量当债挂着。
- palantir 是几种真正的自动排版器里对现有代码改动最小的（100 个文件 +4224 / −2128，GOOGLE 风格是 +13479 / −10427），缩进与现有一致，120 列能容下现有 96% 的行。
- 格式化单独成提交、登记进 `.git-blame-ignore-revs`，审查时只需确认「只有排版」，`git blame` 也不会被格式化提交淹没。

**排除**

- ESLint 不用 `flat/recommended`（会多出 1101 条模板排版警告），这一轮也不上类型感知规则。
- Spotless 不用 google-java-format（GOOGLE / AOSP），也不只做「卫生」不排版。
- 不按目录拆格式化提交，也不把配置、格式化和开门禁合成一个提交。
- 不把全部存量一次性记 baseline（`--add-noqa`、`--suppress-all`），也不先只报告不卡。
- 上一条里的排除项照旧：不上 Sonar，不按覆盖率百分比卡构建，不用 CVE 扫描卡构建，不修 `browser_check.py`、不改 Compose live。

**未定**

- Ruff 0.17 默认规则集里只报告的那部分（BLE001、SIM115、PLW1510 等，以及 Linux 上才看得到的 EXE002）以后是否逐步纳入门禁，留给后续单独决定。
- `loadtest/` 不在本轮 Ruff 范围内，是否纳入另议。

## 2026-12-06 新增推荐域服务，不拆 Core（`cursor/rec-service-f0ab`）

**决定**

- 新增独立的推荐域服务 `rec-service/`（Python 3 + FastAPI，compose 里端口 8088），**不拆 Core**：`vod-api` 仍是模块化单体，Core 继续只管资产 / 转码 / 播放 token，不新增剧集域、不新增推荐逻辑。推荐是并列的第二个域服务，和 `api`（Demo）、`worker`（转码）平级。这一条的措辞是为了避免把「新增一个服务」误读成违反 2026-11-19 与 2026-12-02 记录里「模块化单体、不拆 Core」的口径：拆的是新域，不是把 Core 拆开。
- 推荐单位是**剧（drama）**，不是集。同剧下一集仍由 Demo 自己做（`ep_no + 1`），rec 只负责首页、相关推荐、以及「看完一部剧之后换一部」这三处。
- 复用现有 MySQL / Redis / RabbitMQ 实例，但严格隔离：自己的库 `rec`（只写 `rec_*` 表，绝不写 `vod` 的业务表）、Redis 只用 `rec:` 前缀（`rec:heat`、`rec:new`、`rec:i2i:{drama}`、`rec:imp:{user}:{drama}`）、RabbitMQ 只用自己的 topic 交换机 `rec.events` 和队列 `rec.catalog.upsert` / `rec.behavior.v1`（各自带 `.dlq`）。Demo 现有 `rank:hot:{yyyymmdd}` 与 `play:cnt:` 不动。
- 播放链路（play token / HLS / AES key）与 rec **零依赖**：请求不经过 rec，rec 挂了也不影响开播。`api/`、`vod-api/`、`nginx/` 的播放代码本轮一行不改。
- rec 不可用时 Demo 退回现有接口：热榜 `/api/rank/hot`（Redis `rank:hot:{yyyymmdd}`）→ 再退 `/api/dramas`（按 id 倒序）。rec 自己拿不到候选时也返回 200 + `items: []`、`degraded=true`、`fallback="hot"`，让调用方按同一顺序退。
- 在线链路：召回（并行）→ 合并去重 → 排序 → 重排 → 响应。召回通道：R1 Hot（`rec:heat`，热度不只是开播次数，完成 / 解锁加权）、R2 New（ONLINE 剧按 `published_at` / `drama_id`）、R3 I2I（离线共现写 `rec:i2i:{drama}`）、R4 Tag（用户偏好标签 ∩ 剧标签）、R5 Continue（未看完的剧 + 续播集号）、R6 Explore（长尾小比例抽样）。
- 冷启动：新用户（无行为）只走 R1 + R2 + R6，不进 R3；新剧进 R2，并且可以凭早期完成率进 R1（不再有「新剧无向量」的问题，因为根本没有向量）。
- Phase 1 排序是**可配置的多目标线性加权**，不是神经网络：

  `score = w_c*p_click + w_f*p_finish + w_n*p_next + w_p*p_pay + w_h*heat' + w_r*freshness`

  `p_*` 都是带贝叶斯平滑的统计 / 规则代理（全局与分剧的曝光→点击、开播→完成、完成→下一集、开播→解锁比率，先验强度 20）。权重按场景配置，可用 `REC_WEIGHTS`（JSON）覆盖部分场景 / 特征。特征向量 `FeatureVector` 是留好的接口：以后换 LR / LightGBM 只替换 `Scorer` 实现，召回与重排不用动。
- 重排规则：去重；已看完的剧降权并整体下沉（`REC_COMPLETED_DOWNWEIGHT`，默认 0.15），首页里 continue 的剧加权（`REC_CONTINUE_BOOST`，默认 1.25）；`related` / `next` 场景直接过滤掉已看完的剧；相邻同标签不超过 2 条（`REC_MAX_ADJACENT_SAME_TAG`）；24h 内展示过的剧降权（`rec:imp:*`，系数 `REC_IMPRESSION_DECAY`）；尾部保留一小比例 explore（只在 home，related / next 有明确语义，不塞随机长尾）。
- 内部降级：某个召回通道抛错就跳过它并在响应里记 `degraded`；排序抛错就用召回分 / 热度分兜底排序；Redis 不可用时热度和 I2I 都改读 MySQL 快照表（`rec_heat` / `rec_i2i`），曝光疲劳退化为不降权。
- 离线任务（`app/jobs.py`，进程内定时，也可 `python -m app.jobs --once`）：热度（行为加权 + 时间衰减）、I2I（简化 Swing：共现用户数 / sqrt(两侧用户数)，阈值 `REC_I2I_MIN_USERS`）、用户画像快照。写 Redis（主读）和 MySQL（兜底）。本轮不引入 Flink / Spark / 向量库 / ES / Feast / GPU / DNN / MMoE。
- 契约见 `docs/contracts/rec-service.openapi.yaml`、`rec-catalog-upsert.v1.schema.json`、`rec-behavior.v1.schema.json`。MQ 消息体与 HTTP body 是同一份 JSON，两条入口共用 `Ingestor`。

**与 Demo / 控制面已经冻结的约定**（对方 owner 负责 `api/` 的一侧，本 PR 不接手）

1. **标签**：这一轮 drama 表不加 tags 列，Core / Demo 都不加 tags 迁移。R4 Tag 默认关闭（`REC_TAG_CHANNEL=auto`：目录里一条标签都没有就整条通道关闭，并在召回结果里记为 disabled）。catalog upsert 的 `tags` 是可选字段，收了也只是存着，等以后真的有标签再开；缺失 / 空列表时推荐必须照常工作。
2. **付费信息**：`is_paid` / `free_episode_count` **不是** drama 表的列。付费在集上（`episode.is_paid` / `price_coins`），由 Demo 汇总后作为投影字段推给 rec。rec 存进 `rec_drama_doc` 只用于排序特征（`p_pay`）和展示兜底，不改 Demo 的表结构，也不在任何文档里把它们写成 drama 的列。
3. **目录同步归 Demo（`api/`），不归 vod-api**。需要发 `rec.catalog.upsert` 的写路径：
   - 建剧（Demo 建剧默认 `ONLINE`）；
   - 建集（`total_episodes`、`is_paid`、`free_episode_count` 会变）；
   - 转码完成、这一集变成 `READY`（免费集数 / 可播集数会变）。

   `cover_key` 目前没有修改封面的 HTTP 接口，也没有「下架」接口，所以「改封面」「下架」这两类事件等写路径出现时再接。**不往 vod-api 里加目录钩子**：Core 完全不知道 rec 的存在。rec 这一侧已经实现了消费与幂等 upsert（HTTP + MQ 两条入口），Demo 只要按上面三个点调用即可。
4. **观众鉴权**：Demo 的观众会话是 `Authorization: Bearer dsess1.…`，由 Demo 解出 `user_id` 再调 rec；匿名时 `user_id` 传 null。`GET /api/recommend/*`、`POST /api/behaviors` 允许匿名。`unlock` 事件在现有 `POST /api/users/{uid}/unlock` 成功之后由 Demo 转发，**不新增播放器上报的解锁路径，也不新增 unlock 接口**。rec 只认 `X-Rec-Service-Key` 这个服务 token，不接受观众会话。
5. **下架 / 无可播集**：Demo 组装展示字段时会丢掉非 `ONLINE` 或没有可播集的剧，所以过期目录不会漏给观众。rec 仍然只推荐 `rec_drama_doc.status='ONLINE'` 的剧（status 缺失时按 ONLINE），并容忍最终一致：下架事件晚到期间，Demo 侧的过滤是最后一道闸。
6. **双写与兜底**：Demo 现有的每日热榜 `rank:hot:{yyyymmdd}` 继续双写，`/api/rank/hot`、`/api/dramas` 继续作为 rec 不可用时的兜底。rec 的键一律 `rec:` 前缀，两套热度互不覆盖。服务间 token 只从环境变量来（`REC_SERVICE_KEY`），仓库里不出现真实值；非 dev 下为空或过短拒绝启动，dev 下退回 `dev-rec-key` 并打警告。

**原因**

- 现在的「推荐」只有 Demo 里一个按开播次数 `ZINCRBY` 的日榜，没有行为事件，也没有任何个性化；要改一次排序就得改 Demo 的播放代码，和播放链路的稳定性绑在一起。
- 单独一个服务可以把「事件 → 离线统计 → 在线召回排序」这条链路和 Demo 的接口演进解耦：Demo 只负责把已经发生的事转发过来，rec 自己升级排序（线性 → LR/LightGBM）不需要动播放。
- 不拆 Core：Core 的边界是资产 / 转码 / 播放凭据，剧集元数据这一轮仍在 Demo 的 MySQL 里；把 Core 拆开既不解决推荐的问题，也会破坏既有的模块化单体口径。
- 线性加权而不是上模型：现在没有样本，也没有标签，任何 DNN / MMoE 都只会过拟合到「热度最高的那几部」。先让特征接口和事件流跑起来，等样本够了再在同一接口后面换模型。

**排除**

- 不拆 Core，不改 `vod-api` 的资产 / 转码 / 播放语义，不在 Core 里加剧集或推荐域。
- 不改播放路径（play token / HLS / key / nginx 回源），不在播放请求里同步调 rec。
- 本轮不做向量召回、ES、Feast、Flink、GPU、DNN、MMoE，也不做实时特征平台。
- 不给 Core / Demo 的 drama 表加 tags 列，不为 `is_paid` / `free_episode_count` 改 Demo 的表结构。
- 不新增解锁接口，不新增播放器侧的「解锁」上报，不处理观众会话（rec 只认服务 token）。
- 不接管 `api/`：Demo 的聚合、`/api/behaviors`、catalog 发布、播放器埋点由另一位 owner 在合入 `main` 之后接。

**未定**

- Demo 侧具体在哪一层发目录事件（同一事务里同步发，还是后台线程 / outbox 异步发）。rec 的两条入口都幂等，重复发送无害；但「转码 READY 后多久推」需要 Demo 那边决定。
- 行为事件走 MQ 还是 HTTP 批量：两者都已实现，选哪个、批量多大、失败如何重试，由 Demo 侧定。
- 权重初值（现在是有理有据的猜测，不是调出来的）与 LR/LightGBM 的切换门槛（样本量、评估指标）。
- 「相邻同标签不超过 2 条」在标签真的上线后是否需要按场景分别配置。
- 是否为 rec 增加独立 MySQL 实例或独立库实例；本轮共用实例、独立库。

**怎么验证**

- `cd rec-service && python3 -m pytest`（105 个用例，不连 MySQL / Redis / RabbitMQ）：home / related / next、事件幂等、目录 upsert、空结果与降级、线性加权可配置、平滑、完成率排序、同标签相邻上限、曝光疲劳、已看完下沉、Redis 不可用退 MySQL、schema 只碰 `rec_*` 表、依赖清单含 MySQL 8 认证所需的 `cryptography`；以及翻页不重不漏、畸形 cursor 回 400、连接池出错不漏名额、带时区时间按 UTC 存、MQ 遇库暂时不可用重投而不进死信、热度按每条事件年龄衰减、离线结果整表替换、related / next 走兜底时也不推已看完的剧。
- `python scripts/test_rec_contract.py`（仓库根目录）：HTTP 契约快照，字段集合与错误码和 `docs/contracts/rec-service.openapi.yaml` 对齐。
- `docker compose up -d --build rec-service`：`curl localhost:8088/healthz`，再带 `X-Rec-Service-Key` 调一次 `/v1/recommend`。播放路径不受影响（`/api/episodes/{id}/play` 与之前一致）。

## 2026-12-08 修 `browser_check.py`（`cursor/rec-service-f0ab`）

**决定**

- 不再沿用前两轮「不修 `browser_check.py`」的排除项。它是 Compose live 里最常见的红灯，而且和提交内容无关：同一个提交时过时挂（`main` 的 `0f66e72`、`b353250` 都是），最近 30 次运行里它挂了 7 次。
- 改成和 `player_live.py` 一样由 Playwright 启动 Chromium（`CHROME_BIN` 仍可指定本机浏览器），不再手动走 CDP。
- 由「固定睡 12 秒、打印状态、不做判断」改为真正判定：播放进度超过 1 秒才算通过；播放页弹出拦截层（要登录 / 要解锁 / 还在转码 / 播放中断）或超时（默认 60 秒，`BROWSER_CHECK_TIMEOUT` 可调）算失败，打印原因、`vodState` 和页面日志末尾，在 GitHub Actions 里同时写成注解。
- 没有脚本再用 `websocket-client`，从 Compose live 的依赖里去掉。

**原因**

- 旧脚本只等 10 秒连 Chrome 调试端口，Chrome 起得慢就因为 `tabs` 未定义退出 1；固定的 9333 端口和 `/tmp/cdp` 配置目录在 Windows 上也用不了（开发记录「容量与性能」的回归记录里写过这个坑）。
- 它从不判断是否真的在播：播不了照样退出 0，红的时候反而多半是假红。
- Actions 日志要登录才能看，红了看不到原因；注解是公开的。

**怎么验证**

- 本地用一个只提供 `nginx/html/index.html` 和播放接口的桩（ffmpeg `testsrc2` 生成的 H.264 HLS）配 Edge 跑：能播的集连续 5 次通过，每次 4–5 秒，首帧 0.6–1 秒；402 时 3 秒内失败并写明「本集需要解锁」；分片一直不回时按超时失败，日志停在「master 解析完成」；浏览器路径不存在、页面打不开时都给出可读原因。
- CI：Compose live 的「验收脚本」一步里的 `browser_check.py`。

## 2026-12-08 README 只写现状，开发记录移到 `docs/history.md`

**决定**

- README 只写项目现状：是什么、架构、怎么启动、怎么测、已知边界、文档索引和协作约定。
- 原来叠在 README 里的各轮分支方案和实现说明（从 Phase 2 收尾到静态质量检测，共 13 轮）原样移到 [history.md](history.md)，按时间倒序，开头加了各轮的目录和实际合并时间。
- 以后每一轮的分支方案和实现说明写在 `docs/history.md` 最上面，README 只更新受影响的现状小节。这一条取代此前「需求写进分支 README 顶部」的做法。
- 代码注释和文档里指向 README 小节（「单机基线」「ApiKeyFilter 缓存」「静态质量检测」等）的说明，改为指向 `docs/history.md`。
- README 原来的「已知边界」和路线 A、B、C 各自的已知边界合并成一处；去掉已经不成立的一条：重建 api 后要重启 Nginx（容量一轮已把 api upstream 改成每 10 秒重新解析）。

**原因**

- README 有 2025 行、270 多 KB，其中约 1900 行是各轮的施工过程，真正的启动和检查说明压在最后 120 行；打开 README 先看到的是某一轮的需求原文和当时的状态。
- 每轮都往 README 顶部加章节，只会越来越长、越来越难找；现状和过程分开放，各有去处。
