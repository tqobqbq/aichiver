# 当前明确决策登记

本文登记仍有效的决定。需求以[需求与框架](requirements-and-framework.md)为准；实现与证据缺口见
[当前状态与债务](current-state-and-architecture-debt.md)，Runtime 细节见[运行合同](site-ai-package-runtime-contract.md)。

## Fresh 与最小事实面

- 项目未投入运行，只维护 PostgreSQL 18 与当前 ORM metadata 建出的 fresh schema，不增加迁移链、双写或回填层。
- 平台数据库由当前代码创建，修改 schema 后重建，创建后不随意修改平台定义；删除生产深度 schema 审计。
  主项目表名由代码注入 authoring prompt，禁止生成脚本及工具改变其结构，package 可管理自建业务表。
- ProjectSecond、typed GET/POST Capture、完整 XXH3-128 URL identity、packed Artifact locator 是持久化基线。
  浏览器使用 canonical 十进制 Capture/Artifact ID，Capture identity 始终携带 kind。
- 普通 fetch、process result 和 render 不自动持久化正文；显式 URL/archive/Artifact/SQL/resource 写入才形成 durable effect。
- 不增加通用软删除、普通 Capture FK、WARC/WACZ、统一 record backend、编号 crawler 或逐 trial history。

## 严格 Hash 决定

- 例外仅限 Artifact 内容身份、URL request-target 身份、Git object 身份、持久审计中可恢复 session/capability ID 的
  不可逆假名化，以及无法用数据库 revision/唯一约束表达的真实并发 CAS。
- 既有源码或测试不构成批准。未批准的 hash/digest/fingerprint 应改为原值、结构化事实或已有 revision；新增例外需单独决定。
- feature/schema/model/checkpoint/cursor、term mining 与 benchmark 的摘要清理都已完成；当前保留用途和批准边界见
  [Hash 约束](requirements-and-framework.md#最小机制与严格-hash-禁令)。
  Candidate/package revision 只使用 Git commit OID，不建立另一套 source 摘要。

## 唯一 Runtime 与事务

- 单 worker `serve` 的一个 AppResources 统一拥有 leadership、resident coordinator、workflow、authoring、learning 和
  PackageRuntime；在线 CLI 经 HTTP，不另建资源所有者。
- 保留候选工具 `--validate` 的短命独立 Runtime/资源。它在模型回合内验证 mutable candidate；提交后的 exact-commit
  validation 与 activation prepare 继续保留。统一资源是需要比较方案并验证的架构调整，本轮不实施。
- 同 package 的 router/frontend/periodic 共用常驻 Cell、FIFO、namespace 和长期连接。`cell_target`（默认 16）是空闲回收
  软目标，不保证进程数或 RSS 硬上限；hard cancel 终止该调用所在 Cell，排队中的调用由新 Cell 继续。
- 固定路由入口为 `router.select(url, function_name, kwargs)`；required lifecycle 提供 prepare/trial；宿主能力通过 SDK 模块函数使用，不传 ctx。
  可选 frontend/periodic lazy import，并直接调用命名的公开模块函数。
- Package 是 fully trusted 应用代码，具备应用 DSN、network、filesystem、内部 imports 和 subprocess。
  Root transaction/context 提供便利，不是权限隔离；额外连接和外部 effect 不保证回滚。
- 返回值在 COMMIT 前冻结；全部 live 正常返回均提交，包括 skipped/deferred/render，异常回滚。
  Package 提交后，调用处另用短事务结算 processing/schedule，保留至少一次语义。
- Exact commit validation 使用一次性进程，prepare/trial 后回滚；activation 的 prepare 与 current/package/apex/job/
  frontend/periodic 发布事实同一事务提交。

## Frontier 与 Learning

- Frontier 只有一个 deque：ID 扫描右入、fast 左入、统一左出；queued/in-flight URL 互斥。保留 fixed-tail adaptive ID sweep，
  durable round facts 使用结构化 `urgency_policy_state`，不设 per-URL lease、持久优先队列或 fast lane capacity/burst。
- Fast helper 先以 `0 <= fast_feedback_probability < 1` 独立概率决定是否选择，再按 history priority 或 uniform exploration
  选至多一个；低分 override 与普通 URL 共用 persist。用户确认初始默认概率为 `0.8`。
- 2026-10-04 确认：各模式统一使用 fast feedback，不按 Learning/training 开关另加判断；开启训练时用快速抓取的 Y
  配对内存 X，关闭训练时仍抓取但不训练。本轮已分离 fast URL 与可选训练证据，移除模式对 fast 调度的限制。
- Parent 拥有唯一 mutable model/checkpoint，Cell 经同一 Pipe 只读预测；known package COMMIT 后才能发布 discovery/fast。
  Deferred 可以提交 discovery，但不是 completed 训练标签；rollback/COMMIT unknown 不发布。
- 页面 D、HTML link direct、one-hop expansion 与 asset scorer 分开，一跳只聚合直接 child D。标签只标页面，
  irrelevant 不等于 suppression，持久 score projection 不能反向当作训练 gold。
- Policy 保持 disabled；真实数据、F0、sealed replay 和 Gate A–E 仍未评估。
- 2026-10-04 确认按 Gate 分阶段开放：每阶段通过对应及前序 Gate 后可开放，不必等待后续 Gate。
  A/B/C/D/E 分别对应 shadow/training/admission/active/expansion_active；当前证据不足，配置继续 disabled。
- 2026-10-04 确认保留 selected GET fetch failure 的独立保存与 fetch baseline CAS；本轮已实现确认失败观察的宿主结算，
  与 processing failure 原子提交，并拒绝覆盖较新的 fetch facts。完整响应、宽限期与同调用多次抓取边界见[Runtime 合同](site-ai-package-runtime-contract.md)。

## Source、Workflow、删除与 Frontend

- Package 0 随应用发布，revision 固定为 `deployment`；非零 package 以数据库 current commit 为唯一 source truth，refs 只保持可达。
- Workflow 使用 queued/generating/validating/awaiting_review/publishing/succeeded/failed/cancelled/rejected 九状态。
  Candidate review、validation 和 activation 绑定同一 exact commit，人工动作另绑定 review epoch。
- 已有 package 的 authoring、activation 和同步删除共用 drain；先完成已接受 FIFO 并关闭 Cell，更新期间保持持久 inactive。
  人工等待不持有数据库事务；终态释放 drain，关停后 inactive 继续保护恢复窗口。
- 删除拒绝 Package 0、current/pending apex 引用、enabled plan 和未完成 job；不自动重绑、选择 replacement 或猜测业务表。
- 归档列表先合并候选、排序、截页，再验证展示条目；落选及 lookahead 的损坏不阻断当前页。
- CaptureRef(kind, id) 是跨层 Capture identity；render 先验证 URL/Capture graph。Crawl plan 由 package 拥有，apex 为可选 context。
- Frontend registration 只来自 exact revision 的 `frontend.json`；读取必需的 name/static_root，activation 不运行 build。
  Package frontend 与控制台同源，依赖可信部署及 Origin/CSRF；render 与 archive replay 的 payload 在同地址沙箱 iframe 内运行
  （2026-11-22 起不再配置独立 origin）。
- 2026-10-04 确认保留独立 `apex_blacklist`，不合并到 `apex_domains.status`；撤回此前合并决定，保留现有 `banned` 状态。
- LLM 页面 provider、审核页手动批次与人工标注接口收窄已实施；实际模型质量与 Learning Gate 另行验收。
- ORM 单一 schema 来源、frontend 取消旧版本保留且直接使用 source revision 均已实施；
  目标以[需求](requirements-and-framework.md)为准，实施进度见[现状](current-state-and-architecture-debt.md)。

## 正式 Authoring 与实验

- AuthoringService 通过 LLMAdapter 使用正式数据库完整 SQL、原 packfile、普通 candidate、Git、shell/Python、direct network、
  Web Search 和显式 authoring proxy route；不恢复自定义 Site-AI MCP、旧 tool broker 或 round-local database。
- 生产 adapter/model/effort 在启动时固定，修改后重启生效；实验 round 在启动前冻结配置和输入。
- 模型实验矩阵为 Luna × {xhigh,max} 和 Terra × {xhigh,max,ultra}；Luna/max 是实验起点，产品默认须依据真实质量、稳定性、
  时延与成本决定。当前代码默认不等于产品决定。
- 正式 GLOBAL_NOTES 使用独立 AUTO/MANUAL，AUTO turn 后立即原子更新，MANUAL 独立 diff 审核；package Accept 不联动。
  不建立 notes hash、manifest 或历史版本。
- 实验控制 LLM 依据证据维护共享 notes baseline；原始 round notes 不自动继承，复杂控制器只在 `local_experiments/site_ai/`。
  Clean room 防止前轮答案污染，初始 URL 不定义整个站点范围或逐项验收。
- Template Tree 曾作为可选 authoring 能力保留；2026-11-22 依据 179 个归档生成包与 1504 次 agent 运行均未使用的证据，经确认后删除。

新决定先更新最高权威需求，再同步相关合同与债务。失效决定从现行正文移除，历史过程从 Git history 查阅。
