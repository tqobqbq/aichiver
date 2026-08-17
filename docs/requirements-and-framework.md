# 需求与框架总览

本文是 WebArchiver 的产品需求和工程约束入口。它回答“系统必须做什么、不能做什么”，不把当前实现反写成需求。当前运行时事实见 `docs/architecture.md`，实现差距见 `docs/current-state-and-architecture-debt.md`。

## 权威与解释规则

- 用户明确指定的需求优先于仓库文档。
- 文档冲突时依次采用：本文、`docs/architecture.md`、`docs/persistence-principles.md`、`docs/repository-structure.md`。
- README 只提供入口，不是独立权威来源；历史设计、研究和逐轮评测不具有规范效力。
- 代码与本文冲突时，应记录为实现债务或先向 owner 确认文档是否过时，不能静默按代码改写需求。
- 审计以当前 dirty working tree 为事实基线，包括 staged、unstaged 和 untracked 文件，不能只看 `HEAD`。

## Fresh persistence baseline 与部署边界

2026-08-14 的持久化决策已经进入当前 working tree 的 ORM、唯一 fresh revision
`0001_fresh_schema`、写入和读取路径。完整数据契约、容量口径和 benchmark 见
`docs/persistence-density-decisions.md`，已执行命令与剩余 gate 见
`docs/persistence-density-execution-plan.md`。隔离 PostgreSQL 18 的定向/全量测试、frontend test/build、
本机 live `webarchiver` 的 exact backup、fresh reset、独立 storage-aware bootstrap、drift/readiness/gate
和 DB sentinel + pack 0 三方核对均已通过；真实规模/长期运维 benchmark 仍按执行记录单列待办。

- 数据库最低版本为 PostgreSQL 18，并跟随经过评审的 18.x 修复版本；版本 gate 在 migration 和
  readiness 中 fail closed。两张 Capture 表是普通未分区表，本 baseline 不分库分表，也不依赖不存在的
  PostgreSQL core global index。
- 所有平台持久时间点统一为 `ProjectSecond INTEGER`：epoch 固定为
  `2026-08-01T00:00:00Z`，合法范围 `0..2_147_483_647`，horizon 为
  `2094-08-19T03:14:07Z`。普通观测向下取整，deadline 向上取整，负值和越界 fail closed。
- Capture ID 是非负 `BIGINT`：`1` 个恒零符号位 + `31` bit finished ProjectSecond + `8` bit slot
  （生产固定 `0`）+ `24` bit、每 tick `10ms` 的 duration。Capture 不取 sequence；PK 冲突只递增
  duration tick，溢出不进位、不 wrap。单次 HTTP/Playwright fetch timeout 上限为 `165_600s`（46h），
  不给 invocation/plan `max_seconds` 增加同一硬上限。
- 两张 Capture 表、Artifact → ArtifactFile、`get_urls.full_domain_id`、`get_url_states.url_id`、
  `post_urls.full_domain_id/request_content_type_code` 没有 FK；提交、reconciliation 和读取边界用 graph verifier
  fail closed。Capture 不保存 `started_at`、`finished_at` 或通用软删除位，结束时间与近似 duration 从 ID
  解码。`id=0` 合法。所有面向浏览器的公开 JSON Capture ID 必须是 canonical nonnegative
  decimal string（`"0"` 合法，`"00"` 非法），不能作为会超过
  `2^53-1` 的 JSON number。
- `path_digest` 是完整持久 `path` UTF-8 bytes 的 XXH3-128，以原生 UUID 保存；命中后必须比较完整
  `path`，不同时按摘要碰撞 fail closed。`original_url` 已删除，统一从 domain、scheme 与 `path` 重建。
- GET frontier 已拆为冷身份 `get_urls` 和以 `url_id` 为 PK 的一对一热状态
  `get_url_states`。后者保存评分、抑制和 attempt/success 摘要；身份创建与状态创建必须在同一事务完成。
- `get_url_states.last_error_kind` 是 nullable `SMALLINT`，由稳定的 21-code `GetUrlErrorKind`
  adapter 在 code `0..20` 与 wire string 间转换，数据库 CHECK 拒绝未知 code；code 只能追加，不能重排或
  复用。`suppression_reason` 保持 `VARCHAR(120) NULL` 自由文本。
- `proxy_endpoints.id` 及 Capture/session proxy 引用为 `SMALLINT`；sequence 自然从 1 生成时的当前
  自动生成上限为 `32_767`，但不设通用 `id > 0` 数据契约。
- Sweep 只持久 singleton `cursor + sweep_started_at ProjectSecond`；没有 completion 表、durable round、
  claim lease 或优先队列。单 coordinator 只在较小 ID 全部结算后推进易失完成前缀，并批量落盘 cursor；
  重启允许 cursor 滞后导致的有界重复。
- ordinary nearest replay 在候选与 graph 的一个 SQL 往返中做左右各一个复合索引 `LIMIT 1` probe，最多
  返回两条候选；相同秒距取较早秒，不承诺同秒最小 ID。Timemap 使用独立 `(url_id,id)` 升序 keyset、
  `limit+1` 分页，不物化全历史。
- Artifact ID 是永久物理 locator：`(file_id << 40) | offset`，使用 23-bit file ID + 40-bit
  offset，无 Identity/sequence、无 `artifacts.file_id/offset` 分列。位置默认永久不变；未来
  relocation/repack 需重新设计。packfile soft limit 必须严格小于 `2^40`，但 23-bit file
  上限只是文档/运维契约，不增加数据库 CHECK 或常规 allocator 分支。
- 一次性 initializer 创建 ArtifactFile 0、空 Artifact 0 和以 NUL 开头的 1-byte pack 0；
  仅在剩余 soft-limit 容量足够时，file 0 才从 offset 1 继续普通追加；否则按普通 rollover 写入
  file 1/offset 0。Artifact 0 `created_at` 记录 operational initialization time，但
  ProjectSecond epoch 仍固定为 `2026-08-01T00:00:00Z`。
- `get_urls.id`、`post_urls.id` 使用 PostgreSQL Identity `CACHE 1024`；其他普通或 Proxy
  sequence 保持 `CACHE 1`，Artifact、Capture 与 SweepState 没有 sequence。
- 公开 Artifact ID 与 Capture ID 一样使用 canonical nonnegative decimal string，不经 JavaScript
  `number`。
- benchmark 后仍不设置表级 fillfactor、不全局切换 LZ4、不默认增加 BRIN、不冻结表级 autovacuum 参数，
  这些是明确暂缓项，不是隐藏默认值。

## 产品目标与范围

WebArchiver 是面向论坛、博客和个人站点的 Python-first 归档抓取平台。系统应当：

- 以 PostgreSQL 保存最小的身份、调度和当前工作协调事实；抓取内容、结构化结果、原始响应和对象是否持久化以及如何持久化，由 package 显式选择。
- 支持 requests/httpx 风格采集、Playwright 采集和 package 显式发起的 POST。
- 通过可恢复的 GET frontier 持续发现和重访高价值 URL。
- 让 Site-AI package 承载站点特化的抓取、持久化、发现和渲染逻辑，并可被多个 apex 复用。
- 对候选 package 执行确定性检查、rollback 型 `prepare + trial` 和人工审核；只有人工接受的代码才能发布。
- 对 package 显式选择保存的 archive capture 提供离线回放；没有显式持久化的抓取不产生可回放对象。

浏览器扩展已经删除，不是当前运行面或一期承诺。若未来重新提出扩展采集，必须作为新需求评审，不能从历史代码或文档推导。

## 全局硬约束

- 数据正确性优先于吞吐量、兼容性和表面完整度。
- 项目尚未开始运行；目标是直接建立 PostgreSQL 18 fresh schema 和新代码，不设计旧库 upgrade、backfill、downgrade、双写、兼容读取或旧目录迁移；fresh baseline 本身也不提供反向删除整个 schema 的 `downgrade()`。
- package 能力最大，平台主线最小：站点特化行为和内容存储属于 package，平台只保留最小身份、调度、发布、事务和进程资源协调。
- 默认零内容持久化：一次网络抓取可以只在当前执行内存中存在并在执行结束后消失；成功不得以创建 URL、capture、Artifact、record 或 provenance 为前提。
- 删除持久概念时不得增加同义替代表、影子索引、双写兼容层、逐文件注册表或逐 trial 历史表。
- 跨边界只返回有界、可验证的结果；不得用日志、异常、job JSON 或 review 数据绕过默认零持久化。
- 不提供 WARC/WACZ，也不把它们保留为可启用或待实现能力。
- 不添加 GitHub Actions workflow；测试和发布门通过本机命令运行。

## 抓取、内容持久化与回放

- Site-AI 的网络响应、package 输出和渲染结果默认只存在于当前执行内存中。执行 routed fetch 本身不授权任何内容持久化。
- 网络抓取不得隐式创建或更新 domain/URL、GET/POST capture、Artifact、统一 record，亦不得隐式建立内容到 package 的 provenance。调度器在抓取前已经拥有的 frontier/domain 事实不属于抓取结果的隐式写入。
- 只有 package 显式调用 `submit_url`、持久 archive-capture API、`store_artifact` 或通过 `ctx.db` 写表时，才产生对应 durable effect。package 可以只保存少量字段、创建或修改表、保存完整响应，也可以什么都不保存。
- `site_ai_record_views` 必须彻底删除，且不得用统一 record index、物化视图、Artifact locator 或其他平台投影替代。平台不规定每个 package 的表结构、字段语义、JSON/TEXT/二进制表示或保留周期。
- `store_artifact` 是纯显式工具。平台不得自动保存 source-response、derived 或 request bytes，也不得因为结果大小而强制 Artifact indirection。显式 POST archive capture 的请求 bytes 直接作为 Artifact 被 capture 引用，不增加中间实体。
- 对象存储未被使用时，其故障不应影响执行；数据库是路由、状态和调度的控制依赖。数据库不可用时可以重试数据库请求，但不得绕过状态检查、猜测 package 或继续任何依赖数据库的流程。
- Artifact 若被显式创建，只按原生 16-byte UUID `content_key`（40-bit size + 88-bit hash）复用；命中不再读取 payload 复核。这不是页面内容去重；仍不实现 `content_signature`、SimHash、duplicate reward 或相似页面唯一索引。
- 公开回放和 `render_capture` 只适用于显式创建的 archive capture。其公开身份为 `/render/{unix_seconds}/{original_url:path}`，APP origin 与 REPLAY origin 必须分离；读取只使用已保存数据，匹配失败在本站失败且不得回源。
- 没有显式持久化的执行不承诺按 URL 查询、历史重提取、统一 review、通用渲染、人工 record 标注、恢复原始响应或证明内容由哪个 package 产生。这些是明确接受的存储换能力取舍。

## 域名、URL 与请求身份

- 域名模型保留 `apex_domains` 和 `full_domains`；`full_domains` 指向 apex，apex 自身的 `subdomain` 为 `NULL`。
- GET 与 POST 分表。`get_urls` 是显式提交后的 GET frontier 身份；`post_urls` 仅在显式登记或保存 POST archive capture 时作为无调度语义的 fire-once 端点身份。普通 fetch 不创建二者。
- `get_urls` 身份为 `(full_domain_id, is_https, path_digest)`。
- `post_urls` 身份为 `(full_domain_id, is_https, path_digest, request_content_type_code)`。
- `is_https BOOLEAN` 直接承载 HTTP/HTTPS 二态，不为协议建 codebook。`path` 包含完整持久 request-target 身份、query 且不含 fragment；`path_digest` 是该 UTF-8 bytes 的完整 XXH3-128，以原生 UUID 保存。命中后必须复核原始 `path`，摘要碰撞时 fail closed。HTTP method 由表名承载。
- 所有 URL 写入、查询、archive/replay 和公开链接都先使用唯一 `canonical_wire_url`：host 使用 IDNA A-label，默认端口和浏览器 dot-segment 按 canonical serializer 处理，非 ASCII path/query 以 UTF-8 percent-encoding 表示，并保留 `%2F`、`%23` 等 ASCII reserved escape 与 query 顺序。fresh 主线不生成或读取 Unicode 旧格式、解码后的 percent 变体或 `equivalent_persisted_urls` 候选；canonical identity 未命中就直接未命中。
- POST body 不参与 URL 身份。只有显式保存 POST archive capture 时，请求字节才保存为 Artifact，并由 `post_captures.request_artifact_id` 直接引用；规范化的 request Content-Type 属于 POST URL 身份，响应 Artifact 和 response Content-Type 属于 capture。
- POST 只能由 package 显式发起，平台不把它加入 GET frontier，也不自动重试；package 自己可以在代码中决定网络重试，但外部效果不保证 exactly-once。

## Frontier、路由与主题学习

- GET 调度保持 id-watermark sweep：按 `get_urls.id` 升序扫描，以持久完成水位恢复，不改成持久优先队列。
- `topic_score` 和在线模型只控制发现阶段的准入；已准入 URL 不按主题分重排。
- fast-feedback lane 可以在普通 FIFO 前执行，但仍受同一准入、安全和平台 transport 限速门约束，且不改变持久 sweep 身份。
- `get_urls` 只保存几乎不变的 URL 身份；一对一 `get_url_states` 保存评分、抑制、最近 attempt/success
  时间和最近抓取摘要。创建身份与状态行必须同事务完成；两表都不增加冗余 seen 时间、持久执行状态机或
  claim lease。
- scheduler 必须先取得共享 execution lease，再选择或 claim 本轮待处理项。validation/publish 持有全局独占 execution gate 或共享 lease 暂时不可取得时属于系统维护：scheduler 不取项、不推进 cursor，API/render 返回维护结果；这不是某个 apex 的 waiting/updating 取消。
- 取得共享 execution lease 后，请求只有在可靠确认 apex 不处于 waiting 且当前 package 为 `active` 时才能进入 package。否则直接取消，不延后、不重新排队；若请求来自 scheduler，则推进本轮调度 cursor，同步 API/render 则只返回取消结果。这种取消不计成功、失败或网络 attempt。
- package publish/delete generation gate 冲突时必须重读数据库；只有可靠确认 waiting 或当前 package 非 active 后，才按取消语义推进 cursor。无法确认原因时 fail closed且不推进。
- 路由所需的数据库读取或取消结算失败时，不运行 package，也不臆测性推进 cursor；恢复数据库后重试该数据库流程。
- 正常抓取失败是本轮已完成的 attempt，推进 cursor并记录对应结果；准入前因 waiting/updating 取消也推进 cursor，但不记录 attempt/result；数据库读取、COMMIT 或取消结算不确定时不推进，恢复后重试且可能产生重复效果。
- FTRL 特征只来自结构型页面文本和有限 DOM 结构：`head/script/style/noscript/template` 及其后代不贡献文本；不检查 `hidden`、`aria-hidden`、CSS 或 computed style，带这些属性的 `<a>` 按普通 `<a>` 处理。URL、host、path、query、document title 和 aria 属性值不进入模型。
- 平台 transport 必须按规范 apex hostname 共用 PostgreSQL 全局 fixed-window 额度：数据库时钟定义过期，per-apex advisory transaction lock 串行判断，拒绝零 counter 写入，允许时原子 upsert 全部 AND window；不确定故障 fail closed。平台默认 policy 不可放宽，package 只能为平台 transport 加严或添加窗口。
- package invocation 使用无宿主/公网 egress 的独立 network namespace。出站只能调用 `ctx.http`、`ctx.browser` 或 `ctx.archive_capture`，实际联网由宿主 helper 执行；普通 INET socket 无 route，raw socket 因 capability set 清零不可用，子进程继承同一边界。宿主 transport 可使用 `direct`、`pool:auto` 或 opaque route，其中 `direct` 只表示 helper worker 直连，package 不获得 proxy 坐标或凭据。

## Package、Apex 与最小数据模型

- `site_ai_packages` 是唯一 package 注册表和审核单位；`crawler_scripts`、`script_trials`、`site_ai_trial_runs` 和 `site_ai_record_views` 必须删除，不新增同义注册表或事件表。
- 一条 `site_ai_packages` 记录表示一个实际 package；多个 apex 可以引用同一个 package。package 不保存 `apex_domain_id`、hostname、路径、manifest、版本、hash、trial 计数、失败原因、审核数据或 Git 信息。
- package wire/API 生命周期只有 `updating` 和 `active`；数据库不重复保存这两个字符串，而用 `is_active BOOLEAN` 表示。
- fresh schema 必须预置 `id=0, is_active=true`。package `0` 是默认路由，受支持的 package lifecycle API/workflow 永不允许修改或删除它；这不是对任意 package SQL 的表级隔离承诺。
- 所有已分配的非零 package ID 全局永不复用，无论对应行后来因拒绝还是显式删除而消失；普通 ID allocator 从 1 单调前进，`0` 不参与分配。

目标核心字段为：

```text
site_ai_packages
  id          INTEGER PRIMARY KEY
  is_active   BOOLEAN NOT NULL DEFAULT false
  created_at  NOT NULL
  updated_at  NOT NULL

apex_domains
  site_ai_package_id          INTEGER NOT NULL DEFAULT 0
  pending_site_ai_package_id  INTEGER NULL
  site_ai_package_waiting     BOOLEAN NOT NULL DEFAULT false

crawl_plans
  apex_domain_id  INTEGER NOT NULL
  entrypoint      NOT NULL
  UNIQUE (apex_domain_id, entrypoint)
```

- 这些 `INTEGER` 是 PostgreSQL 有符号 32 位整数；capture、Artifact 和其他整数列的完整宽度设计见
  `docs/persistence-principles.md`，主键身份不编码在整数类型别名中。
- 两个 apex package ID 都以 `ON DELETE RESTRICT` 外键指向 `site_ai_packages.id`。current ID 建普通索引；nullable pending ID 建 `WHERE pending_site_ai_package_id IS NOT NULL` 部分索引；`crawl_plans.apex_domain_id` 保留必要外键。
- current ID 始终是最后一次已提交并可作为 live route 的 binding；pending 保存尚未激活的下一 binding，来源可以是候选接受，也可以是显式删除当前 package 时暂存的 replacement。在候选 workflow 内只有人工接受会切换 current，删除替代重绑是唯一管理例外。package 自身不会“切换到另一个 package”。
- `crawl_plans.entrypoint` 是传给 `router.run` 的逻辑路由名，不是 `文件.py:函数名`，也不绑定某个 package 版本。
- 除必要的主键、外键、NOT NULL、plan 唯一约束和路由索引外，不增加 ID 正负、状态、waiting/pending 组合、JSON 或工作流数据库约束；并发和状态机由业务层锁与 CAS 保证。

其他有界状态/类别列以 `SMALLINT` code 持久化，wire/API 仍使用稳定字符串；code 一旦发布不得重排或复用。不使用 PostgreSQL native enum，避免类型 DDL 与 schema 演进成本。二态使用 `BOOLEAN`；确有 unknown/pending 语义的三态使用 nullable `BOOLEAN`。

最小 schema 仍必须保留承担正确性的唯一约束：`content_type_codes.name` 使用 `TEXT COLLATE "C"` 保证并发 codebook 映射唯一，`full_domains` 在 PostgreSQL 18 使用 `UNIQUE NULLS NOT DISTINCT (apex_domain_id, subdomain)` 使 apex 自身的 NULL subdomain 也唯一，`topic_term_candidates.term` 唯一，GET/POST URL 使用上述定长 digest 身份键唯一。这些不是可由进程内缓存或先查后写替代的查询加速索引。

## Package 文件、Git 与运行目录

平台固定契约只有：

```python
# router.py
def run(ctx, request):
    ...

# lifecycle.py
LIMITS = {
    "validation": {...},
    "runtime": {...},
}

def prepare(ctx) -> None:
    ...

def trial(ctx) -> None:
    ...
```

- 三个函数都是同步固定签名；正常返回表示成功，抛出异常表示失败。
- 没有 code-supplied entry URL 时，`trial` 可以为空。存在入口时，候选 `trial` 必须至少通过平台 helper 成功请求其中一个真实入口，并自行用该响应解析、显式持久化和验证一个有用结果；冻结宿主硬门只证明真实目标请求，语义结果仍须由 trial 断言并在人审时复核。fixture、mock、合成 URL 或吞掉错误都不满足。无法可靠验证时应拒绝候选。
- `router.run` 可以返回 `None` 或有界 JSON/bytes 内存结果；平台不自动持久化返回值。
- 其余文件可以任意命名、组合、修改或删除。不存在 `N.py`、`N.codec.html`、追加不修改、crawler/codec 绑定或一一对应规则，也不存在 manifest 或逐文件状态。
- `scripts/site_packages/0/` 跟随主项目 Git 和主项目 fresh-schema 初始化，不进入 Site-AI 发布流程；其 `router.py` 提供默认处理，`lifecycle.py` 提供 no-op hook 和默认 limits 契约。
- 所有非零 package 共用一个独立 bare Git；每个 package 的正式 ref 是 `refs/packages/<id>/accepted`，accepted commit 构成独立线性历史。ref 名称表达“已人工接受”，不保证该 commit 已完成正式 `prepare`；是否可运行只由 package `active` 状态和有效 runtime snapshot 共同决定。发布恢复可使用 job-scoped 临时 ref，清理完成后删除。
- 只有人工“接受”才产生 commit；“修改”、拒绝和生成过程不 commit。数据库不保存 commit、hash 或 version；Git ref 是 accepted 源码真相，运行目录只是其只读导出。
- durable bare Git 与项目数据库必须作为协调备份/恢复单元；只有 publisher 可以写正式 ref，正式 accepted ref 始终是源码真相，runtime 不得反向提升为真相。runtime 不一致时先 fail closed 再从 ref 重建；ref 缺失/损坏则等待 Git 备份或人工协调恢复。由于 DB 不保存 activation commit，Git/ref 与 runtime 一起被静默回滚时无法只靠 DB 自动识别。
- 候选源码位于 Git 外。候选 digest 确保确定性检查、`prepare + trial`、人工审核和最终 commit 面对同一目录；任意文件变化都使旧验证失效并要求完整重验。digest 不是审核轮次身份：durable review proof 还必须绑定产生它的 `reviewed_epoch`，人工动作必须回传当前 `expected_review_epoch`，同 digest 在新 epoch 再现也不能被旧请求命中。
- package ID 原地更新。若只想改变一部分共享 apex，应创建新 package 并只切换这些 apex，而不是给同一 ID 同时运行两个版本。

## 生成、验证与人工审核

- LLM 可决定不新建、复用已有非零 active package 或创建新 package。决定不新建时不产生 package 行；普通复用不能选择 updating package。复用时仍可修改 `lifecycle.py`、runtime 代码或其他文件，并始终执行完整验证和人工审核；updating package 只能恢复已有 publish 或进入 repair，不能降格成普通 change 后借拒绝重新启用。package `0` 不进入复用、修改或 repair。
- `llm_jobs` 只保存当前未完成工作所需的 `job_id`、apex、target package、operation、state、最新有界 review instruction、candidate digest、worker claim/时间和单调 `claim_epoch`。普通工作必须有 apex；package-wide delete coordinator 可以只保存 target。候选正文不进数据库；工作完成即删除 job，不保留 transcript、trial 内容、次数或历史。进入 `awaiting_review` 或 `activation_failed` 时，当前 `claim_epoch` 同时是 API/UI 回传的 review epoch。
- 一个 apex 同时只能有一个未完成工作，一个非零 package 同时只能有一个写入者；业务层通过行锁、claim 和旧值 CAS 串行化，不为此增加数据库状态机约束。
- 平台不规定 LLM 尝试次数。候选崩溃恢复、候选验证 hook 失败或人工提出修改后，LLM 决定是否及如何继续；每次候选变化后都从头验证。只有验证成功并固定 digest 才进入人工审核。LLM 决定停止时直接中止 workflow：未选 target 视为“不创建”，新 package 删除候选和行，普通已有修改仅在尚未推进未激活 accepted ref 时恢复旧 active，repair 保持 updating；accepted ref 已推进则按下述 recovery 规则保留 updating/job/base。未验证 candidate 不进入人工审核。

一次动态验证必须严格执行：

```text
暂停使用同一数据库的项目 API / scheduler / worker 新入口
→ 排空已有数据库执行
→ BEGIN
→ 加载候选并调用 prepare(ctx)
→ 调用 trial(ctx)
→ 关闭本次 invocation 的 ctx / helper / broker 新请求入口
→ 终止 package leaf 并结算 helper worker leaf，确认没有未结算 RPC
→ 始终 ROLLBACK，关闭独占物理连接和 DB broker leaf
→ 确认 invocation 父 cgroup 已经 populated=0
→ 恢复系统入口
→ 等待人工审核
```

- 这是应用级维护门，不是在人工审核期间持有数据库事务。人工审核前已经 rollback 并恢复 API、scheduler 和 worker。
- `prepare` 与 `trial` 共享同一事务并能看见彼此的表变化；验证成功也始终 rollback。接受时不重跑 `trial`，只正式执行 `prepare`。
- `prepare` 是每个 accepted 候选的逻辑一次性安装/变更入口，但必须可安全重入：验证、故障恢复和提交结果不确定都可能再次调用。
- `prepare`、`trial` 和 `router.run` 均可通过 `ctx.db` 读写、创建、修改或删除任意项目表，不区分公共表、package 表或其他 package 的表。
- 对项目 PostgreSQL 的所有操作必须经过 `ctx.db`；平台持有连接和事务，package 不获得项目数据库凭据，不能自行 commit、rollback 或另建项目数据库连接。package 也不能以外部数据库协议直接联网；若通过获准的 HTTP(S) helper 调用外部服务，其效果不属于项目事务。
- fresh PostgreSQL 必须使用一个共同 `NOLOGIN` owner 持有项目 schema/objects；平台 app login 与 broker data login 都是其 `INHERIT` member，受信任宿主连接在 migration、bootstrap 和 package SQL 前显式 `SET ROLE` 到共同 owner，使所有新对象 owner 一致。role/login 凭据和已认证 connection 不得进入 package child。
- 任意项目表能力不包含 transaction/session/role/cluster/server-file 管理。`ctx.db` broker 必须拒绝事务控制、role/cluster 管理和 server file/program 等破坏平台边界的命令，执行角色不是 superuser；这不建立任何 package 间表权限。
- 每次 invocation 必须由 broker 新建并独占一条物理 data connection；事务结算后无论成功或失败都关闭该连接，并确认对应 PostgreSQL backend 已消失，绝不归还连接池。若未来改为复用物理连接，则完整 session reset、reset 成功验证以及失败即关闭是启用复用前的硬门；session advisory lock、临时对象、prepared statement 或设置不得泄漏到下一次 invocation。
- 三个入口都可以通过平台 helper 联网，也可以启动子进程；package 及其子进程的自建 client/INET socket 没有宿主或公网 route，raw socket 不可用，不能替代 helper。数据库 rollback 无法撤销已经由 helper 发出的网络请求、对象存储、PostgreSQL sequence 的 `nextval/setval`（包括 identity 取号）或其他外部效果；验证、正式接受和故障重试都可能重复这些效果，不提供 exactly-once。
- 数据库无法访问时停止当前依赖数据库的阶段；可以稍后重试，但不能在没有事务的情况下运行 hook 后假装验证成功。

人工审核动作只有：

- **修改**：正常审核以 `awaiting_review + expected digest + expected review epoch` CAS 覆盖最新有界意见、清 digest并回到生成；`activation_failed` 没有 digest，但其专用 CAS 也必须匹配 expected review epoch。两者都保持 waiting，LLM 修改后完整重验。
- **拒绝**：先以 `awaiting_review + expected digest + expected review epoch` 赢得唯一决策 CAS。若已有 package 已推进未激活 accepted ref，只丢弃当前修订 candidate并 CAS 回 `activation_failed`，保持 updating/pending/waiting/job/base；其余分支把 job 置为 `rejecting` 保存可恢复意图，幂等完成清理或恢复，再在最终短事务清 pending/waiting并删除 job。新 package 同事务删除 package 行且 ID 永不复用；普通已有修改恢复 accepted 导出和 `active`；已知错误 repair 继续 `updating`。
- **接受**：在同一短事务锁定 apex 及其 current/target package，复核 binding 未变且 current package 仍 active 后，才以 `awaiting_review + expected digest + expected review epoch` 锁定本轮已验证 proof、进入 publishing 并把 target 置为 updating；任一条件失败都零 mutation 保留审核态。随后按 accepted-only Git 与发布流程提交代码，再正式执行 `prepare` 和原子激活。反向 `A→B`/`B→A` 并发接受必须由确定性 package 锁序串行化，只有一方能赢得冻结，不能双双进入 `activation_failed`。

接受时，package 先关闭新执行入口并排空旧 frame；accepted ref 导出到新只读运行目录。随后在短暂应用级数据库维护门内执行一个事务：

```text
BEGIN
→ 正式 prepare(ctx)
→ 关闭本次 prepare 的 ctx / helper / broker 新请求入口
→ 终止 package leaf 并结算 helper worker leaf，确认没有未结算 RPC
→ 以旧值 CAS 将 target package 置为 active
→ apex.site_ai_package_id = apex.pending_site_ai_package_id
→ pending_site_ai_package_id = NULL
→ site_ai_package_waiting = false
→ 将 llm_job 标记为 activated，供提交结果判定和发布清理
COMMIT
→ 关闭独占物理连接和 DB broker leaf，确认 invocation 父 cgroup populated=0
```

- Git/ref/export 失败时不进入正式事务。正式事务失败时所有 DB 修改 rollback，current 保持旧值，pending/waiting 保留，package 保持 `updating`；新 snapshot 的 `router.run` 不得准入，但已经调用的正式 `prepare` 可能留下不可回滚的外部效果。短暂故障恢复后重试同一已接受发布。COMMIT 成功后完成文件/ref 清理，再删除 activated job。
- 正式 `prepare` 的确定性代码错误不能靠原地修改已审核 snapshot解决，必须从该 accepted commit 派生新 candidate，重新完整验证和人工审核。accepted ref 已推进但尚未激活后，已有 package 必须保持 updating并保留 recovery job/base ref，直到新 candidate 成功激活或 package 被显式删除；恢复旧 tree 也要作为新 candidate 重新接受，不能直接把旧代码标 active。
- 首次实际修改 `lifecycle.py` 以外的文件时，已有 package 立即进入 `updating`，引用它的所有新请求按取消规则处理；旧 frame 使用旧导出完成，超时则终止整个 cgroup并 rollback，frame 清零后才能替换目录。
- 候选仅修改 `lifecycle.py` 时，审核期间 package 可以保持 `active`；接受发布前仍须短暂进入 `updating` 并排空。`lifecycle.py` 的真实变化必须 commit，只有整个候选目录逐字节未变时才省略空 commit。
- candidate 自身的语法、导入、签名或接口检查失败只判本次验证失败；live package 是否继续 active 仍按文件差异规则决定。只有当前 accepted 非零 snapshot 可复现的 package 级错误才会触发 repair 并使 package 进入 `updating`；package `0` 的错误按主项目发布故障处理。网络、站点、代理、限流和数据库环境故障不改变 package 状态。

## 运行资源与删除

- 全局 validation/runtime 默认值复用 `runtime_settings` 并可由前端修改；`lifecycle.py.LIMITS` 可分别覆盖。package 值优先，缺失项回退全局默认，不设置全局硬上限，只要求有效、有限且为正数。
- supervisor 用 monotonic deadline 管理 invocation 总时间。每次执行先创建唯一 `invocation-<id>` 父 cgroup，由父层 `memory.max` / `pids.max` 对 `package-*`、`db-*`、`http-*` 和 `browser-*` 四类兄弟 leaf 汇总执行 effective memory/PID 上限；leaf 不写独立额度，只继承父级限制并用于单类 worker 的 attach、kill、排空和 reap 证明。依赖于同一 transaction 的 DB broker 在 COMMIT/ROLLBACK 前保持存活；终结后还必须确认父 cgroup `populated=0` 才能释放 invocation。任一资源或清理证明不确定都 fail closed 并 quarantine。
- scheduler plan 的 host-owned `budget.max_fetches/max_seconds` 是 immutable ceiling。宿主在 dispatch 每个 `ctx.http.get/post`、`ctx.browser.fetch` 或 `ctx.archive_capture` 前预扣一次 fetch attempt，失败不退还；预算耗尽 latch 即使被 package 捕获也阻止普通成功。`max_seconds` 由宿主 monotonic deadline 强制并收紧 invocation/helper deadline；可证明清理且仅正常预算耗尽时按 plan continuation 结算，其他平台、清理或事务故障仍 rollback/indeterminate。
- `ctx.browser` 不能额外获得一份完整 scratch 预算。平台在每次 browser 调用前冻结唯一 `package-*` leaf，从 leaf 成员中识别实际挂载 `/scratch` tmpfs 的 mount namespace并计量已用字节，只把 `scratch_bytes - used` 作为 browser bubblewrap 独立 `/scratch` tmpfs 的大小。package leaf 保持冻结直到 browser worker 终止且排空，随后必须成功解冻；冻结、计量、worker 结算或解冻无法证明时整个 invocation fail closed。
- accepted 运行目录只读；每次执行可使用隔离的有界临时目录。bare Git、候选目录、其他 package 源码和宿主凭据不暴露给运行进程，以防运行时自改代码绕过审核。
- 每次 `router.run` 使用平台代持的单一数据库事务；只有函数返回、返回值校验、package/helper worker leaf 结算、COMMIT 结果和最终父 cgroup 清理都明确成功时才成功。COMMIT 前的失败 rollback；COMMIT 回包不确定时结果是 indeterminate，停止后续 DB-dependent 流程，不能声称已经 rollback。数据库恢复后重试可能重复已提交的 DB 或外部效果，不提供 exactly-once。
- 正常路由的状态检查和运行 frame 登记必须是一个不可穿透的准入门；更新先关闭新入口，再等待旧 frame。实现可以使用进程级读写 gate 或等价的跨 worker 协调，但不得靠长时间人工审核事务实现。
- 删除任意非零 package 的第一个短事务必须锁定 target、完整的 current/pending 引用 apex 集及这些 apex 的未完成 job。除 target 自己唯一的 writer 可原地接管外，只要引用 apex 存在 target 不同的未完成 job（包括尚未选 target、`target_package_id=NULL` 的 select），删除必须在任何 mutation 前整笔拒绝。检查通过后才以 fencing CAS 创建 target-scoped delete job，或把 target 自己的 recovery job 原地接管为 `delete/fencing`，保留待清理 ref并把 target 置为 `updating`。从该事务提交起，业务层拒绝任何会选择 target 或在 current/pending 引用 target 的 apex 上开启的新 workflow。
- 上述第一个 delete fence 是纯数据库协调事务：它不取得也不等待 package asset lock，否则长时间运行的旧 authoring child 会阻止删除意图落库，并可能在 fence 建立前完成更多发布动作。fence 提交后的 Git/candidate/runtime 清理必须取得 asset lock，再用新建的短数据库 scope 复核同一 delete job/fencing epoch，之后才产生文件副作用。
- delete fence 后不自动 cancel/abort/reject 其他 workflow；首事务已证明不存在跨 target 冲突，恢复时若再观察到此类 job必须 fail closed。被接管 writer 的发起 apex 仅 pending 指向 target 而 current 不指向时，在 replacement-plan 事务中清该候选 binding和waiting。随后为每个 current 引用选择 active 替代 package（默认 `0`），把 replacement 写入 pending、置 waiting=true，并将 delete job 转为 `draining`。排空后，最终事务复查引用集合与替代仍 active，再原子重绑 current、清 pending/waiting、删除 delete job 和 package 行；COMMIT 回包不确定时先重读 DB 判定，不能重复猜测。提交后删除运行目录和 Git ref，Git 对象以后 GC。
- 删除 package 不自动删除、迁移或判定任何业务表和数据。受支持的 package lifecycle/workflow/API 永不修改或删除 package `0`；不声称能阻止受信任 package 用已授权的 `ctx.db` SQL 破坏治理行。
- 任意项目表读取加获准的公网 helper 请求意味着 package 和候选生成器仍处于 trusted-code threat model，不是完整 hostile-code sandbox：candidate 在人工审核前的 validation 就能读取项目表，并把数据放入通过平台策略的 URL/header/body。独立 network namespace 阻止宿主/外网直连和 raw-socket 绕过，但人工审核仍只是发布门，不是保密/防外传安全边界；事务、只读源码和凭据隔离也不构成表级隔离或防外传承诺。

## Site-AI 生成约束

- 生成后端是 CLI agent loop；agent 在 Git 外的 run-scoped candidate 中直接编写完整 package，通过确定性 package 检查和 rollback 型动态验证后等待人工审核。
- authoring MCP 子进程是无数据库状态的 stdio 代理；平台向它注入的 authoring capability 恰好只有私有 Unix socket 路径和 64 个十六进制字符的随机 token，不注入项目 DSN、密码、connection、cursor 或 `ProjectSession`。
- 真正的 authoring 工具在宿主 broker 中执行。宿主对每个已认证的 `tools/call` 独立取得短共享 execution lease，新建 gated `ProjectSession` 和 `SiteAiToolContext`，返回单个响应后立即关闭。CLI/stdio MCP 的整个生命期不持有 DB scope 或 execution lease；gate 或 DB 不可用时当次调用失败，不绕过数据库继续。
- 生成物必须是 apex-neutral：当前 apex 通过运行上下文传入，不写入 package 数据库身份。
- codec、crawler、解析器、模板和 fixture 都只是任意可选内部文件，没有特殊平台身份或统一输出契约。固定平台入口只有 `router.py` 和 `lifecycle.py`。
- 运行时确定性 package 契约错误 fail closed；LLM 只参与离线生成、审查或修复，不参与一次正常请求的在线仲裁。
- LLM 的“不创建 package”与人工拒绝一个已创建候选是两件事：前者从不产生 package 行，后者删除已创建的 `updating` 行且不复用 ID。
- 现场探索由 LLM 自主决定，不是固定步骤；authoring live-fetch 工具可从已公布的 `direct`、`pool:auto` 或 opaque route 中选择，但不暴露代理坐标。accepted/candidate package runtime 的网络只经宿主 helper；scheduler plan 的 helper attempt 另受 host-owned `max_fetches/max_seconds` 强制。
- Site-AI 不使用站点级 `mission`。主题词以结构化代码数据传入，所有站点共用通用 prompt，代理地址和凭据不向模型暴露。
- 一次性站点、模型、推理强度、代理设置和评测归档层级只属于对应评测参数，不是持续产品约束。

## 实现与维护入口

- 当前 as-built 架构：`docs/architecture.md`
- 持久化边界：`docs/persistence-principles.md`
- 目录归属：`docs/repository-structure.md`
- 当前明确决定：`docs/review-decisions.md`
- 实现差距：`docs/current-state-and-architecture-debt.md`
- package 与零强制持久化的现行详细设计和实现说明：`docs/site-ai-package-storage-simplification-plan.md`
- 未决事项：`docs/open-questions.md`
- mounted API：`docs/api-route-inventory.md`

新需求先更新本文；实现完成后再同步架构、差距、领域文档和验证测试。不要在历史日志中建立新的规范入口。
