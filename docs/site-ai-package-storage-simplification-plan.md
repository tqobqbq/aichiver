# Site-AI Package 与存储简化：确认需求及执行方案

状态：owner 已确认目标，代码和数据库尚未实施。

本文详细记录 package、trial 和 Site-AI 持久化讨论形成的最终需求，并给出按依赖排序的执行方案。
产品约束以 `docs/requirements-and-framework.md` 为最高权威；本文是该约束的实施基线。
`docs/architecture.md` 在迁移完成前继续描述当前实现，不得据此否定本文目标，也不得提前改写成已完成。

## 1. Owner 确认的需求原则

### 1.1 Package 是唯一代码治理单位

- 一个 package 对应 `site_ai_packages` 一行；不再以包内 Python 文件、crawler、codec、router 或
  plan 为数据库实体。
- `crawler_scripts` 必须完全删除，且不得新建 `route_packages`、`executable_scripts`、
  `package_files` 或其他同义替代表。
- 审核仍覆盖 package 内所有代码，但只产生一个 package 级结论、一个状态和一份聚合 trial
  计数；没有逐文件状态或逐文件审核。
- package ID 同时是目录 ID，目录固定为 `scripts/site_packages/<package_id>/`。数据库不保存
  `script_path` 或 `package_path`；包内文件选择由约定入口和 package 自己的 router 决定。

### 1.2 一个 package 可以服务多个 apex

- `site_ai_packages` 不属于单个 apex，不保存 `apex_domain_id` 或 `apex_hostname`。
- 多个 `apex_domains` 行可以指向同一个 `site_ai_packages.id`；关系方向必须是
  `apex_domains.site_ai_package_id -> site_ai_packages.id`。
- package 代码必须从当前运行上下文取得 apex/hostname，不得把生成来源 apex 当成 package
  永久身份。
- 单个 apex 的网络、页面结构、认证、代理或运行失败只影响该 apex 或其 plan，不能冻结其他
  apex 正在使用的共享 package。

### 1.3 Package 表只保存最小状态

- 不增加 `package_kind`、`predecessor_package_id` 或 `content_sha256`。
- 不维护平台 package 版本链、内容哈希证明、跨版本 lineage 或通用 rollback。
- 不在 package 行复制 manifest、codec contract、change plan、失败证据包或 review summary。
- 详细响应、页面、record、LLM transcript 和审查 dossier 不得因“以后可能有用”而进入 package
  JSON。

### 1.4 抓取默认不持久化内容

- 普通 Site-AI fetch、codec 和 render 的输入输出默认只存在于当前执行内存中。
- 调用 `capture_url`、router 或网络 gateway 本身不授权写数据库或对象存储。
- 平台不得自动保存 source capture、source-response Artifact、request-body Artifact、record、
  package provenance 或发现结果。
- 脚本可以显式写自建表、显式保存 archive capture、显式调用 `store_artifact`、显式
  `submit_url`，也可以什么都不保存。
- “执行成功”由网络/脚本/内存验证结果决定，不由是否得到 capture ID、Artifact ID 或 record ID
  决定。

### 1.5 平台不提供统一 record backend

- `site_ai_record_views` 必须完全删除且没有替代表。
- 不新增薄索引、record locator、统一 JSON 行、物化视图或 Artifact-backed record index。
- 表结构、字段、JSON/JSONB/TEXT/二进制选择、实体 key、upsert、历史保留和渲染数据由脚本决定。
- 通用 review、历史验收、render 和人工标签不得反向把统一 record 重新变成隐含必选项。

### 1.6 Trial 只保存包级计数

- `script_trials` 和 `site_ai_trial_runs` 都必须删除。
- 每次 trial 不永久保存 capture、Artifact、record、validation JSON 或逐次事件行。
- 成功只原子增加 package 的聚合成功计数；可归因于 package 的失败设置 package 状态并保存
  紧凑原因。
- 网络、限流、代理、数据库、对象存储和 worker 等环境故障不增加成功计数，也不能把 package
  判为失败。
- trial 中脚本显式写入的内容只能进入临时隔离，结束后清理，不自动晋升为生产数据。

### 1.7 减少存储优先于平台通用能力

下列能力在脚本未显式持久化时明确不保证：

- 恢复原始响应；
- 按 URL 查询过去执行；
- 通用 capture 回放；
- 历史 codec 重提取；
- 统一 production recent-record review；
- 对通用 record ID 做人工标签；
- 证明某段内容由哪个 package/capture 产生；
- 用旧输入自动验证新 package。

这些是 owner 接受的能力取舍。实现不得以审计、正确性或用户体验为理由偷偷恢复默认保存。

## 2. 本次讨论确认的表级结论

| 表或字段组 | 目标 | 是否有替代表 |
|---|---|---|
| `crawler_scripts` | 删除 | 无；`site_ai_packages` 已是包注册表 |
| `script_trials` | 删除 | 无逐次事件；成功计数放 package 行 |
| `site_ai_trial_runs` | 删除 | 无独立 run 行；状态和成功计数放 package 行 |
| `site_ai_record_views` | 删除 | 无 record index、locator 或统一 JSON 表 |
| `site_ai_packages` 五个 JSON | 删除 | 不把相同大对象搬入其他核心表 |
| capture 上的 `script_id` / processor script ID | 删除 | 不换成强制 `package_id` provenance |
| `apex_domains.route_script_id` | 删除/迁移 | 改为指向现有 `site_ai_packages.id` 的 `site_ai_package_id` |
| `crawl_plans.route_script_id` | 删除/迁移 | plan 归 apex，运行时经 apex 解析当前 package |
| `human_labels` | 本讨论未决定整表删除 | 删除依赖 record-view subject 的路径；其余明确消费者另行保留 |
| `llm_jobs` | 本讨论未决定删除 | 可保存紧凑 job 生命周期/拒绝结果，但不得转存完整抓取内容 |
| `topic_page_labels` | 不在本次删除范围 | 保持现有主题学习消费者 |
| `topic_term_candidates` | 不在本次删除范围 | 保持现有主题审查消费者和 retention 规则 |

“未决定整表删除”不是永久保留承诺，只表示本方案不能越权顺带删除。后续若要删除，应先单独审计
真实消费者和用户工作流。

## 3. 目标数据模型

### 3.1 `site_ai_packages`

目标表只需要：

```text
site_ai_packages
  id                   BIGINT PRIMARY KEY
  status               package 生命周期状态
  trial_success_count  非负聚合成功计数
  status_reason        有界紧凑原因，可空
  created_at           创建时间
  updated_at           最近状态变更时间
```

`status_reason` 由当前 `review_note` 收敛/重命名，不增加第二份 failure/review note。字段必须有长度上限，禁止
写入 raw HTML、完整异常 evidence、LLM transcript 或 review summary。

目标字段处理：

| 当前字段 | 操作 | 理由 |
|---|---|---|
| `id` | 保留 | package 和目录唯一身份 |
| `apex_domain_id` | 删除 | 关系方向错误，不支持多 apex 复用 |
| `script_id` | 删除 | 文件注册表消失，包 ID 已是执行单元 |
| `apex_hostname` | 删除 | apex 属性，不是 package 属性 |
| `package_path` | 删除 | 固定由 package ID 推导 |
| `package_version` | 删除 | 不维护平台版本链 |
| `status` | 保留并收敛语义 | package 级 trial/审核/启用状态 |
| `staging_run_id` | 删除 | 不保留独立 trial run 身份 |
| `consecutive_successes` | 重命名 `trial_success_count` | package 失败即终态时只需一个成功计数 |
| `rewrite_failures` | 删除 | 不在 package 保存 rewrite 历史 |
| `manifest_json` | 删除 | 不在 DB 复制包内容/结构 |
| `contract_json` | 删除 | codec/断言是包内实现，不是 DB fallback |
| `change_plan_json` | 删除 | 不属于 package 核心状态 |
| `failure_summary_json` | 删除 | 仅保留有界 `status_reason` |
| `candidate_git_ref` | 删除 | 不维护候选版本证明 |
| `approved_git_commit` | 删除 | 不维护平台内容版本/provenance |
| `production_success_count` | 删除 | 多 apex 共包时无正确全局语义；已有 apex 计数 |
| `review_checkpoint_json` | 删除 | 不保存完整 review workflow/summary |
| `reviewed_at` / `approved_at` | 删除 | `status + updated_at` 足够 |
| `review_note` | 重命名 `status_reason` | 只保留一份紧凑原因 |

数据库不再保存 manifest，不代表 package 不能拥有配置文件。包可以自行使用 `router.py`、codec、
`plans.py` 或内部配置；平台只依赖固定入口和 package 级静态接口，不把文件清单复制为数据库身份。

### 3.2 `apex_domains`

目标关系：

```text
apex_domains
  id
  site_ai_package_id  BIGINT NULL REFERENCES site_ai_packages(id)
  status
  crawl_count
  success_count
  failure_count
  ...现有 apex 状态...
```

- 多个 apex 可以保存同一个 `site_ai_package_id`。
- `NULL` 表示没有专属 Site-AI package，使用平台明确的默认行为。
- apex 是否 active/paused、某站点运行成功/失败和 generation attempt 都留在 apex；不得累计到共享
  package。
- candidate package 可以在未绑定 apex 的情况下按 `package_id + 临时 apex 上下文` 试跑；批准后才
  原子更新目标 apex 的 FK。

### 3.3 Package 目录和更新

```text
scripts/site_packages/<package_id>/router.py
scripts/site_packages/<package_id>/...package-owned files...
```

- 运行时使用内存中的 `package_id` 定位目录和实施 DDL/权限 gate，但不把该 ID 自动写入抓取结果。
- 更新一个被多个 apex 共用的 package 时，候选文件先在仓库外临时目录验证。只有确认要同时改变
  全部使用者时才原子替换原目录。
- 如果只有部分 apex 需要不同实现，则创建新的 package 行/目录并只切换这些 apex。新旧包之间不
  保存 predecessor 关系。
- 无 apex 引用、无运行 frame 且不再需要的 package 可以删除目录和行；删除前只检查当前 FK 和
  运行 gate，不为历史 lineage 保留它。

### 3.4 Plan 身份

共享 package 下，plan 的调度、cursor、错误和限速都属于具体 apex，目标唯一身份为：

```text
(apex_domain_id, entrypoint)
```

`crawl_plans` 删除 `route_script_id`，增加/使用 `apex_domain_id`。执行时读取该 apex 当前的
`site_ai_package_id`，再调用包内 entrypoint。不保存 bound package version；package 切换后下一次
plan 自然使用新包。

## 4. 目标执行语义

### 4.1 默认路径

```text
apex -> site_ai_package_id -> router.py
                              |
                              v
                     fetch_http/fetch_playwright
                              |
                              v
                  response/codec result in memory
                              |
                  +-----------+-----------+
                  |                       |
             return/discard          explicit write
                                          |
                         custom table / Artifact / archive capture / submit_url
```

默认分支不产生新的 content durable rows。现有 frontier worker 对已经调度的 `get_urls` 更新本轮
attempt/success 摘要，属于调度事实；它不得因此自动创建 capture、Artifact 或 record。

### 4.2 显式能力必须一项一效

| 显式调用 | 允许的 durable effect |
|---|---|
| `fetch_http` / `fetch_playwright` | 无内容写入；只消耗限速/执行预算 |
| `submit_url` | 写入 GET frontier 身份/候选事实，不保存当前响应 |
| custom-table helper | 只写脚本指定表和字段 |
| `store_artifact` | 只写指定字节及 Artifact 元数据 |
| durable archive-capture API | 原子创建明确请求的 URL/request/capture/Artifact 图 |
| package status/trial settlement | 只更新 package 最小状态/计数 |

一个 helper 不得顺带触发另一类写入。例如 `store_artifact` 不创建 capture，custom-table 写入不创建
source Artifact，archive capture 不创建统一 record view。

### 4.3 显式 archive capture

保留 `get_captures`、`post_captures`、`request_bodies` 和 `artifacts` 是为了脚本主动选择的归档路径，
不是普通 Site-AI fetch 的平台主线。只有进入该路径时才适用：

- URL/request body/capture/Artifact 原子关系；
- exact bytes 和 content type 校验；
- 离线回放和 `/render/{unix_seconds}/{original_url:path}`；
- 不回源和坏 Artifact fail closed。

capture 行不再强制保存 `script_id`、`artifact_processor_script_id` 或替代 `package_id`。脚本若确实
需要生产者审计，可以在其自建数据结构中主动保存。

### 4.4 内存与日志边界

删除 durable 内容不等于允许无限内存或旁路保存。实现必须：

- 对 response bytes、codec output、record 数量/深度和 nested fetch 设置有界限制；
- 执行结束及时释放 raw bytes 和浏览器对象；
- 日志/异常只保留错误种类和有界摘要，不写完整 response/record；
- `llm_jobs.result_json`、`status_reason` 和 human-label evidence 不得成为 raw 内容仓库；
- 未选择持久化时，对象存储故障不参与普通执行成功判定。

## 5. Trial、审核与失败归属

### 5.1 Trial 成功计数

- 每个 package 同时只允许一个被认领的 trial loop；使用现有 worker/job claim 和 package 行锁串行
  结算，不新增 trial event 表。
- 每次内存执行完成全部 package 断言后，执行原子
  `trial_success_count = trial_success_count + 1`；达到全局配置阈值后进入候选状态。
- 计数更新设置阈值上限，worker 恢复时从当前计数继续，因此 crash-after-commit 不会要求保存逐次
  capture ID 来去重。
- trial threshold 是平台配置，不放入 `manifest_json` 或 package JSON。

### 5.2 Trial 失败分类

| 失败 | package 结算 |
|---|---|
| 语法、import、接口、静态安全检查失败 | `failed` + 有界原因 |
| codec/断言/脚本逻辑确定性失败 | `failed` + 有界原因 |
| 脚本显式写入违反 SQL/事务契约 | `failed` + 有界原因 |
| 网络超时、HTTP 临时错误、限流拒绝 | 不计成功，不改 package 为失败 |
| 代理、认证、browser/solver 不可用 | 不计成功，不改 package 为失败 |
| DB/Artifact/worker 平台故障 | 不计成功，不改 package 为失败 |

当一个页面的结构只对某 apex 不适用时，默认视为 apex/package 绑定不合适，不得直接冻结共享
package。需要生成新包时创建独立 package 并切换该 apex。

### 5.3 Trial 隔离

- 无显式写入的 trial 不创建 trial schema、capture 表副本或 Artifact namespace。
- 首次显式 custom-table/Artifact/archive 写入时才按需建立隔离资源。
- trial 隔离不克隆 `script_trials`、capture 表、`site_ai_record_views` 等固定核心表。
- trial 成功和失败都清理临时 schema、目录和 bytes；不把 trial 内容晋升到 production。
- package 审批只晋升代码/状态和 apex 绑定，不检查 staging record 数量。

### 5.4 审核输入

package 审核可使用：

- package 全目录静态检查结果；
- 本次 trial 的有界内存 summary；
- 人工当场触发的 bounded live review；
- package 自带 fixture/self-test；
- 脚本自己显式保存并主动提供的 review 数据。

平台不得要求 capture、Artifact 或统一 record 作为审核前置。若没有 durable 证据，审核页面关闭后就
不能恢复当次样本，这是接受的行为。

## 6. 删除 `site_ai_record_views` 后的消费者处理

| 当前消费者 | 目标处理 |
|---|---|
| package approval 的 staging row gate | 删除；改查 package trial 状态/计数和人工决定 |
| `get_record_by_url` | 不再由平台实现；package 可自行提供 |
| `render_url` | package 从自有存储渲染；无存储时可以不支持 |
| historical acceptance | 删除通用 record/Artifact 重提取；改用可选 fixture/live/self-owned data |
| production review recent records | 删除；按需调用 package 有界 review summary |
| review dossier | 只显示 package 状态和当次显式提供的数据，不查统一 record |
| extraction-quality human label | 删除 record-view subject/queue；是否建立脚本自有 subject 另行决定 |
| generic table browser | 不再暴露 `site_ai_record_views` |
| staging record promotion | 删除；trial 数据不晋升 |
| record persistence identity/hash | 删除整个证明链，不换成 locator |

## 7. 删除 `crawler_scripts` 后的消费者处理

| 当前职责 | 目标处理 |
|---|---|
| script path 注册/查找 | `package_id` 推导目录，固定入口加载 |
| 每文件状态/审核 | package `status` |
| capture provenance FK | 删除，不换成 package FK |
| DDL trial gate | package 状态 + `trial_success_count` |
| package/record/trial FK | 对应表/字段删除 |
| worker RPC `script_id` | 改为非持久 runtime `package_id + apex context` |
| custom table namespace | 脚本显式决定逻辑表；平台只实施标识符/权限/隔离门 |
| plan identity | `(apex_domain_id, entrypoint)` |
| `/api/scripts` 治理面 | 删除或并入现有 package API，不保留兼容壳 |
| 默认 `script_id=0` | `apex.site_ai_package_id IS NULL` 的明确默认行为 |

## 8. 数据库迁移设计

本变更是破坏性 schema 收敛，不做长期双写或兼容读。迁移前允许备份；迁移后旧版本程序不能继续
运行。创建单一 Alembic revision（当前 head 之后）并设置不可逆 downgrade。

### 8.1 预检

迁移命令在任何 DROP 前输出并验证：

- 每个 apex 当前 `route_script_id` 对应的最新真实 package；
- 同一 apex 是否存在多个不可判定的 active package；
- `crawler_scripts` 中默认、手写、domain 和 generated standalone 脚本；
- 仍被引用的 `script_trials`、trial schemas、record views 和 custom tables；
- `human_labels` 中指向 record view 的 subject 数量；
- package 目录是否符合可由 ID 推导的布局；
- 旧 trial Artifact namespace 和成功审批后未清理 schema。

无法唯一映射的 apex 不猜测：将 `site_ai_package_id` 留空并列入迁移报告。由于旧模型兼容不是目标，
不得为歧义数据保留 `crawler_scripts`。

### 8.2 迁移顺序

1. 给 `apex_domains` 增加 nullable `site_ai_package_id` FK。
2. 为每个当前有效 apex 找到其真实 `site_ai_packages.id` 并回填；默认 route 映射为 `NULL`。
3. 给 `crawl_plans` 增加 `apex_domain_id`，按旧 route/package/apex 关系回填；建立
   `(apex_domain_id, entrypoint)` 唯一约束。
4. 将 `site_ai_packages.review_note` 收敛为有界 `status_reason`，将
   `consecutive_successes` 收敛为 `trial_success_count`。
5. 删除指向 `site_ai_record_views` 的 human-label 行或 queue 状态；不迁移为虚构 subject。
6. 删除旧 trial schemas 和 trial Artifact namespaces。
7. 删除 `site_ai_record_views`、`script_trials`、`site_ai_trial_runs`。
8. 从 GET/POST capture 删除 `script_id` 与 `artifact_processor_script_id` 及其 FK/index。
9. 从 `site_ai_packages` 删除 apex/script/path/version/run/JSON/Git/review/production 计数字段和索引。
10. 删除 `crawl_plans.route_script_id`、`apex_domains.route_script_id`。
11. 删除 `crawler_scripts` 和关联 enum/index/API schema。
12. 运行 schema fingerprint/drift 检查，确认没有同义替代表或遗留 FK。

### 8.3 旧 package 与 custom table

- 当前一 apex 一包的数据先保持为多个独立 package 行；迁移不自动猜测哪些包代码相同并合并。
- 迁移后可以由人工或后续 package 复用流程把多个 apex 指向同一已验证包，再删除无引用重复包。
- 旧 `wa_custom_<script_id>_*` 表无法仅靠包关系证明新语义。先生成清单；需要的数据由对应脚本显式
  迁移，未声明保留的旧 Site-AI custom table 按破坏性迁移策略删除。
- 不新增 mapping 表保存旧 script ID。

## 9. 代码执行阶段与完成门

### Phase 0：冻结需求、基线和失败测试

- 把本文和 `requirements-and-framework.md` 作为目标基线；
- 记录当前 schema、核心表行数/大小、Artifact bytes、trial schema 数量；
- 为多 apex 共包、零副作用 fetch、package-only trial 和显式 archive capture 建立失败测试；
- 对工作树做 `rg` 依赖清单，分别跟踪 crawler、record view、trial 和 provenance；
- 备份迁移样本，但不增加生产兼容表。

完成门：当前 as-built 测试基线可重复，新目标测试在旧代码上按预期失败，存储基线有可比数据。

### Phase 1：建立 package-only 路由

- 修改 `ApexDomain` 与 `SiteAiPackage` ORM；
- 路由改为 apex -> `site_ai_package_id` -> 固定 package 目录；
- package runtime、worker、CLI、API 和 ScriptContext 使用内存 `package_id`，不查询
  `CrawlerScript`；
- package manifest/contract 中删除 apex 和每文件 DB `script_id` 依赖；平台运行不再依赖 DB
  manifest 镜像；
- 将 package 审核改成一次扫描整个目录、一次状态结算；
- package 失败与 apex 失败拆锁、拆事务。

完成门：两个以上 apex 可同时指向并执行同一 package；单个 apex 失败不改变 package 和其他 apex；
运行路径不查询 `crawler_scripts`。

### Phase 2：迁移 plan、DDL 和 trial 聚合

- `crawl_plans` 改为 apex 级身份并在执行时解析当前 package；
- DDL helper 从逐文件 trial/review 改为 package 状态和聚合成功计数；
- 删除每次 `standard_capture` 的 `record_trial`；
- 将 `site_ai_trial_runs` 状态机并入 package 状态/计数；
- 实现成功计数的行锁/原子上限更新和环境失败分类；
- trial 隔离按显式写入懒创建，成功/失败都 GC。

完成门：连续 trial 不增加 capture、Artifact、record 或 trial-event 行；只看到 package 计数变化；
package 失败只有一条紧凑原因；DDL gate 不读取脚本表。

### Phase 3：把零副作用 fetch 设为默认

- 将现有 `NetworkGateway.fetch_http/fetch_playwright` 的零写入语义提升为普通 Site-AI fetch 基础；
- 拆开 `standard_capture` 的 fetch 与 persist，去除无条件 `store_capture`；
- 移除必须调用 `capture_record_writer` 的执行门；
- 移除自动 source provenance enrichment、Artifact ref 注入和 capture/package identity 验证；
- 让 discovery、`submit_url`、custom table、Artifact 和 archive capture 都只能由显式调用触发；
- 加入内存、日志和错误摘要上限。

完成门：对空数据库执行普通 GET、POST、HTTP 和 Playwright Site-AI fetch 后，除限速/既有调度状态
外，domain/URL/capture/request body/Artifact/record 表行数和对象存储 bytes 均不变化。

### Phase 4：彻底删除统一 record 流

- 删除 `site_ai/records.py` 的平台 record backend；
- package approval 删除 staging record gate 和 promote-staging-records；
- historical acceptance 改为可选 fixture/live/package-owned provider，无证据时明确 unavailable；
- production review/review dossier 不再查询 recent record rows；
- `script_base.py` 的默认 `get_record_by_url/render_url` 不再依赖平台表；
- 删除 extraction-quality record-view label subject 和控制台队列；
- trial staging 不再克隆 record-view 表。

完成门：生产代码、测试、API/schema 和 trial schema 都不存在 `SiteAiRecordView`；没有任何新增统一
record 表或 locator。

### Phase 5：收敛生成、拒绝、审核与 package JSON

- generation/materialization 输出 apex-neutral package；
- 拒绝生成只结算现有 job 的紧凑 decision/reason，不创建 package 行；
- review/API response 不再依赖 package 五个 JSON；
- rewrite 候选使用临时目录，决定共享更新或新 package 后再原子发布；
- package 表只返回最小字段；前端删除 manifest/contract/change-plan/failure/checkpoint 展示依赖；
- 对 job result、error 和 status reason 实施长度/内容限制及 retention。

完成门：`site_ai_packages` 每行都对应实际目录；拒绝不会增加 package 行；五个 JSON 列和消费者
全部消失。

### Phase 6：执行破坏性迁移并删除 registry

- 实现并演练第 8 节 Alembic revision；
- 删除 CrawlerScript/ScriptTrial/SiteAiTrialRun/SiteAiRecordView ORM 与 exports；
- 删除 `/api/scripts` 及按 script trial/review/DDL 的 API；需要的功能只保留 package 版本；
- 删除 bootstrap crawler 注册、默认 script row 和独立 script review；
- 更新 readiness、schema status、table browser、overview 和 benchmark；
- 删除旧 migration assumptions 的现行测试，不增加兼容模型。

完成门：fresh DB 与升级 DB schema 一致；四张目标表不存在；所有 package/apex/plan FK 正确；旧程序
被明确拒绝而不是静默运行在半迁移 schema。

### Phase 7：文档、API、前端和死代码收尾

- 更新 `architecture.md` 为新 as-built；
- 同步 `script-authoring.md`、`script-runtime.md`、`security.md`、`rollout.md`、
  `repository-structure.md`、API inventory、控制台和示例；
- 删除现行文档中的 source Artifact 必存、record-view、route script、逐文件 trial 和 package
  apex-owned 表述；历史日志只加非规范说明，不改写历史结果；
- 删除无路由消费者的 records/provenance/lineage/promotion helper 和测试 fixture；
- 更新前端 package 类型、页面和空状态。

完成门：除历史/迁移删除说明外，现行源码和规范文档对已删概念 `rg` 为零；架构债务不再把本方案
列为未实现。

### Phase 8：存储与性能验收

- 在相同 URL、响应和脚本负载上比较迁移前后 DB bytes、Artifact bytes、写入行数和事务次数；
- 验证普通 fetch 的默认新增内容 bytes 为零；
- 验证 trial 只更新一行 package，且 trial schema/namespace 最终为零；
- 验证显式 custom table/Artifact/archive capture 只产生所选数据；
- `EXPLAIN` 核对 apex -> package、apex plan 和显式 capture 查询；
- 运行长时间循环确认没有临时 schema、软删 record 或 orphan Artifact 增长。

完成门：第 11 节全部验收标准满足，并有迁移前后存储报告。

## 10. 测试矩阵

### 10.1 Package 与多 apex

- 两个 apex 指向同一 package，并发路由得到同一目录；
- package 不含 apex 字段，运行上下文分别提供正确 hostname；
- apex A 网络失败只增加 A 的失败事实，B 和 package 不变；
- package 静态/接口失败使 package 失败，但不伪造某个 apex 为根因；
- candidate 未绑定也可用显式 apex context 试跑；批准后 FK 原子切换；
- 删除仍被 apex 引用的 package 被拒绝；无引用包可 GC。

### 10.2 默认零持久化

- 普通 GET/POST fetch 前后 URL/capture/request body/Artifact 行数不变；
- object storage written bytes 不变；
- 没有 `source_capture_id`、`artifact_refs` 或自动 `package_id` 输出进入 durable store；
- DB/Artifact storage 故障不影响完全无写入的内存 fetch；
- response 超过内存界限时明确失败，但不把 body 放入日志。

### 10.3 显式持久化

- `submit_url` 只增加 frontier 事实；
- custom table 写入只增加目标表行；
- `store_artifact` 只增加 Artifact bytes/metadata；
- 显式 GET archive capture 原子保存 URL/capture/Artifact 并可离线回放；
- 显式 POST archive capture 原子保存规范 request identity/body/response；
- 任一显式写入失败完整回滚，不留下 dangling reference；
- 显式 capture 不要求 script/package provenance 列。

### 10.4 Trial

- N 次成功后 package 计数恰为 N，不存在 N 条 event/capture/record；
- crash-after-count 恢复不会越过配置阈值；
- package 断言失败写 `status_reason`，内容有界且不含 raw response；
- transport/platform failure 不计成功也不把 package 标失败；
- trial 无写入时不创建 schema；显式写入时创建并在所有出口清理；
- DDL gate 只检查 package 级状态和计数。

### 10.5 Schema 与删除

- fresh metadata 不含四张删除表；
- upgrade 后 `to_regclass` 对四表返回 `NULL`；
- capture 无 script/processor columns；
- package 无 apex/script/path/version/五 JSON/Git/review/production count columns；
- apex FK 允许多行引用同一 package；
- plan 唯一约束为 apex + entrypoint；
- schema drift/fingerprint 与 Alembic head 一致；
- API、OpenAPI、前端 types 和 table browser 不暴露已删对象。

### 10.6 建议验证命令

```bash
make test
make test-integration
make frontend-test
make frontend-build
make local-schema-drift-check
make local-readiness
make local-gate
```

迁移测试还必须覆盖 fresh install、从当前 head upgrade、失败回滚事务、备份恢复和二次运行
idempotence。破坏性 revision 的 downgrade 应明确拒绝，而不是创建空壳旧表。

## 11. 最终验收标准

### 11.1 数据模型

- `crawler_scripts`、`script_trials`、`site_ai_trial_runs`、`site_ai_record_views` 不存在；
- 没有新增承担相同职责的表、物化视图或 JSON registry；
- `site_ai_packages` 一包一行且只有最小字段；
- 多个 apex 可引用同一 package，package 不含 apex 身份；
- package ID 可直接推导目录，不查询 path registry。

### 11.2 执行与存储

- 普通 Site-AI fetch 默认不增加任何内容行或 Artifact bytes；
- 每一种 durable effect 都能追溯到脚本的显式 API 调用；
- trial 不永久保存每次执行，只更新 package 聚合计数/状态；
- `site_ai_record_views` 没有替代 backend；
- 显式 archive capture 仍可严格离线回放，普通无写 fetch 不冒充可回放。

### 11.3 治理与共享

- 审核单位是完整 package，不是文件；
- 单 apex 故障不冻结共享 package；
- package 本身失败有紧凑原因，环境故障不误判；
- refusal 不创建假 package；
- 无通用 provenance、lineage、hash 或 rollback 的 UI/API 承诺。

### 11.4 存储效果

- 默认 fetch 的 capture/Artifact/record 写放大降为零；
- trial schema、trial Artifact namespace 在任务结束后为零；
- 没有软删 record-view 长期堆积；
- package JSON、逐 trial JSON 和逐文件 registry 空间消失；
- 存储报告分别列出数据库表/索引、Artifact bytes、自定义表和临时对象，不能只比较行数。

## 12. 风险与明确接受的取舍

| 风险/失去能力 | 处理或接受方式 |
|---|---|
| 无 source response 无法重提取 | 接受；需要者由脚本显式保存 |
| 无 package provenance 无法证明生产者 | 接受；需要者由脚本自存 |
| 无 record backend 无通用查询/review | 接受；使用 package 自有接口或当场内存 review |
| 无 predecessor/hash 无平台 rollback/篡改证明 | 接受；不在 schema 补回 |
| 共享 package 被单 apex 误冻结 | 拆分 apex/package 失败结算并加并发测试 |
| in-place 更新影响全部共享 apex | 只在明确全体更新时使用；否则新建独立包并切换子集 |
| 无 trial event 难以审计每次执行 | 接受；只保留计数和最终原因 |
| worker retry 重复计数 | 单 claim、串行 loop、行锁和阈值上限，不建事件表 |
| 脚本自建表导致 schema 不一致 | 由脚本负责；平台只做 SQL 安全、权限和 trial 隔离 |
| 内容从 DB 转移到日志/job JSON | 对日志、异常、job 和原因字段设硬上限与敏感内容测试 |
| 旧数据无法无损映射 | 输出报告、无法判断则解绑；不保留兼容表 |

## 13. 文档同步边界

本次需求确认立即更新：

- `requirements-and-framework.md`：目标权威；
- `persistence-principles.md`：目标持久化边界；
- `review-decisions.md`：标记为已确认、未落地；
- `current-state-and-architecture-debt.md`：如实登记代码差距；
- `research-index.md`、`open-questions.md`：移除已失效的现行结论和伪缺口；
- `2026-07-29-operator-console-and-client-replay-design.md`：降级为只描述显式 archive capture 的历史设计；
- 本文：详细执行基线。

实现阶段再同步当前事实文档，避免提前伪装完成：

- `architecture.md`；
- `script-authoring.md`；
- `script-runtime.md`；
- `security.md`；
- `rollout.md`；
- `repository-structure.md`；
- `api-route-inventory.md`；
- operator console、示例和 benchmark 文档。

历史评测日志不重写历史结果，只在必要时加“其中旧持久化描述已非现行需求”的非规范说明。

## 14. 完成定义

本方案不是“把四张表 DROP 掉”就完成。只有同时满足以下条件才算完成：

1. package 是唯一代码身份和审核单位，多个 apex 能安全复用；
2. 普通 Site-AI fetch 默认真正做到零内容持久化；
3. 所有内容写入都来自脚本显式能力且互不夹带副作用；
4. trial 永久状态只剩 package 聚合计数和紧凑原因；
5. 统一 record backend、逐文件 registry、逐 trial 事件及全部消费者被删除；
6. 没有同义替代表、兼容壳、双写或隐藏 provenance；
7. fresh/upgrade schema、后端、前端、文档和存储验收全部通过。
