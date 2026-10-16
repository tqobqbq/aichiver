# 主线二：页面价值、链接价值与自适应 Frontier 设计

> 状态：**主要机制、公共 fast 路径与独立 fetch failure 结算已实施；真实数据、F0、sealed replay 和 Gate A–E 仍未评估。**
> 当前 policy 为 `mode: disabled`，不加载模型或训练。已确认所有模式共用 ID scan + fast feedback 抓取路径；
> fast 选择和前插不依赖训练或预测可用性；训练证据单独保留，见第 5.1 节。
> Runtime 与事务以[Package Runtime 合同](site-ai-package-runtime-contract.md)及
> [Runtime 重构方案](2026-09-03-site-ai-runtime-refactor-decisions-and-execution-plan.md)为准。
> 实施顺序见[Learning 执行方案](learning-link-value-and-adaptive-frontier-execution-plan.md)，验证记录见
> [当前状态与债务](current-state-and-architecture-debt.md)。历史 PostgreSQL 或 benchmark 测试不代表本轮工作树或 rollout 已通过。
> 严格 Hash 禁令保持不变：feature/schema/model/checkpoint/sweep 与 G2 benchmark 已改用可逆原值、结构化合同、已有 ID
> 和原始字节副本。term mining 已替换旧窗口与摘要，采用无页面历史的词级滑动统计；参数决定与历史测量见挖词文档。
> 第 16 节不为其他摘要用途授权。

本文保留页面、链接价值和 adaptive sweep 的算法与数据评估门，运行时采用唯一 AppResources、共享 PackageRuntime 与
单 frontier deque。机制存在不证明模型效果、校准、吞吐、成本或 rollout gate 已通过。真实 sealed replay 的独立权限主体、
标签 reveal 时序与 production-owned harness 仍需另行建立；trusted-code 数据流检查不能证明同一 OS identity 从未预览 gold。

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
    ↓ 尽快抓取默认辅助流程选出的一个 HTML URL，取得页面结果
训练开启时消费 X/Y，训练关闭时继续使用同一 fast 抓取路径
```

确定边界：

- 页面标签只标页面，不标链接；页面标签暂时继续绑定 `url_id`。
- 页面判断服务于链接判断，HTML 链接判断是主线二核心。
- HTML 链接和资产引用分开处理。
- 页面直接模型、HTML 链接直接模型和 HTML 链接一跳探索模型分别训练。
- 一跳探索只统计目标页面的**直接 HTML 子页面的直接价值**，不递归使用子页面探索值。
- URL state 在现有分数字段之外只增加 nullable `one_hop_score` 保存当前 E1 估计；`NULL` 表示未知，`0` 表示当前估计或确认没有一跳价值。
- 所有模式（包括 disabled/shadow）共用 fast 选择和主队列前插，不按是否训练再开关 fast。
- 模型可以参与 URL admission；被默认 fast-feedback 辅助流程选中的低分 URL 可以覆盖普通分数门，但仍走同一个 URL 持久化入口。
- 普通 durable scan 仍按 `get_urls.id ASC`，不建立持久优先队列。
- Frontier 只有一个 process-local deque：ID 扫描右入，fast 左入，统一左出；queued/in-flight URL 互斥。
- Ticket 与一跳 frame 只保存有界单条学习证据，使用后释放、重启可丢失；不建立独立 fast lane、容量/lease 或持久 sample ledger。
- Parent 拥有唯一可变学习模型；package Cell 通过只读 SDK `learning` 模块，经该 Cell 的长期连接请求预测。
- canonical HTTP(S) URL validity、target package `can_admit_url`、显式 blacklist/suppression 与机器学习判断保持独立。
- learning 故障不能回滚已经成功的 package operation，也不能破坏 cursor recovery。
- 学习证据不保存原始 DOM、无限文本、完整 URL 文本或完整边事件流；特征保留有界、可逆的原值表示。
- Queue 与 Cell 缓存不承诺总内存硬上限；每条证据边界与 `cell_target` 的空闲回收软目标不能冒充 RSS 保证。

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

训练已开启且目标页面由 fast-feedback 抓取、在 known COMMIT 后得到合法页面价值时，立即训练：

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

默认完整 helper 的接口为：

```text
urls.submit_discovered_html(
    links,
) -> DiscoverySubmissionResult
```

`DirectUrls` 在本次调用的 context 构造时绑定宿主 learning 与跨 package admission，SDK `learning` 只读请求
使用唯一 learning owner。SDK 的 `defaults.discovery` 调用同一能力，让默认 package 一次完成：

```text
解析/规范化全部 HTML links
→ target package can_admit_url
→ 读取提交前 history class
→ 模式允许预测时，由宿主唯一 learning owner 批量预测
→ 模式允许模型准入时执行普通 learning admission，否则沿用 target admission
→ 独立 fast 概率门，再由固定 selector 至多选一个
→ final_admitted = normal_admitted OR selected_for_fast_feedback
→ 所有 final_admitted 候选调用同一个 DirectUrls 持久化实现
→ 在本次 context 暂存 fast 选择，package known COMMIT 后由宿主发布并前插主队列
→ 训练开启时另保留配对证据，目标 completed 且 known COMMIT 后才消费 X/Y
```

低分但被选为 fast-feedback 的新 URL 不使用第二套插入代码；它只是把 `final_admitted` 从 false 变为 true，随后与普通高分 URL 一起走同一个 `_persist_results()`、同一个 identity/target package admission、同一个 transaction 和同一个 `UrlSubmissionResult`。

2026-10-04 已确认：fast feedback 是所有模式共同使用的抓取路径，包括关闭 Learning 或训练时，不增加训练开关判断来停用 fast。
训练需要链接出现时的特征 X，以及抓到目标页面后才得到的结果 Y；尽快抓到页面可以及时用 X/Y 更新模型并释放 X，
避免链接特征长期留在内存。训练关闭时仍照常 fast 抓取，但不产生模型更新。

`DirectUrls` 独立暂存 fast URL ID，`CoordinatorLearningRuntime` 在 known COMMIT 后通过同一队列入口前插。
训练开关、预测可用性与预测合同只约束附加的学习证据，不再约束 fast 选择或抓取。

### 5.2 固定 selector 语义

候选使用提交前历史分类：

1. `EXISTING_UNFETCHED`：URL 已存在但尚无成功处理；
2. `NEW`：helper 调用前没有该持久 URL identity；
3. `EXISTING_FETCHED`：URL 已经成功处理。

默认 helper 对全部已经通过 canonical validity 和 target package admission 的 HTML 候选固定执行：

```text
先以 fast_feedback_probability 判定本次是否选择；未命中直接结束
→ 命中后独立判定 uniform exploration
→ 探索分支：全部候选等概率，reservoir sampling，k=1
→ 非探索分支：选择最高非空历史类别，在类内等概率抽取，k=1
```

非探索分支的类别顺序固定为：

```text
EXISTING_UNFETCHED > NEW > EXISTING_FETCHED
```

`fast_feedback_probability` 必须满足 `0 <= fast_feedback_probability < 1`，为 0 时不选择；通过此门后，有合格候选才选择一个。
`uniform_exploration_probability=0` 只关闭跨类别探索，仍保留历史优先选择。用户已确认 fast 概率初始默认值为 `0.8`；
后续实验调参和 rollout 仍需结合 validation replay 冻结。

资产不进入该 selector。

### 5.3 不建立跨调用强制状态机

默认 helper 每次调用至多选择一个。文档、注释和 authoring prompt 简短说明：

> 对一个页面，优先把全部发现链接一次性交给完整 helper；不要拆成多次调用，否则每次调用都可能各自选择一个 fast-feedback URL。

Fully trusted package 可以多次调用 helper 或直接使用低层 `submit_many()`。平台不增加 operation-global collector、
跨调用强制计数或违规检测；保留单批候选和单条 feature/frame 的数据边界，运行 deadline 与 soft Cell 回收另由 Runtime 负责。
这些边界不限制累计队列长度，也不保证总内存上限。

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

它是进程内 singleton，由唯一 AppResources 构造并注入；API、coordinator 与 package 运行环境共用该 owner。

### 6.2 Package 只读代理

常驻 package Cell 的每次调用由宿主创建新的 context；Cell 内通过 SDK 模块：

```text
site_package_sdk.learning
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

预测优先使用 batch 请求，避免每条链接一次跨进程调用。Parent 等待 Cell 返回期间，在该 Cell 的同一条长期连接上处理
预测等 SDK 请求；跨 package admission、HTTP quota 与已提交 discovery 在宿主内部直接调用，不经过 Cell 连接，
也不建立独立 learning socketpair 或另一套传输协议。
请求遵守当前 operation 剩余 deadline；Parent 是唯一可变模型 owner。

### 6.3 更新与 checkpoint

在线 link direct/expansion 更新只在：

```text
target operation completed
AND package root transaction known COMMIT
AND 带 authority/trust 的 page/discovery facts 与 ticket/frame 合法
```

之后由 coordinator singleton 串行执行。只有该 singleton 写 checkpoint，避免多 worker 覆盖。package operation 保存请求时返回的模型 lineage、feature schema、calibration contract 和冻结预测；弱 expansion frame 可以使用同一兼容 lineage 内的有限陈旧冻结预测，不要求结算时的逐 update counter 与请求时完全相等。lineage/schema 不兼容时丢弃 frame。

每个 head 只有一个 checkpoint 文件 `<learning_checkpoint_dir>/{page-direct,link-direct,link-one-hop}.json`，写临时文件、
fsync 后原子 rename 覆盖。第一行 header 记录 profile/format、family、feature schema、calibration/bootstrap contract、
超参数与 member 数，以及 lineage、bootstrap phase、sample count 和 member update counts；第二行是 member 权重与
calibration 状态。文件缺失、contract 与当前 family 不一致或状态不可用时，该 head 以新 lineage 重新开始，不影响其他
head。Link head 每 `learning_checkpoint_every_updates` 次更新及关闭时保存有变化的 head。Page head 不在线更新：启动时
先删除旧 page 文件，再从权威页面标签重建，有样本才写新文件。

Public `ProcessUrlResult.page_reward` 不独自构成训练 authority。默认 context 保存带显式 authority/trust 的
`PageRewardObservation`、本次 selected discoveries、有界 child summaries 与 completeness marker，已知 package COMMIT
后由宿主直接发布。Deferred 正常返回也提交并可发布 discovery，但不能作为 completed 成功标签；rollback 或 COMMIT unknown
不发布。Partial/overflow summary 不能冒充 exact gold。调用处之后的 processing/schedule 事务失败，不会撤销已提交 package effects。

learning IPC/模型不可用时：

- prediction 返回 unavailable/trust=0；
- 默认 helper 使用高召回冷启动 fallback；
- 不把模型故障解释为低价值；
- 不产生需要模型反馈的训练 ticket；
- fast 选择和前插仍按共同抓取路径进行，不以模型可用性作为抓取开关；
- package operation 和 URL transaction 仍可完成。

## 7. 一跳 fast-feedback frame 与释放

本节描述训练开启时附加在 fast 抓取上的学习证据；关闭训练不关闭 fast 抓取，也不保留待训练的 X/frame。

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
  current_features
  direct_prediction
  expansion_prediction
  parent_frame?

OneHopParentFrame
  parent_features
  frozen_child_values
  selected_index
  selected_was_prediction_top1
  top_dominance
  served_expansion_prediction
  exact_after_selected
  existing_exact_trust?
  grounded_child_values
```

Prediction 自身携带 lineage、feature schema 和 calibration 合同，不再用 attempt ID 或 ticket lease 管理队列。
Ticket 只保存当前边和至多一个一跳 parent frame，不保存原始 HTML/DOM、完整 URL 或 ancestor chain。

所有权随同一主队列和学习结算移动：

```text
source package known COMMIT → Parent 保存 evidence，并将 URL 左插主队列
queued/in-flight            → URL 互斥，相关 evidence 留在 Parent
target completed + COMMIT   → 检查标签和合同，再训练或丢弃
处理结束                    → 释放本次 ticket/frame
restart                     → 易失 evidence 丢失，只损失训练机会
```

重复入队、completed、skipped、deferred、异常、超时、取消、COMMIT unknown、恢复排除、shutdown 和 rollover 都必须覆盖
证据释放；不恢复 queue-full、capacity 或独立 lane 调度。单条 frame 的大小边界不代表进程总内存有界。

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

人工页面审核和 LLM batch 服务统一使用 `TopicReviewService.record_page_label` 写入路径。
serve 的 `LLMPageLabelProvider` 已通过通用 LLMAdapter 进行一次性“提示 + JSON schema → 结构化结果”调用，
沿用启动时固定的 authoring adapter/model/effort、本机 Codex auth/settings、墙钟超时与 cgroup 清理。
审核页手动触发批次并显式继续游标，不自动标注。输出通过严格 JSON、schema 和标签合同校验，provider/model 等来源由宿主填写；
无效输出或调用失败不能转换成负标签。人工接口只接收 `url_id`、`observed_capture_id`、`label`，
其 confidence、reason codes、evidence 和 provenance 由服务端构造。当前验证使用 fake adapter，真实标签质量仍须评估。基础目标：

```text
strong      → 1.0
weak        → 0.4
irrelevant  → 0.0
abstain     → 不持久化、不训练
```

标签权威顺序固定为：human 永远高于 LLM；同一权威级别内按 `created_at, id` 最新者生效。后写入的 LLM 不能覆盖已有人工判断。`abstain` 只是 provider/UI 本次不判断的返回值，不建立 label row，因此同一 URL 以后仍可能再次进入审核候选。

页面标签继续只绑定 `url_id`，不增加 capture/content digest 绑定。review 写请求携带本次展示的 capture ID 作为瞬时乐观锁；若当前 complete capture 已变化则要求重新 review，capture ID 不写入 label identity。页面训练特征必须来自标签写入前当次可用的页面文本/DOM FeatureVector，并与 label row 一起形成 immutable X；不能从被标签回写修改后的 `GetUrlState.score/topic_score/one_hop_score/uncertainty` 重新构造 X。没有足够页面证据时 provider 必须 abstain；abstain 不读取 capture、不写行。页面模型重建只读取标签对应的 immutable X 与权威 Y，不把 projection 回写后的状态重新当作训练特征。

历史查询同时返回该 URL 的当前有界 review snapshot，使已经退出默认 queue 的页面仍能 append correction；snapshot 仍携带瞬时 capture ID，409 后客户端必须重新读取，不能继续用旧 evidence。blind mode 隐藏关键词、规则理由和模型/投影提示。LLM batch 对 abstain 或无证据页面不写占位行，并用与 queue 相同的 opaque cursor 显式继续后续候选，避免头部候选永久阻挡。

页面模型可以从每个 URL 按上述优先级解析出的最新权威标签重建。link direct/expansion 不保存可重放训练样本，也不承诺对历史 correction 精确撤销旧梯度；不为此增加表、自动反训练或复杂 UI 承诺。必要时 operator 只能在 coordinator 停止后的离线维护流程中显式重置 link heads，从新反馈重新学习；第一版不提供在线 UI reset。

词级挖词仅在新建有效 GET Capture 时按当次证据累计，不保存逐页贡献。用户已确认首次晚到标签不重送旧正文，
历史标签 correction 不追溯回扣；新标签只影响后续新 Capture 的词统计。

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

当前模型特征与匹配使用固定、版本化 Unicode 层，不引入在线动态 tokenizer：

- NFKC；
- casefold；
- UAX #29 grapheme cluster；
- 固定 word/phrase 边界；
- 中日韩等无空格文字的 grapheme n-gram。

挖词的候选边界、有效字素时钟、衰减、审核及存储合同统一见
[分词与纯词统计方案](2026-09-07-term-mining-tokenization-and-streaming-statistics.md)。
固定 Unicode 原文候选与词级统计已经实现；真实短语召回、噪声和负载仍需项目语料验证。

模型文本特征采用开放词表的可逆 UTF-8 frame 编码，保留 family/channel 和有界原始 feature value，不使用 feature hashing
或 learned vocabulary。Extractor/schema/checkpoint 记录结构化合同与显式版本。关键词匹配作为高精度规则通道：

- canonical name、aliases、transliterations；
- approved terms；
- negative terms。

关键词集合可以动态增加，但 tokenizer 与 feature schema 不动态变化：

```text
新建有效 GET Capture 的当前正文与当次可用主题证据
→ term_mining 累积词级增量，更新当前 TopicTermCandidate 统计
→ 人工 approve/reject（不作决定时不提交写请求）
→ advisory 事务锁内校验完整词库并提交最新决定
→ 原子发布同一版 immutable matcher snapshot
```

serve 进程内的 runtime matcher 是词表的唯一来源：启动时由 topic profile 与已批准词构建，term 审核用同一 profile
校验并发布，不再逐次重读 profile 文件。Cell 内默认 SDK 的 page/link feature 与 term mining 都经
`learning.status_lineage` 首次读取后在当前 operation 内缓存这一快照，apex 视图共享它，下一次调用重新读取。
审核页的页面证据与标签 `X` 也由它构建，因此页面 head 训练与抓取时预测的
`X` 使用同一词表映射。profile 缺失时不产生关键词特征，term mining 不计入该正文（Capture 照常归档），
term 审核返回 503。

词项共享 **255 codepoint / 512 UTF-8 字节**上限。Matcher/page features 接受总计 **4096** 个规范化输入词项，
对完整词库匹配后，按词项字典序保留每类至多 **256** 个命中证据；截断显式置位。输入容量与输出证据边界分离，
默认 SDK 不在匹配前截掉词库后部；原有每类 96 个 keyword feature、总 vector 896 个的边界保留。

批准词的独立计数、自动发现预算与当前关联排序不等于完整名称判断，具体边界见上述挖词方案。

## 10. 模型与可信度

每个可训练 head 当前使用 3 个同构 FTRL 成员；样本 multiplicity 由显式 bootstrap phase 和循环规则确定，不依赖 Hash。
这套在线重采样机制仍需数据评估。异构 challenger 只在 shadow benchmark 中比较，不直接用异构分歧表示可信度。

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
→ 模式允许时 main singleton batch prediction
→ 模式允许时 ordinary learning admission，否则沿用 target admission
→ 所有模式共用 fixed fast selector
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

默认 selector 可以从 target-package-admitted 的全部 HTML 候选中选择，包括普通 learning admission 未通过的候选。被选中的新 URL 与普通高分 URL 一起进入相同 `_persist_results` 代码；被选中的 existing URL 使用现有 URL ID 左插同一主 deque。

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
    → 本轮从右端加入主 process-local deque
否则
    → 本轮软跳过；不写 attempt、不 suppress，下个 sweep 重新计算
```

软跳过仍推进 scan/safe cursor，不建立持久 next-run、priority queue、claim 或 outcome row。

`GetUrlState.processing_completed_count` 只在 package 返回 completed 并已 COMMIT 后，由调用处的独立短事务递增；
该事务同时结算 processing/apex 计数与自动 job 决策。Skipped、deferred 和失败不递增此 completed count。

## 13. Sweep 阈值、fixed tail 与重启

目标 singleton：

```text
sweep_state
  id = 1
  cursor
  sweep_started_at
  fixed_tail
  threshold_round
  urgency_policy_state
```

### 13.1 轮次开始

- 第一个 sweep 开始时读取当前最大 URL ID 作为 `fixed_tail`；空表时取起点哨兵，该轮立即完成。
- `cursor=-2147483649`（比最小 URL ID 小 1 的起点哨兵）、`sweep_started_at`、`fixed_tail`、`threshold_round` 和 `urgency_policy_state` 同事务写入。
- 一个 sweep 内阈值、fixed tail 和结构化 policy state 冻结。
- 新插入 URL 超过 fixed tail，下一轮再进入普通 scan；被 fast 选中时仍可左插同一 deque 提前处理。

### 13.2 重启

- 相同 policy state 重启时复用持久 cursor/start/fixed-tail/threshold。
- 不重新读取最新 max ID 扩大当前 round。
- `urgency_policy_state` 保存全部 urgency/threshold 参数的 canonical 结构化原值；参数变化按完整字段识别，不计算 digest。
  正常运行中在下一次 rollover 冻结新 state。
- 若当前运行 policy 与持久 `urgency_policy_state` 不一致，明确开始新 round，不静默用新公式继续旧 round。
- recovered round 的 considered/selected 统计不完整，因此其下一次 rollover 保持一次 `threshold_next=threshold_round`。

### 13.3 自适应阈值

一轮内只对 ID scan 记录以下统计；它们不是第二条 queue：

```text
considered_count
selected_count
```

比例目标：

```text
target = ceil(considered_count × target_fraction)
```

该 target 只用于调节下一轮 threshold，不是每轮抓取预算或硬上限。系统不提供 `max_urls_per_round`；一个 round 的实际 selected count 可以超过 target，由 fixed tail、hard eligibility 和 threshold 决定，并发另由运行配置控制；不据此承诺队列或 RSS 硬上限。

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

Live package 的正常返回先提交自己的 root transaction，包括 completed、skipped、deferred 和 render；异常回滚。
已知 COMMIT 后才发布 discovery/fast，随后调用处另用短事务结算 processing/schedule/apex/job 事实。两次提交之间崩溃
可能重复执行，不存在通用 operation ledger；调用处结算失败不能回滚 package 已提交的数据。Validation 始终 rollback，
activation 的 prepare 与发布事实同事务，详见 Runtime 合同。

标准 selected GET 的 transport failure 已确认必须独立保存：按调用前 fetch baseline 做 CAS，operation 同时异常时与
processing failure 在同一短事务结算，不能因 package 回滚丢失这次网络失败记录，也不能覆盖较新的 fetch observation。
Cell 已通过完成的响应传回确认失败，由宿主执行独立 CAS。多次 fetch 的本次成功 baseline 推进、grace 内确认失败及
未知 COMMIT 的完整边界见
[持久化决定](persistence-density-decisions.md#113-processingfetch-error-kind)。这类失败仍不构成模型负样本。

词级挖词的持久化与 Capture 要求同事务原子完成，不依赖 known-COMMIT 后的模型训练回调。
处理期间只累积临时词级增量，根事务提交前统一持久化，SAVEPOINT rollback 丢弃对应增量；
暂存不保留正文、URL 或 Capture 身份。多 Capture 真实交错、嵌套回滚、提交失败和 Session 复用已有 PostgreSQL 回归。
全局统计锁在归档写入完成后取得；已有 Artifact 直接复用，同秒 Capture ID 竞争使用非阻塞候选仲裁。
post-COMMIT 通知或最大 Capture ID 游标不提供不丢不重消费保证。

在线 link 反馈训练只发生在：

```text
fast selection 保留合法 ticket/frame
AND target result == completed
AND page/aggregate Y 合法
AND target package root transaction known COMMIT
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

- 停止需要模型的 fast training，fast 抓取本身继续；
- 默认 helper 使用冷启动高召回 fallback；
- ordinary sweep 继续依据现有分数、history 和持久 threshold 运行；
- checkpoint 保存失败只使 learning degraded，不回滚已完成 operation。

## 15. Operator/UI 与观测

主线二审核界面提供页面主题与词项审核。页面审核包括：

- 页面 URL、可读文本和有界页面证据；
- 规则分、PageDirectModel 预测和 trust（读取进程内已训练的 page head，未训练时不显示）；
- `strong/weak/irrelevant/abstain`；
- 人工/LLM来源和历史 correction；
- blind labeling 模式。

词项审核展示当前正例/背景支持与观察量、平滑频率比、资格原因及最新审核元数据，不展示旧窗口或跨轮历史。
候选 ID 以十进制字符串传输；词项写接口只接受 `{"decision": "approve" | "reject"}`，可用于纠正；
不作决定时不提交写请求，自动统计门槛不阻止人工决定。`abstain` 仍是页面标签的合法返回值，不是词项写接口的选项。
`GET /api/topic-review/term-candidates` 只读取当前投影；旧 `POST /api/topic-review/term-candidates/mine` 和
`mine-topic-terms-content` CLI 已移除，没有 refresh/mine 替代入口。

`/api/topic-review/status` 与 Learning Status UI 显示启动时加载的 policy、checkpoint header 和数据库 sweep 摘要，
不读取实时模型权重/未保存 update count，也不提供在线 link-head reset。Header 状态不证明模型 body 已完整恢复。整体 `/api/readiness` 可以另外读取 AppResources 的运行状态，不能混作学习证据。
Topic review 展示：

- policy 的 disabled/shadow/training/admission/active/expansion_active；
- 每个 head 最近成功 checkpoint 的 update count、feature schema、lineage（只读 checkpoint header，不解析模型状态）；
- checkpoint header 中的 calibration contract；
- `SweepState` 的 cursor、fixed tail、threshold、结构化 policy state、start 与可计算 completion。

ID scan considered/selected、admission/feedback count、Pipe 请求延迟/失败、主队列实时大小、frame release 和尚未 checkpoint
的 update count 没有独立 durable receipt，必须显示 unavailable 或只进入 coordinator 日志/metrics sink，不冒充 topic-review
API 的 durable evidence。

不记录无限文本、原始 DOM、完整每边事件流、propensity ledger 或通用 sample ledger。

## 16. 验证与上线顺序

### 16.1 已实现的证据与 sealed authority 机制

本节的 authority 使用**原始字节副本和结构化原值绑定**。在受信代码未被绕过，且 registry/authority 文件未被同权限
principal 篡改的前提下，prepare claim、registry、manifest、receipt、split/partition、fixed input/gold、output 与
final receipt 必须属于同一次冻结和执行。文件替换通过逐字节比较识别；JSON 原值比较保留类型差异，不把 `true` 当成 `1`。
不计算内容摘要，也不以 Git HEAD 代替实际 dirty working tree。

这不能证明 authority 建立前的 unseen-label：当前 fixed `frozen-test` 与 `gold` 文件对运行同一代码的 OS identity 可读且
可替换。同一 principal 可以在 `prepare-sealed` 前读取或替换它们，再建立一组内部一致的 authority。
`O_NOFOLLOW`、`O_EXCL`、私有副本和 single-use claim 都无法单独证明“从未预览标签”，也不能阻止拥有同一文件系统权限的
principal 破坏 authority 自身。

因此，真实 sealed replay 的 `frozen-test`/gold 必须由独立 external authority 持有：使用与 runner 不同的 OS principal、
外部不可篡改 sealed service，或加密保管数据且只在 durable output/final receipt 后释放解密能力的独立 key authority。
单纯的签名 key 不能证明未预览。evaluator 还必须验证身份、内容承诺、解密授权和 reveal 时序。取得这类外部证据前，
本节只能声称 content binding 与 trusted-code gold-blind mechanism，不能声称已完成真实盲测。

冻结与离线 F0 使用以下原值合同：

| 对象 | 保存及核对内容 |
|---|---|
| Dataset manifest v2 | 每个 split 的 `path`、`record_count`、`window_start`、`window_end`；没有文件摘要 |
| Gate thresholds v2 | 数值门与完整 `dataset_manifest_snapshot` 元数据，不内嵌数据行 |
| Freeze receipt v3 | manifest、gate、experiment config、rollout policy、feature schema 的结构化 snapshot |
| Experiment bindings | config、feature schema、train 输入、去 gold 的 validation 输入、完整 model 状态，以及 model lineage/update count |
| Experiment result | 另存完整 `validation_records_snapshot`，用于结果重放核对；这些标签不进入 runner bindings |
| Throughput | bindings、sealed input、workload、run spec、environment、计数和原始 `elapsed_ns_samples` |

`freeze_learning_frontier_inputs(...)` 只接受 manifest/gate/config/policy/receipt 路径，严格读取三个 split 各一次，验证
raw schema、window 和 leakage groups，再写入 receipt 及其私有 `<receipt>.inputs/` 目录。该目录保存
`manifest.json`、`gates.json`、`experiment-config.json`、`rollout-policy.json`、`source.json`、`train.jsonl`、
`validation.jsonl` 和 `frozen_test.jsonl` 的原值。目录权限为 `0700`，文件为 `0600`，使用 `O_EXCL` 和 file/dir fsync；
短写或 fsync 失败后不复用已占用路径。

Source snapshot 包含相关 Python 原文、实际 route/OpenAPI、PostgreSQL DDL/index 和 dossier 字段清单；后续按完整原值核对。
`build_f0_report(...)` 内部重跑 producer，仅读取 train/validation 并与冻结副本逐字节比较，不 stat/open/read
`frozen_test` 原文件或副本。吞吐来自固定 run spec 的同进程 wall-clock 计时，caller 不能注入 elapsed、metric DTO、
bootstrap strata 或 pass/fail。Path-only F0 decoder 从固定路径重载 authority，重建 producer/workload/gate census，
并执行独立的 fixed-workload timing；它同样不读取 frozen-test。抽样使用整数 seed 或将可逆原值 framing 转成整数，
不以字符串 PRNG seed 隐式引入摘要。

最终 rollout 使用另一条单次 authority 链：

```text
fixed manifest/receipt/F0/policy/config/run-profile/environment preflight
  → O_EXCL + 0600 + file/dir fsync prepare claim
  → first frozen-test open → deterministic partition → byte-exact fixed input/gold check
  → write-once single-challenge registry bound to the prepare claim's original values
  → claim
  → composition-owned trusted-code gold-blind execution
  → verify complete typed trace → durable output envelope and private byte copy
  → durable final receipt
  → evaluator verification
  → reveal authority-indexed gold
  → derive 52 metric families + 20 assertions
  → write-once Gate A–E dossier
```

`prepare-sealed`、`run-sealed` 和 `evaluate-rollout` 使用仓库固定绝对 authority/artifact 路径；run/evaluate 不接受
registry、runner、plugin、input、output 或 gold 替换参数。runner 必须是 composition 私有 factory 签发的 final capability；
当前没有 production harness 时，`run-sealed` 在 claim 前返回 `sealed_runner_unavailable`，不会消费 challenge 或伪造 evidence。

`ExecutionManifest` v3 只保存 dataset ID、freeze receipt 路径、experiment bindings、rollout policy、environment 和 run profile；
`ChallengeDescriptor` v3 在其外增加 challenge ID。两者均不包含 frozen-test gold。`sealed-authority/` 单独持有
prepare claim、registry、input/gold/source 副本、run claim、output 副本和 final receipt；runner 的 manifest、report 和参数
不接收 gold，受信 evaluator 在持久 output 和 final receipt 完成后才打开它。

runtime trace 只接受预冻结 census 中的 typed primitive facts：paired insertion/dispatch、COMMIT 三态、training/admission、
完整 sweep scenario/horizon/CAS、queue/resource、RPC、DB typed projection 与一跳 frame terminal matrix。它不接受 generic
metric、assertion、caller pass/fail、URL/text/DOM/SQL/binds 或 gold bytes；event/byte overflow、缺失、重复、额外 case、scenario
漂移都会永久 poison/fail closed。DB byte 指标明确只表示 application-visible typed projection bytes，不冒充 wire bytes。
Trace bindings 使用 challenge ID 和完整 run profile；subject/round/candidate/transition/frame 使用已有 ID，apex/template 使用
预冻结 group，oracle 与 scenario 直接比较结构化事实。

rollout evaluator 只从已验证的 `SealedEvaluationInput` join、typed trace 和 source-bound conformance 推导 evidence。52 个 metric
family、20 个 assertion、A–E gate census、page slice、样本量、有限置信区间必须完整且唯一；missing/undefined/单类 AUPRC、
不完整 one-hop denominator 或缺少 terminal path 都不能形成通过 dossier。持久 dossier 的原始字节只在 bounded stable read、
strict canonical JSON 校验后，与从完整 sealed authority 链 fresh 重建的 evaluator result 逐字节相同时才可复核；raw metric、
assertion 或 pass 字段不能自行取得 evaluator authority。Dossier v3 绑定 registry ID、challenge ID、output 路径和完整
execution manifest；`evaluate-rollout` 返回 `dossier_path`，不返回 dossier 自摘要。

这些实现只建立可信测量机制。当前没有真实冻结数据、预冻结数值门、composition-owned production harness 或一次真实 sealed
replay，所以 F0 与 Gate A–E 仍是未评估、未通过。

### 16.2 PostgreSQL 机制证据的边界

旧轮次曾在本机 PostgreSQL 18.6 的隔离 database/role 中验证 fresh schema、learning feedback、cursor safe-prefix、
fixed-tail rollover、matcher generation 和事务确认丢失；历史命令与数量从 Git history 查阅，只证明当时工作树。
本次 Runtime 已改为驻留 Cell 和两个事务，不能把旧 execution-gate/worker settlement 结果迁移为当前证明。

本轮应分别验证 package known-COMMIT discovery、rollback/COMMIT unknown 不发布、调用处 processing/schedule 结算、
多线程 safe-prefix、结构化 policy state 的完整 round CAS、restart/rollover 与 evidence 释放。实际结果统一登记于
[当前状态与债务](current-state-and-architecture-debt.md)，不在此复制易失效的总通过数。
流式挖词与 Capture 根事务/SAVEPOINT 原子性、多 Capture 并发锁序、阈值相等与过期读取、
审核和完整词库输入已有历史回归记录；这些记录不替代后续改动的验证，也不代表真实语料质量或容量通过。

Benchmark authority unit tests 只验证测量机制，不能证明真实数据、模型收益、F0、sealed replay 或 Gate A–E 通过。
Production policy 仍为 `mode: disabled`。

### 16.3 尚未完成的 activation 验证

F0 的核心可行性评估必须先于 Gate A，在 train/validation 上完成以下基础离线验证：

1. Pure-ID 对照、所有模式共用的 ID scan + fast 路径、关键词规则和 direct-link baseline；
2. 页面标签/页面模型可行性；
3. 一跳 expansion 的精确监督、lower-bound 监督各自覆盖率；
4. “预测第一名纠正”弱标签是否改善 shadow 指标；
5. URL admission 在 validation replay 上的高价值召回；
6. urgency/threshold 的离线 round replay。

这些 F0 基础评估不替代后续各阶段的真实验收，也不要求 Gate C–E 的完整验收提前到 Gate A 之前。
用户已确认分阶段开放：目标模式须通过对应 Gate 及全部前序 Gate，未通过的后续 Gate 只阻止对应阶段能力开放。
Gate A→shadow、B→training、C→admission、D→active、E→expansion_active；必要证据见
[执行方案 Gate 表](learning-link-value-and-adaptive-frontier-execution-plan.md#8-gate-ae)。
目前真实数据、F0 和 Gate 证据仍缺，policy 保持 `disabled`。分阶段开放规则及所有模式共用 fast feedback 的决定
不表示已通过 Gate，也不直接启用模型。

随后按模式开放：

所有模式都使用相同 fast 概率门、selector 和主队列前插；以下仅区分模型能力：

1. `disabled`：不加载模型、不预测或训练，保留 target admission、ID scan 和 fast 抓取；
2. `shadow`：生成特征和预测，不让模型改变普通 admission/sweep，不训练；
3. `training`：开启 direct 和合格 one-hop expansion 的 known-COMMIT 更新；普通 admission/sweep 仍不由模型改变；
4. `admission`：默认 helper 的模型普通准入生效，公共 fast 路径仍可覆盖低分过滤，ordinary sweep 仍保守；
5. `active`：自适应 ID-sweep 软门启用；
6. `expansion_active`：一跳探索头通过预先冻结门槛的 single sealed test replay 后参与总价值。

弱 expansion 样本永远不进入 benchmark gold。每一步都必须能退回前一模式；退回不需要迁移 URL identity、cursor 或 package facts。
真实 sealed replay 还必须先安装上述独立 OS principal、sealed service 或解密 key authority；应用层的内容绑定不能替代该前置条件。

## 17. 已固定与仍需评测

产品语义由第 1–15 节定义；模型效果及启用证据由第 16 节和[执行方案](learning-link-value-and-adaptive-frontier-execution-plan.md)管理。
词统计的已确认决定集中在[词统计方案](2026-09-07-term-mining-tokenization-and-streaming-statistics.md#1-已确认边界与实施状态)，
不在本节重复维护完成清单。

需要项目数据冻结的 policy 常量：

- `K`、`p`、`κ`；
- lower-bound expansion 高分饱和门及是否在未来引入 censored loss；
- weak expansion scale、最低权重和 top-dominance 门；
- admission threshold/floor 与普通 admission 探索概率；
- fast feedback 概率与 uniform exploration 概率；不增加 capacity 或 burst 参数；
- ensemble member 数是否从 3 增到 5；
- urgency 的 `ε/η/α/base_interval`；
- round target fraction、deadband、阈值变化上下限和 adapt rate；
- 人工、LLM和页面软标签的 sample weight。
