# 主线二：页面价值、链接价值与自适应 Frontier 设计

> 状态：**机制代码已实施；activation 仍受数据与 rollout gates 阻断**  
> 当前运行面：版本化 policy 为 `mode: disabled`，因此 production 仍使用 pure-ID fallback，不加载模型或创建 fast lane。  
> 证据状态：真实 train/validation/frozen-test 数据尚未冻结，F0 与 Gate A–E 均未评估。  
> 证据机制：受信代码路径内的 path-only freeze、F0 frozen-test non-read、single-use sealed authority、typed runtime
> trace 与 fail-closed rollout dossier 已实现；当前没有 composition-owned production sealed harness，因此没有产生
> 真实 sealed output。  
> 信任边界：上述“gold-blind”只是 trusted-code 数据流属性，不提供同一 OS identity 下的文件机密性，也不能证明
> `prepare-sealed` 前未预览 gold/frozen-test；真实 unseen-label 时序与权限隔离需要独立 OS principal、sealed service
> 或只在 durable output/final receipt 后释放解密能力的独立 key authority。  
> 数据库证据：本机 PostgreSQL 18.6 隔离临时环境已实证 fresh schema/readiness、事务 settlement、learning feedback 与
> adaptive frontier 并发持久化；该机制证据不等于 production rollout，也不改变 disabled 状态。  
> 实施方案：`docs/learning-link-value-and-adaptive-frontier-execution-plan.md`

本文冻结主线二已经落地的机制语义，并继续定义从 disabled 到 shadow/training/admission/active/expansion-active 的
activation 边界。它取代此前未定的 learning activation 候选；代码存在只证明机制可用，不证明模型效果、校准、吞吐、
成本或 rollout gate 已通过。现行 as-built 组合与当前 mode 仍以 `requirements-and-framework.md`、`architecture.md` 和
`g2-topic-frontier-loop.md` 为准。

## 1. 目标与边界

主线二的首要目标是尽可能完整地发现并抓取有价值页面，同时随着反馈积累减少低价值抓取。页面判断不是独立终点，而是链接判断的反馈来源。

```text
页面判断 D
    ↓ 为目标页面提供训练 Y
HTML 链接判断 D̂ / Ê1
    ↓ 决定 URL 是否进入 URL 表以及初始分数
普通 ID sweep
    ↓ 根据 URL 分数、不确定度、抓取历史和时间决定本轮是否抓取
fast-feedback
    ↓ 尽快抓取默认辅助流程选出的一个 HTML URL，取得新反馈
在线学习
```

确定边界：

- 页面标签只标页面，不标链接；页面标签暂时继续绑定 `url_id`。
- 页面判断服务于链接判断，HTML 链接判断是主线二核心。
- HTML 链接和资产引用分开处理。
- 页面直接模型、HTML 链接直接模型和 HTML 链接一跳探索模型分别训练。
- 一跳探索只统计目标页面的**直接 HTML 子页面的直接价值**，不递归使用子页面探索值。
- URL state 在现有分数字段之外只增加 nullable `one_hop_score` 保存当前 E1 估计；`NULL` 表示未知，`0` 表示当前估计或确认没有一跳价值。
- 模型可以参与 URL admission；被默认 fast-feedback 辅助流程选中的低分 URL 可以覆盖普通分数门，但仍走同一个 URL 持久化入口。
- 普通 durable scan 仍按 `get_urls.id ASC`，不建立持久优先队列。
- fast-feedback lane、ticket 和一跳 frame 都是 bounded、process-local、lossable；使用完成后立即释放，不建立持久 sample ledger。
- 主协调进程拥有唯一可变学习模型；package 子进程只通过只读 `ctx.learning` 代理请求预测。
- canonical HTTP(S) URL validity、target package `can_admit_url`、显式 blacklist/suppression 与机器学习判断保持独立。
- learning 故障不能回滚已经成功的 package operation，也不能破坏 cursor recovery。
- 原始 DOM、无限文本、完整 URL 文本、完整边事件流和自由形状 report 不进入 fast lane 或 worker 私有结果。

默认辅助流程会在**一次完整 helper 调用**中处理整批页面链接，并至多选择一个 fast-feedback URL。项目通过 SDK 注释、文档和 authoring prompt 要求 package 通常每个页面只调用一次完整 helper；fully trusted package 仍可多次调用低层接口，平台不为“整个 `process_url` 永远只有一个 fast URL”建立复杂强制状态机。

## 2. 四类判断组件

### 2.1 `PageDirectModel`

判断已抓取页面本身的直接主题价值：

```text
D(u) ∈ [0, 1]
```

页面模型以正文和结构化页面文本为主，有限 DOM 文本与 DOM 结构为辅。它只接受显式页面标签监督：

- 人工页面标签；
- LLM 页面标签；
- `abstain` 不持久化、不训练。

没有人工或 LLM 标签时，页面模型可以给链接模型提供按 trust 加权的软标签，但页面模型自己的预测不能反过来训练页面模型。

### 2.2 `HtmlLinkDirectModel`

输入来源页面中一条 HTML 链接的局部证据：

```text
X(source → target)
```

预测目标页面自身的直接价值：

```text
D̂(source → target) ≈ D(target)
```

目标页面由 fast-feedback 抓取并在 known COMMIT 后得到合法页面价值时，立即训练：

```text
HtmlLinkDirectModel(X) ← D(target)
```

### 2.3 `HtmlLinkExpansionModel`

预测目标页面的一跳探索价值：

```text
Ê1(source → target) ≈ E1(target)
```

其中 `E1(target)` 只取决于 `target` 的直接 HTML 子页面的 `D`：

```text
E1(target) = Aggregate(D(child_1), D(child_2), ...)
```

明确禁止：

```text
E1(target) 使用 E1(child)
```

因此搜索页、目录页和导航页可以出现 `D` 低而 `E1` 高，但价值不会经过多层导航递归放大。直接头与探索头共用链接特征提取和同一条 fast-feedback 运行流程，但拥有独立权重、更新、checkpoint 与 calibration。

### 2.4 `AssetScorer`

资产包括图片、音频、视频、附件、stylesheet、script、font、track 等非 HTML 导航引用。第一版使用确定性评分器，不与 HTML 链接模型混用：

```text
asset score =
    来源页面直接主题价值
  + 资产 DOM 文本/语义位置
  + 回放必要性
  - 类型、尺寸与抓取成本
```

正文图片、文章附件和回放关键 CSS/JS 可以获得较高分；导航图标、追踪像素、页脚装饰和高成本低价值媒体获得较低分。只有积累独立资产收益标签后，才评审单独资产模型。

## 3. 页面、一跳探索与 URL 总价值

### 3.1 直接价值

`D(u)` 表示 URL `u` 页面自身的主题价值与稳定内容质量。主题命中应快速饱和：明确主题名、强 alias 和多个高质量批准词在正文中出现时，不需要大量重复命中才达到高分。正文不可读、只有模板噪声或缺少可归档实质内容可以降低 D；临时网络失败、超时和限速不进入 D，也不作为页面或链接模型的负样本。

### 3.2 直接子链接贡献

页面 `u` 中指向直接子页面 `v` 的一跳贡献就是 `v` 的直接价值：

```text
C1(u → v) = D(v)
```

抓取前使用 HTML 链接直接模型预测：

```text
Ĉ1(u → v) = D̂(u → v)
```

一跳探索模型不使用 `Ê1(u→v)` 递归构造父页面探索标签。因此本设计没有路径衰减系数 `γ`，也没有多跳 credit chain。

### 3.3 高分主导、快速饱和的一跳聚合

页面一跳探索价值统计该页面所有有界 HTML 子链接，而不是把本轮抽中的一个结果直接当作整页价值：

```text
E1(u) = 1 - exp(-κ × Σ TopK(D(vi)^p))
```

规则：

- 对 canonical target URL 去重；
- 只取最高的 `K` 个贡献，避免巨型导航页靠链接数量堆分；
- `p > 1` 让高分占主导并压低大量低分链接；
- `κ` 控制一到三个高价值链接后多快饱和；
- 初始候选为 `K=8`、`p=3..4`，并把 `κ` 调到一个满分子链接约产生 `0.8`、两个约 `0.96`；
- 精确常量属于 policy，必须通过项目自己的 replay 冻结；高分主导和快速饱和属于产品语义。

### 3.4 URL 总价值

页面自身或抓取前链接目标的总价值为：

```text
V(u) = 1 - (1 - D(u)) × (1 - E1(u))
```

抓取前：

```text
V̂(source → target) =
    1 - (1 - D̂(source → target))
        × (1 - Ê1(source → target))
```

因此：

- 高价值正文页：`D` 高，立即接近饱和；
- 搜索页、目录页、导航页：`D` 可低，但多个高价值直接子页面使 `E1` 快速饱和；
- 需要连续经过两层以上低价值中间页才到主题页：不会由 exploration 递归传播高分；
- 大量低分链接不能靠数量产生高分。

### 3.5 URL 分数字段与 E1 投影

继续复用现有字段，并只增加一个 nullable E1 投影：

```text
score
topic_score
one_hop_score
uncertainty
score_version
```

模型和默认 helper 生成时按以下投影写入 `0..100`：

```text
topic_score   = round(100 × D 或 D̂)
one_hop_score = round(100 × E1 或 Ê1)，未知时为 NULL
score         = round(100 × V 或 V̂)
uncertainty   = round(100 × (1 - total_value_trust))
```

`one_hop_score` 与现有分数字段一样使用 SMALLINT，但允许 `NULL`：`NULL` 明确表示尚无 E1 估计，`0` 表示当前估计或确认的一跳价值为零。它不是 expansion gold，也不证明构成它的 child D 已经被权威观测。

新 URL 的 E1 未知时，持久 `score` 暂以 D̂ 作为 grounded lower projection，并让缺失 expansion head 降低 `total_value_trust`；ordinary admission 在写入前仍使用冷启动 optimistic bonus。只持久一个总 `uncertainty`，各 head trust 只存在于当前 prediction/ticket，不再增加 per-head trust 字段。

不为公共 SDK、数据库或所有 package 自定义写入增加复杂的新范围合同。分数字段仍是 SMALLINT；调度和学习公式读取非空值时统一：

```text
normalized_score       = clamp(score, 0, 100) / 100
normalized_one_hop     = clamp(one_hop_score, 0, 100) / 100
normalized_uncertainty = clamp(uncertainty, 0, 100) / 100
```

因此历史或 package 自定义的负值、`>100` 值不会破坏公式，也无需增加大批越界测试。

简单状态语义：

- 新 URL 插入时保存本次链接判断给出的 D、E1、V 和总不确定度；learning unavailable 或没有 E1 估计时 `one_hop_score=NULL`；
- 已存在 URL 继续遵守现有普通 submission 不覆盖状态的规则；
- URL 自身完成页面判断或一跳探索值修正后，使用现有 `score_version` CAS 同时更新相应投影，可升也可降；
- 不增加 provenance、首次 admission 原因、propensity 或模型 generation 字段；
- 不保存在线 admission audit ledger。

页面标签的 operational projection 固定为：

- `strong`：`topic_score=100`，因此 `score=100`、`uncertainty=0`；
- `weak`：`topic_score=40`；E1 非空时按公式重算 score，E1 未知时只保证 `score >= 40`，不降低旧 score；没有当前 per-head trust 时保留旧 uncertainty；
- `irrelevant`：`topic_score=0`；E1 非空时按公式重算 score，E1 未知时保留旧 score；没有当前 per-head trust 时保留旧 uncertainty；
- `abstain`：不持久化 label，不训练，也不修改 URL state。

`irrelevant` 只表示 `D=0`，不能自动等价于 suppression，因为页面仍可能具有高 `E1`。Suppression 保持独立 operator/package 行为。保存的 `topic_score/one_hop_score/score` 只是当前 operational projection；没有权威页面标签或当前合法 page observation 时，不能把这些字段反向当作训练 gold。

## 4. 每页只抓一个时如何训练一跳 exploration

单次只观察一个直接子页面，不能精确恢复该来源页面所有子链接的真实标签聚合。第一版不建立持久边表，也不把纯模型补全聚合当作 benchmark gold。

### 4.1 精确与 lower-bound expansion 样本

以下情况可以形成精确 expansion 监督：

1. 页面确认没有合格 HTML 子链接：`E1=0`。
2. 所有合格直接 HTML child 都有可信 D，因此可以精确确定最终 Top-K 和 E1。
3. 存在经过证明的未知 child 上界，足以证明已知 child 就是最终 Top-K；第一版默认不实现这种上界证明。

已观测 child 形成的 grounded lower value 如果已经进入高分饱和区，只能形成 `E1 >= lower_bound` 的高正例/删失监督，不能伪装成精确标量 E1。第一版若 FTRL head 不支持 lower-bound/censored loss，就只把它用于 gate/telemetry，不更新 expansion 标量 head。

“确认没有子链接”只对本次成功解析出的有界静态 HTML reference 集成立，不声称覆盖运行 JavaScript 后才生成的链接。

### 4.2 预测第一名被抽中后的弱纠正样本

增加一个明确的弱监督路径：

```text
页面所有直接子链接得到冻结的 direct prediction q_i
→ fast selector 选中的链接 j 同时是预测贡献第一名
→ 抓取后得到真实/高可信 D(child_j)=y_j
→ 用 y_j 替换冻结的 q_j
→ 其余链接仍使用同一兼容 model lineage 的冻结 q_i
→ 重算 E1_corrected
→ 以低 sample_weight 训练 parent expansion head
```

只有 selected row 在选择快照中是预测第一名时才允许这一弱纠正路径。原因是探索聚合高分主导，第一名被实测后对整页估计最有信息量。

建议弱标签权重：

```text
weak_weight =
    weak_expansion_scale
  × parent_feature_trust
  × child_page_value_trust
  × top_dominance
```

其中：

```text
top_dominance = q_j^p / Σ TopK(q_i^p)
```

分母为零时定义为 `0`，不产生弱 expansion update。`weak_expansion_scale` 必须明显小于 1。

这仍是带模型补全的启发式弱标签，不是独立 gold。它可以帮助在线纠正“模型预测最高链接”的方向，但：

- expansion 首版保持 shadow；
- benchmark gold 不包含这种弱标签；
- selected 不是预测第一名且没有精确监督条件时，只训练当前 direct head，不训练 parent expansion head。

### 4.3 重复页面处理

同一页面后续 sweep 再次处理时，可以重新解析当前直接子链接，并查询这些 child 的最新权威页面标签；只有权威标签或本次合法 page observation 才能把预测替换为已知 D。保存的 `topic_score` 或 `one_hop_score` 只能作为当前估计参与 scoring，不能升级为 strong training truth。仍不建立持久 edge/sample ledger。

## 5. 默认完整 discovery/admission/helper

### 5.1 一个高层默认接口

新增一个默认完整 helper，概念接口为：

```text
ctx.urls.submit_discovered_html(
    links,
    source_page_score=...
) -> DiscoverySubmissionResult
```

`DirectUrls` 在 operation graph 构造时绑定唯一 learning owner；package 不能为某次 helper call 替换 owner。也可以由 SDK
`defaults.discovery` 提供同名薄函数并调用上述 host-backed context 能力。目标是让默认 package 一次完成：

```text
解析/规范化全部 HTML links
→ target package can_admit_url
→ 读取提交前 history class
→ 通过主进程 ctx.learning 批量预测
→ 普通 learning admission
→ 固定 fast selector 至多选一个
→ final_admitted = normal_admitted OR selected_for_fast_feedback
→ 所有 final_admitted 候选调用同一个 DirectUrls 持久化实现
→ 暂存 selected fast item 到 private operation result
```

低分但被选为 fast-feedback 的新 URL 不使用第二套插入代码；它只是把 `final_admitted` 从 false 变为 true，随后与普通高分 URL 一起走同一个 `_persist()`、同一个 identity/target package admission、同一个 transaction 和同一个 `UrlSubmissionResult`。

### 5.2 固定 selector 语义

候选使用提交前历史分类：

1. `EXISTING_UNFETCHED`：URL 已存在但尚无成功处理；
2. `NEW`：helper 调用前没有该持久 URL identity；
3. `EXISTING_FETCHED`：URL 已经成功处理。

默认 helper 对全部已经通过 canonical validity 和 target package admission 的 HTML 候选固定执行：

```text
先做一次 uniform exploration 概率判定
→ 命中：全部候选等概率，有界 uniform reservoir sampling，k=1
→ 未命中：只选择最高非空历史类别
→ 类内全部候选等概率，有界 uniform reservoir sampling，k=1
```

非探索分支的类别顺序固定为：

```text
EXISTING_UNFETCHED > NEW > EXISTING_FETCHED
```

只要存在合格候选且 fast lane 可以接收，本次 helper 就会选出一个；`uniform_exploration_probability=0` 只关闭跨类别均匀探索，不关闭按历史类别选择的 fast-feedback。探索概率的精确值由 validation replay 冻结。

资产不进入该 selector。

### 5.3 不建立跨调用强制状态机

默认 helper 每次调用至多选择一个。文档、注释和 authoring prompt 简短说明：

> 对一个页面，优先把全部发现链接一次性交给完整 helper；不要拆成多次调用，否则每次调用都可能各自选择一个 fast-feedback URL。

fully trusted package 可以多次调用 helper 或直接使用低层 `submit_many()`。平台不为此增加 operation-global collector、跨调用强制计数或复杂违规检测；资源安全仍由 lane capacity、frame 字节上限和 worker result 上限保障。

## 6. 主进程唯一学习单例

### 6.1 Owner

唯一可变模型实例位于 coordinator 主进程：

```text
CoordinatorLearningRuntime
  page_direct ensemble
  html_link_direct ensemble
  html_link_expansion ensemble
  calibration
  update lock
  checkpoint writer
```

它是进程内 singleton，由 composition root 构造并注入，不使用可被多个进程分别 import 的模块级“伪单例”。

### 6.2 Package 只读代理

每个 disposable package worker 获得：

```text
ctx.learning
```

只提供有界只读方法：

```text
predict_page(features)
predict_links_batch(feature_vectors)
status/lineage snapshot
```

不向 package 暴露：

```text
record/update/save/reset/checkpoint writer
```

预测必须优先使用 batch RPC，避免每条链接一次跨进程调用。父进程等待 worker 最终 result 时同时服务 operation-local learning RPC；推荐为每个 worker 增加一个 bounded socketpair，并在 coordinator 侧 multiplex RPC、最终 result、timeout 和 process reap。

### 6.3 更新与 checkpoint

所有模型更新只在：

```text
target operation completed
AND root transaction known COMMIT
AND host-private receipt 中带 trust 的 page/discovery facts 与 ticket/frame 合法
```

之后由 coordinator singleton 串行执行。只有该 singleton 写 checkpoint，避免多 worker 覆盖。package operation 保存请求时返回的模型 lineage、feature schema、calibration contract 和冻结预测；弱 expansion frame 可以使用同一兼容 lineage 内的有限陈旧冻结预测，不要求结算时的逐 update counter 与请求时完全相等。lineage/schema 不兼容时丢弃 frame。

public `ProcessUrlResult.page_reward` 不独自构成训练 authority。默认 worker 另产生严格有界、host-private receipt：带显式
authority/trust 的 `PageRewardObservation`、call-local selected discoveries、bounded child summaries 与 completeness marker。
deferred/rollback/COMMIT unknown 不发布这些事实；partial/overflow summary fail closed 为 no update，不能冒充 exact gold。

learning IPC/模型不可用时：

- prediction 返回 unavailable/trust=0；
- 默认 helper 使用高召回冷启动 fallback；
- 不把模型故障解释为低价值；
- 不产生需要模型反馈的训练 ticket；
- package operation 和 URL transaction 仍可完成。

## 7. 一跳 fast-feedback frame 与释放

假设：

```text
A --X_AB--> B --X_BC--> C
```

### 7.1 处理 B

1. 得到 `D(B)`，known COMMIT 后训练 `X_AB → D(B)`。
2. 默认 helper 提取 B 的直接 HTML 子链接并生成冻结 direct predictions。
3. 若可以直接形成精确 `E1(B)`，训练 `X_AB → E1(B)`，立即释放 `X_AB`。
4. 否则默认 selector 最多选一个 C。
5. 创建 ticket，保存当前边 `X_BC` 和一个只用于 B 的 parent frame。

### 7.2 处理 C

1. 得到 `D(C)`，known COMMIT 后训练 `X_BC → D(C)`。
2. 用 `D(C)`替换 parent frame 中 B→C 的冻结预测。
3. 若满足精确监督条件，或 C 是预测第一名而满足弱纠正条件，训练 `X_AB → E1(B)`。
4. 无论是否产生 expansion update，立即释放 `X_AB` 和 B 的 parent frame。
5. C 可以作为新的来源页面独立运行一次默认 helper，创建一个新的 C→child 一跳任务；旧的 A/B ancestor 不继续携带。

因此运行可以连续发现下一页，但每个 exploration 训练任务只跨一层直接子页面。没有任意长 ancestor chain、路径衰减、ancestor duplicate ring 或 Bloom filter。

### 7.3 Ticket/frame

```text
FastFeedbackTicket
  url_id
  attempt_id
  current_features
  served_direct_prediction
  served_direct_trust
  model_lineage
  feature_schema_version
  parent_frame?

ParentFrame
  parent_features
  frozen_top_predictions
  selected_index
  selected_was_prediction_top1
  top_dominance
  parent_feature_trust
  model_lineage
  feature_schema_version
```

不保存原始 HTML、原始 DOM、完整 URL 文本或祖先链。

所有权：

```text
push 成功        → lane 所有
after pop        → shared in-flight selection 所有
known commit 后  → learning settlement 所有
训练/丢弃结束    → finally 释放 ticket/frame
restart          → 全部易失状态丢失，只损失训练机会
```

completed、skipped、deferred、operation failure、timeout、route cancellation、COMMIT unknown、recovery exclusion、queue full、shutdown 和 rollover barrier 都必须有释放测试。

## 8. 页面标签、LLM 与纠正

主线二只标页面。统一接口：

```text
PageLabelProvider.label(PageLabelRequest) -> PageLabelDecision
```

决定包含：

```text
label = strong | weak | irrelevant | abstain
confidence
source = human | llm
provider/model
prompt_version
reason_codes
evidence
```

人工界面和 LLM worker 走同一个 `TopicReviewService.record_page_label` 写入路径。基础目标：

```text
strong      → 1.0
weak        → 0.4
irrelevant  → 0.0
abstain     → 不持久化、不训练
```

标签权威顺序固定为：human 永远高于 LLM；同一权威级别内按 `created_at, id` 最新者生效。后写入的 LLM 不能覆盖已有人工判断。`abstain` 只是 provider/UI 本次不判断的返回值，不建立 label row，因此同一 URL 以后仍可能再次进入审核候选。

页面标签继续只绑定 `url_id`，不增加 capture/content digest 绑定。review 写请求携带本次展示的 capture ID 作为瞬时乐观锁；若当前 complete capture 已变化则要求重新 review，capture ID 不写入 label identity。页面训练特征必须来自标签写入前当次可用的页面文本/DOM FeatureVector，并与 label row 一起形成 immutable X；不能从被标签回写修改后的 `GetUrlState.score/topic_score/one_hop_score/uncertainty` 重新构造 X。没有足够页面证据时 provider 必须 abstain；abstain 不读取 capture、不写行。当前 training export 中“先写 100/100/0，再把这些状态值当特征导出”的路径必须删除。

历史查询同时返回该 URL 的当前有界 review snapshot，使已经退出默认 queue 的页面仍能 append correction；snapshot 仍携带瞬时 capture ID，409 后客户端必须重新读取，不能继续用旧 evidence。blind mode 隐藏关键词、规则理由和模型/投影提示。LLM batch 对 abstain 或无证据页面不写占位行，并用与 queue 相同的 opaque cursor 显式继续后续候选，避免头部候选永久阻挡。

页面模型可以从每个 URL 按上述优先级解析出的最新权威标签重建。link direct/expansion 不保存可重放训练样本，也不承诺对历史 correction 精确撤销旧梯度；不为此增加表、自动反训练或复杂 UI 承诺。必要时 operator 只能在 coordinator 停止后的离线维护流程中显式重置 link heads，从新反馈重新学习；第一版不提供在线 UI reset。

## 9. 文本、关键词与 DOM 特征

### 9.1 文本优先级

HTML 链接模型特征优先级：

1. anchor 文本；
2. anchor 左右上下文；
3. 所在容器、标题、列表项等 DOM 文本；
4. 有界 DOM region/path/position/count；
5. 来源页面直接主题分，只作为弱上下文。

来源页主题分不能成为 HTML 链接模型主导特征，否则搜索页和目录页会被系统性压低。

资产评分优先级不同：来源页主题分、资产语义角色和类型较重要，alt/caption/邻近文本和 DOM 次之，并加入成本与回放必要性。

### 9.2 固定 tokenizer、动态关键词

不引入在线动态 tokenizer。保留固定、版本化 Unicode 层：

- NFKC；
- casefold；
- UAX #29 grapheme cluster；
- 固定 word/phrase 边界；
- 中日韩等无空格文字的 grapheme n-gram。

模型文本特征采用开放词表 feature hashing，不需要 learned vocabulary。关键词匹配作为高精度规则通道：

- canonical name、aliases、transliterations；
- approved terms；
- negative terms。

关键词集合可以动态增加，但 tokenizer 与 feature schema 不动态变化：

```text
页面语料与标签
→ term_mining 产生 TopicTermCandidate
→ 人工或 LLM approve/reject/abstain
→ 新 approved term 进入下一版 immutable matcher snapshot
→ 原子替换 runtime matcher
```

## 10. 模型与可信度

每个可训练 head 默认使用 3 个同构 FTRL 成员和 online bootstrap。异构 challenger 只在 shadow benchmark 中比较，不直接用异构分歧表示可信度。

预测返回至少：

```text
mean expected value
member disagreement
feature/channel coverage
evidence count
prequential MAE/accuracy
calibration reliability
model lineage / served update counter
```

综合可信度：

```text
trust =
    global_readiness
  × local_feature_support
  × calibration_reliability
  × ensemble_agreement
```

FTRL 更新支持 `sample_weight`：

- 人工标签：最高；
- 经抽检的高可信 LLM 标签：较高；
- 页面模型给 link direct 的软标签：乘页面模型 trust；
- 精确 expansion：按标签完整度/trust；lower-bound 不冒充精确标量标签；
- 预测第一名纠正产生的弱 expansion：再乘 `weak_expansion_scale × top_dominance`。

## 11. URL admission

### 11.1 顺序

默认完整 helper 的顺序：

```text
canonical HTTP(S) validity
→ target package can_admit_url
→ main singleton batch prediction
→ ordinary learning admission
→ fixed fast selector
→ final_admitted = ordinary OR selected_for_fast_feedback
→ one shared DirectUrls persistence path
```

模型不替代 target package admission。显式 blacklist/suppression 仍独立生效。

### 11.2 普通 learning admission

使用乐观分数：

```text
optimistic_value =
    predicted_total_value
  + exploration_bonus × (1 - trust)
```

`predicted_total_value`、bonus 和 admission threshold/floor 统一使用归一化 `0..1`；相加后先 clamp 到 `[0,1]` 再比较，不把 `0..1` prediction 与 `0..100` policy 常量混用。

策略：

```text
>= admit_threshold     → ordinary admitted
<  admit_floor         → 每次观察保留低但非零概率
中间区间               → 线性概率
```

这里的低概率是**本次发现观察的 admission 概率**，不是未入表 URL 的长期保证。某次观察中未被 ordinary admission 或 fast override 选中的 URL 不会留下持久 identity，也可能不再被观察到，因此冷模型的 bonus/概率必须保守偏高。

### 11.3 Fast override

默认 selector 可以从 target-package-admitted 的全部 HTML 候选中选择，包括普通 learning admission 未通过的候选。被选中的新 URL 与普通高分 URL 一起进入相同 `submit_many/_persist` 代码；被选中的 existing URL 使用现有 URL ID 进入 fast lane。

不增加：

- `url_admission_audits`；
- 首次 admission 原因；
- propensity；
- admission model generation 持久字段；
- 在线 false-negative replay。

Admission 质量只通过项目拥有的 validation replay、预冻结门槛的 sealed test replay 和运行聚合指标验证，不宣称可完整重建每次历史 decision。

## 12. 普通 ID sweep 的动态软门

URL 已进入表后，普通 frontier 仍按 ID 升序扫描。调度读取现有 SMALLINT 分数并在公式边界 clamp：

```text
v = clamp(score, 0, 100) / 100
u = clamp(uncertainty, 0, 100) / 100
```

关注度：

```text
interest = ε + (1 - ε) × [v + η × u × (1 - v)]
```

有效重访间隔：

```text
effective_interval =
    base_interval
  × (1 + processing_completed_count)^α
```

第一版不对网络失败、超时、限速或 `processing_consecutive_failures` 增加 urgency backoff，也不把它们当作低价值证据。运行安全继续由现有限速、一次 operation deadline、明确 deferred 和显式 suppression/blacklist 负责；失败事实仍可观测，但不进入该软门公式。

已处理 URL：

```text
effective_last_attempt_at = max(last_processing_attempted_at, last_fetch_attempted_at)
age = max(0, sweep_started_at - effective_last_attempt_at)
urgency = urgency_scale × interest × age / effective_interval
```

`last_processing_attempted_at IS NULL` 的从未处理 URL 直接赋予：

```text
urgency = URGENCY_MAX
```

这样所有已经进入 URL 表且未被 hard exclusion 的新 URL 在有限阈值下都有第一次抓取机会，不需要增加 `first_seen_at`。

最终：

```text
fetch_urgency = clamp_fixed_point(urgency, 0, URGENCY_MAX)

fetch_urgency >= threshold_round
    → 本轮加入普通 process-local queue
否则
    → 本轮软跳过；不写 attempt、不 suppress，下个 sweep 重新计算
```

软跳过仍推进 scan/safe cursor，不建立持久 next-run、priority queue、claim 或 outcome row。

`GetUrlState` 新增 `processing_completed_count`，只在 `ProcessUrlResult.completed` known COMMIT 后递增；skipped、deferred 和失败不递增。

## 13. Sweep 阈值、fixed tail 与重启

目标 singleton：

```text
sweep_state
  id = 1
  cursor
  sweep_started_at
  fixed_tail
  threshold_round
  urgency_policy_version
```

### 13.1 轮次开始

- 第一个 sweep 开始时读取当前最大 URL ID 作为 `fixed_tail`。
- `cursor=0`、`sweep_started_at`、`fixed_tail`、`threshold_round` 和 `urgency_policy_version` 同事务写入。
- 一个 sweep 内阈值、fixed tail 和 policy version 冻结。
- 新插入 URL 超过 fixed tail，下一轮再进入普通 scan；fast lane 仍可提前抓取其中一个。

### 13.2 重启

- 同一 policy version 重启时复用持久 cursor/start/fixed-tail/threshold。
- 不重新读取最新 max ID 扩大当前 round。
- `urgency_policy_version` 是全部 urgency/threshold 参数的稳定 digest；参数只在下一次正常 rollover 生效，任何参数变化都必须产生新 digest。
- 若当前程序不支持持久 `urgency_policy_version`，明确开始一个新 round，而不是静默用新公式继续旧 round。
- recovered round 的 considered/selected 统计不完整，因此其下一次 rollover 保持一次 `threshold_next=threshold_round`。

### 13.3 自适应阈值

一轮内记录普通 lane：

```text
considered_count
selected_count
```

比例目标：

```text
target = ceil(considered_count × target_fraction)
```

该 target 只用于调节下一轮 threshold，不是每轮抓取预算或硬上限。系统不提供 `max_urls_per_round`；一个 round 的实际 selected count 可以超过 target，并只受 fixed tail、hard eligibility、threshold 和运行并发/内存边界约束。

更新采用 deadband 和单轮变化上限：

```text
ratio = (selected_count + 1) / (target + 1)

if ratio within [1-deadband, 1+deadband]:
    threshold_next = threshold_round
else:
    factor = clamp(ratio^adapt_rate, min_change_factor, max_change_factor)
    threshold_next = clamp(
        round(threshold_round × factor),
        threshold_min,
        URGENCY_MAX,
    )
```

`adapt_rate < 1` 只表示限制响应速度，不宣称对任意非平稳 workload 数学收敛，也不宣称 selected count 有硬上界。验收通过 replay 和 property tests 证明：threshold 有界、方向正确、单轮变化受限、不会进入 urgency 不可达区间。

## 14. 事务与失败语义

训练只发生在：

```text
fast selection 保留合法 ticket/frame
AND target result == completed
AND page/aggregate Y 合法
AND target root transaction known COMMIT
AND model lineage/feature schema 兼容
```

以下不训练为负样本：

- skipped、deferred；
- fetch/process failure；
- challenge、非 HTML、解析失败；
- root rollback 或 COMMIT unknown；
- ticket/frame 丢失；
- 页面标签 abstain；
- expansion 条件不足；
- model/checkpoint unavailable。

learning unavailable：

- 停止需要模型的 fast training；
- 默认 helper 使用冷启动高召回 fallback；
- ordinary sweep 继续依据现有分数、history 和持久 threshold 运行；
- checkpoint 保存失败只使 learning degraded，不回滚已完成 operation。

## 15. Operator/UI 与观测

主线二审核界面只提供页面主题审核：

- 页面 URL、可读文本和有界页面证据；
- 规则分、PageDirectModel 预测和 trust；
- `strong/weak/irrelevant/abstain`；
- 人工/LLM来源和历史 correction；
- blind labeling 模式。

第一版 API/UI 不建立访问 coordinator 进程内 singleton 的实时控制面，也不提供在线 link-head reset。UI 只显示可从数据库或完整 checkpoint manifest 稳定读取的摘要：

- policy 的 disabled/shadow/training/admission/active/expansion_active；
- 每个 head 最近成功 checkpoint 的 update count、feature schema、lineage/generation；
- checkpoint manifest 中的 calibration contract；
- `SweepState` 的 cursor、fixed tail、threshold、policy version、start 与可计算 completion。

ordinary considered/selected、admission/feedback count、RPC latency/failure、fast lane live size、frame release 和尚未 checkpoint 的
update count 没有独立 durable receipt，必须显示 unavailable或只进入coordinator有界日志/metrics sink，不冒充API可实时查询状态。

不记录无限文本、原始 DOM、完整每边事件流、propensity ledger 或通用 sample ledger。

## 16. 验证与上线顺序

### 16.1 已实现的证据与 sealed authority 机制

本节的 authority 是**应用层内容绑定机制**，不是文件系统保密边界。在受信代码未被绕过，且 registry/authority 文件未被同权限
principal 篡改的前提下，当前机制只证明 prepare claim、registry/authority 建立之后的 manifest、receipt、split/partition、
fixed input/gold、output 与 final receipt 是同一组已承诺内容，并且受信 evaluator 只在完成这些校验后打开 gold。

这不能证明 authority 建立前的 unseen-label：当前 fixed `frozen-test` 与 `gold` 文件对运行同一代码的 OS identity 可读且
可替换。已提交的可信 registry/authority 保持不变时，事后替换会被摘要/逐字节校验拒绝；但同一 principal 可以在
`prepare-sealed` 前读取或替换它们，再建立一组内部一致的 authority。`O_NOFOLLOW`、`O_EXCL`、digest 和 single-use claim
都无法单独证明“从未预览标签”，也不能阻止拥有同一文件系统权限的 principal 破坏 authority 自身。

因此，真实 sealed replay 的 `frozen-test`/gold 必须由独立 external authority 持有：使用与 runner 不同的 OS principal、
外部不可篡改 sealed service，或加密保管数据且只在 durable output/final receipt 后释放解密能力的独立 key authority。
单纯的签名 key 不能证明未预览。evaluator 还必须验证身份、内容承诺、解密授权和 reveal 时序。取得这类外部证据前，
本节只能声称 content binding 与 trusted-code gold-blind mechanism，不能声称已完成真实盲测。

离线 F0 authority 只有两个完整入口：

- `freeze_learning_frontier_inputs(...)` 只接受 manifest/gate/config/policy/receipt 路径，先验证 config、policy 和代码摘要，再严格
  读取 train、validation、frozen-test 各一次，
  验证 raw schema、split identity、window 与 leakage groups，再以 `O_EXCL + 0600 + file/dir fsync` 烧录 receipt；短写或
  fsync 失败后该路径也不能复用。
- `build_f0_report(...)` 内部重跑 producer，只读取 train/validation；它不对 frozen-test 做 stat/open/read。吞吐来自固定
  run spec 的同进程 wall-clock 计时，caller 不能注入 elapsed time、metric DTO、bootstrap strata 或 pass/fail。
- path-only F0 authority decoder 从六个固定路径重新加载 receipt/config/policy/train/validation、重建 producer/workload/gate
  census 并执行 fresh fixed-workload timing；它成功返回前不会 stat/open/read frozen-test。

最终 rollout 使用另一条单次 authority 链：

```text
fixed manifest/receipt/F0/policy/config/run-profile/environment preflight
  → O_EXCL + 0600 + file/dir fsync prepare claim
  → first frozen-test open → deterministic partition → byte-exact fixed input/gold check
  → write-once single-challenge registry bound to the prepare-claim digest
  → claim
  → composition-owned trusted-code gold-blind execution
  → durable output envelope
  → durable final receipt
  → evaluator verification
  → reveal authority-indexed gold
  → derive 52 metric families + 20 assertions
  → write-once Gate A–E dossier
```

`prepare-sealed`、`run-sealed` 和 `evaluate-rollout` 使用仓库固定绝对 authority/artifact 路径；run/evaluate 不接受
registry、runner、plugin、input、output 或 gold 替换参数。runner 必须是 composition 私有 factory 签发的 final capability；
当前没有 production harness 时，`run-sealed` 在 claim 前返回 `sealed_runner_unavailable`，不会消费 challenge 或伪造 evidence。

runtime trace 只接受预冻结 census 中的 typed primitive facts：paired insertion/dispatch、COMMIT 三态、training/admission、
完整 sweep scenario/horizon/CAS、queue/resource、RPC、DB typed projection 与一跳 frame terminal matrix。它不接受 generic
metric、assertion、caller pass/fail、URL/text/DOM/SQL/binds 或 gold bytes；event/byte overflow、缺失、重复、额外 case、scenario
漂移都会永久 poison/fail closed。DB byte 指标明确只表示 application-visible typed projection bytes，不冒充 wire bytes。

rollout evaluator 只从已验证的 `SealedEvaluationInput` join、typed trace 和 code-bound conformance 推导 evidence。52 个 metric
family、20 个 assertion、A–E gate census、page slice、样本量、有限置信区间必须完整且唯一；missing/undefined/单类 AUPRC、
不完整 one-hop denominator 或缺少 terminal path 都不能形成通过 dossier。持久 dossier 的原始字节只在 bounded stable read、
strict canonical JSON 校验后，与从完整 sealed authority 链 fresh 重建的 evaluator result 逐字节相同时才可复核；raw metric、
assertion 或 pass 字段不能自行取得 evaluator authority。

这些实现只建立可信测量机制。当前没有真实冻结数据、预冻结数值门、composition-owned production harness 或一次真实 sealed
replay，所以 F0 与 Gate A–E 仍是未评估、未通过。

### 16.2 已取得的 PostgreSQL 机制证据

本机 `5432` 端口的 PostgreSQL 18.6 已通过隔离临时 database/role 的实测。SQLAlchemy 测试路径使用
`postgresql+psycopg://` DSN，直接 psycopg/bootstrap 路径使用 `postgresql://` DSN，并显式指定临时 owner role；
这些资源仅用于测试，不代表 production 数据库。各命令集合存在覆盖重叠，结果不能相加：

| 命令类别 | 结果 |
|---|---:|
| fresh migration/schema/status integration | 21 passed |
| schema readiness integration | 2 passed |
| DB + PostgreSQL execution-gate integration 回归 | 70 passed |
| adaptive frontier + learning + matcher PG 组合 | 13 passed（frontier 7 + transaction proof 4 + matcher 2） |

真实 PG 组合覆盖：

- known-COMMIT 后 persisted discovery feedback 与 completed fact 生效；
- root rollback 同时撤销 shared persist、取消 reservation，且不产生学习更新；
- 数据库实际 COMMIT 后模拟 ACK 丢失，以 COMMIT-unknown readback 恢复 durable success，但不发布 provisional learning feedback；
- multi-session/thread 乱序完成只允许 contiguous safe-prefix 推进 cursor；
- fixed-tail rollover、policy version、全部 round facts 的 CAS/readback，以及 stale writer fail-closed。
- matcher generation 的 durable 发布、跨 session 可见性与原子 snapshot 切换。

这关闭的是 schema 与事务/并发机制证据，不是模型效果或 rollout 证据。production policy 仍为 `mode: disabled`；
真实数据 F0 与 Gate A–E 仍保持未评估、未通过。

独立的 G2 benchmark authority unit suite 当前为 `253 passed`；它验证 authority 机制回归，不构成真实 F0、sealed replay
或 rollout gate 证据。

### 16.3 尚未完成的 activation 验证

核心可行性验证必须前置：

1. 当前 pure-ID、关键词规则和 direct-link baseline；
2. 页面标签/页面模型可行性；
3. 一跳 expansion 的精确监督、lower-bound 监督各自覆盖率；
4. “预测第一名纠正”弱标签是否改善 shadow 指标；
5. URL admission 在 validation replay 上的高价值召回；
6. urgency/threshold 的离线 round replay。

随后按模式开放：

1. `disabled`：现有行为；
2. `shadow`：生成特征和预测，不改变 admission/sweep，不训练；
3. `training`：direct 和合格 one-hop expansion known-COMMIT 更新，决策仍 shadow；
4. `admission`：默认 helper 的模型 admission/fast override 生效，ordinary sweep 仍保守；
5. `active`：自适应 ID-sweep 软门启用；
6. `expansion-active`：一跳探索头通过预先冻结门槛的 single sealed test replay 后参与总价值。

弱 expansion 样本永远不进入 benchmark gold。每一步都必须能退回前一模式；退回不需要迁移 URL identity、cursor 或 package facts。
真实 sealed replay 还必须先安装上述独立 OS principal、sealed service 或解密 key authority；应用层的内容绑定不能替代该前置条件。

## 17. 已固定与仍需评测

已固定：

- 页面判断与链接判断分开，页面服务于链接；
- D 同时表示主题价值与稳定内容质量，但不吸收临时网络失败、超时或限速；
- 页面标签只标页面并继续绑定 URL；
- HTML 与资产分开；
- 文本为主，DOM 文本/结构为辅；
- 页面直接头、HTML direct、HTML 一跳 expansion 和资产规则器；
- exploration 只看直接子页面 D，不递归、不使用 γ；
- 默认完整 helper 每次至多一个 fast URL，但不强制整个 custom `process_url` 全局只有一个；
- fast selector 先以 policy 概率在全部候选中均匀探索；未命中时按 `EXISTING_UNFETCHED > NEW > EXISTING_FETCHED`，并在选定类内均匀抽样；
- 低分 fast-selected URL 与普通高分 URL 共用唯一入表代码；
- 主进程唯一可变模型 singleton，package 通过只读 `ctx.learning` IPC；
- ticket 只保留当前 edge 和一个一跳 parent frame，使用后立即释放；
- URL 增加 nullable `one_hop_score` 保存当前 E1 估计；`NULL` 与 `0` 分离；除此之外不增加 admission provenance/audit 字段；
- 调度公式读取时 clamp 0..100，不修改所有 SMALLINT 写入合同；
- 不建立 durable link sample/audit ledger；
- human 永远高于 LLM、同级最新生效；abstain 不持久化；link correction 不精确撤销旧梯度，必要时只做离线 link-head reset；
- threshold、fixed tail 和 urgency policy version 随 sweep 持久化；
- PostgreSQL 18.6 临时环境已证明 fresh schema/readiness、known-COMMIT/rollback/ACK-loss settlement、cursor safe-prefix、
  fixed-tail rollover 和全 round-fact CAS/stale-writer 边界；该证明不改变 production disabled；
- 没有每轮 URL 数量预算；失败事实不进入 urgency backoff；
- 第一版 API/UI 只显示 durable checkpoint/sweep 摘要，不查询 live singleton、不提供在线 reset；
- 3-member 同构 FTRL online bagging 用于可信度，异构模型只作 challenger；
- 固定 tokenizer/feature schema，动态批准关键词。

需要项目数据冻结的 policy 常量：

- `K`、`p`、`κ`；
- lower-bound expansion 高分饱和门及是否在未来引入 censored loss；
- weak expansion scale、最低权重和 top-dominance 门；
- admission threshold/floor 与普通 admission 探索概率；
- fast lane capacity、uniform exploration 概率和 burst；
- ensemble member 数是否从 3 增到 5；
- urgency 的 `ε/η/α/base_interval`；
- round target fraction、deadband、阈值变化上下限和 adapt rate；
- 人工、LLM和页面软标签的 sample weight。
