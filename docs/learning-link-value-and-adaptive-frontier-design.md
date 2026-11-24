# 主线二：页面价值、链接价值与自适应 Frontier 设计

> 历史方案。下文记录旧链接模型、单队列和分阶段 Gate 当时的设计与证据。现行页面模型、双队列和自动标注见 [G2](g2-topic-frontier-loop.md) 与[运行合同](site-ai-package-runtime-contract.md#urldiscoverylearning-与-frontier)。

> 流式模型与词表的设计来源为[2026-10-17 协同方案](2026-10-17-streaming-learning-and-lexicon.md)。
> 本页于 2026-11-03 同步已确认的 Learning、Review、Crawl 与 Runtime 当前合同；不恢复历史样本重建或 SQL 词项候选表。
> 旧实验输入、测试记录和 benchmark/Gate 结论仍归属于各自冻结版本，不随本文更新改写。

> 状态：**主要机制、公共 fast 路径与独立 fetch failure 结算已实施；真实数据、F0、sealed replay 和 Gate A–E 仍未评估。**
> 当前版本化 policy 为 `mode: active`，用于真实实验；配置启用不代表下述 Gate 已通过。已确认所有模式共用 ID scan + fast feedback 抓取路径；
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

- 页面标签只标页面，不标链接；每个 `url_id` 只保留一条当前标签，并记录判断依据的 `capture_id`。
- 页面判断服务于链接判断，HTML 链接判断是主线二核心。
- HTML 链接和资产引用分开处理。
- 页面直接、HTML 链接直接、HTML 链接一跳探索和 HTML 链接 discovery 四个模型 family 分别训练、校准与保存。
- 一跳探索只统计目标页面的**直接 HTML 子页面的直接价值**，不递归使用子页面探索值。
- URL state 的 nullable `one_hop_score` 和 `discovery_score` 分别保存当前 E1 与 discovery 投影；`NULL` 表示未知，不与已确认的 0 混同。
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

## 2. 模型组件与类型边界

### 2.1 `PageDirectModel`

判断已抓取页面本身的直接主题价值：

```text
D(u) ∈ [0, 1]
```

页面模型以正文和结构化页面文本为主，有限 DOM 文本与 DOM 结构为辅。它只接受显式页面标签监督：

- 人工页面标签；
- LLM 页面标签；
- `abstain` 不作为页面直接头的监督；仅 `abstain+unknown` 完全不写入，已知 discovery 可独立写入，见第 8 节。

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

### 2.4 `HtmlLinkDiscoveryModel`

独立预测目标页面作为有用发现入口的价值。页面标签中的 `useful/not_useful/unknown` 提供 discovery 监督，
它与直接主题标签、已观测直接子页面的 E1 分开；不能把 useful 当成页面相关，也不能把它冒充已知 E1。
此 head 使用独立的模型、校准与 checkpoint；调度中的 discovery 贡献有固定 0.5 权重，不递归传播。

### 2.5 网页、资源与附件

发现链接时根据元素用途、`download`/`type` 和 Chromium 的扩展名映射暂判类型；`dns-prefetch`、`preconnect` 不产生 URL 候选。
实际 HTTP 响应通过编译的 Chromium C++ MIME sniffing 和 Content-Disposition 判定纠正类型。HTML/XHTML 为网页；
图片、音视频、CSS/JS、字体等为资源；PDF、Office、压缩包、安装包及明确下载响应为附件。PDF 可在浏览器展示并不使其成为网页。
未知扩展名仍可暂判网页；响应事实优先于后续发现的弱提示。源码固定版本、适配边界与构建方法见
[Chromium 接入说明](../third_party/chromium/README.txt)。

资源、附件共用链接直接主题头，只预测主题价值，不计算 one-hop/discovery，不加探索奖励，不选择 fast-feedback。
每次发现使用本次来源网页自身主题分 P（独立标签优先，否则页面模型估计）和本次链接主题分 L，两个分数分别过线：

| 类型 | P 最低分 | L 最低分 |
|---|---:|---:|
| 资源 | 40 | 40 |
| 附件 | 70 | 70 |

门槛由 policy 的四个 `*_source_threshold`、`*_link_threshold` 配置；附件的两个门槛必须分别高于资源。
这些是待真实样本校准的初始化默认值。已明确识别为展示依赖的资源可令 L=P，标记 `dependency` 来源，
不会成为模型训练标签，也不能凭该分数放行附件。P 或 L 未知则本次不准入；不保存父子引用关系，不等待父页标签传播。

每个 URL 只保存最新发现的类型、P/L、L 来源、准入结果与调度分快照。重复出现按 DOM 顺序取最后一次；跨调用按提交顺序覆盖。
既不取历史最大值，也不以旧值填补新的未知值。旧 URL 可因新的低分发现撤销准入；只有新行为再更新，父页评价变化不会追溯更新。
非网页调度分为 min(P,L)，扩展分为空，sweep 的 uncertainty 奖励为零；首次抓取也不能绕过准入。

响应纠正为资源或附件后，先按当前快照重验准入，再读取完整正文。通过则延续同一请求和普通归档，撤销当前 fast ticket，
跳过其后的标注、词表学习和探索学习；不通过则关闭响应并返回 `skipped(response_not_admitted)`，不计 package 失败。
异步标注在消费前也检查当前类型，已在途的原始 LLM 返回仍按原有审计机制保存，失效结果不训练。
HTTP 分类最多使用 1024 个解码前缀字节，压缩探测另有原始字节预算；分块粒度可能多收一个 transport chunk。
已获准的大正文仍沿用内存收集，尚未改成磁盘流式归档。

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

### 3.4 D/E1 基础组合与调度价值

页面自身或抓取前链接目标的 D/E1 基础价值为：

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

当前调度在该基础上组合独立 discovery 值 G：

```text
V_schedule = 1 - (1 - D) × (1 - E1) × (1 - 0.5 × G)
```

G 不改写 D 或 E1，也不产生递归探索 gold；未知 E1/G 在组合时按 0 计算，持久状态仍保留未知与 0 的区别。

### 3.5 URL 分数字段与投影

当前持久投影为：

```text
score
topic_score
one_hop_score
discovery_score
uncertainty
score_version
```

模型和默认 helper 按当前模式允许使用的预测写入 `0..100`：

```text
topic_score     = round(100 × D 或 D̂)
one_hop_score   = round(100 × E1 或 Ê1)，未知时为 NULL
discovery_score = round(100 × G 或 Ĝ)，未知时为 NULL
score           = round(100 × V_schedule)
uncertainty     = round(100 × (1 - total_value_trust))
```

`one_hop_score` 与现有分数字段一样使用 SMALLINT，但允许 `NULL`：`NULL` 明确表示尚无 E1 估计，`0` 表示当前估计或确认的一跳价值为零。它不是 expansion gold，也不证明构成它的 child D 已经被权威观测。

新 URL 的 E1 与 discovery 均未知时，持久 `score` 暂以 D̂ 作为基础投影；已知 discovery 则按上式参与调度。
缺失 head 影响对应可信度，ordinary admission 在写入前仍使用冷启动 optimistic bonus。只持久一个总 `uncertainty`，
各 head trust 只存在于当前 prediction/ticket，不增加 per-head trust 字段。

不为公共 SDK、数据库或所有 package 自定义写入增加复杂的新范围合同。分数字段仍是 SMALLINT；调度和学习公式读取非空值时统一：

```text
normalized_score       = clamp(score, 0, 100) / 100
normalized_one_hop     = clamp(one_hop_score, 0, 100) / 100
normalized_uncertainty = clamp(uncertainty, 0, 100) / 100
```

因此历史或 package 自定义的负值、`>100` 值不会破坏公式，也无需增加大批越界测试。

简单状态语义：

- 新 URL 插入时保存本次链接判断给出的 D、E1、discovery、调度 V 和总不确定度；不可用的 E1/discovery 保持 NULL；
- 普通低层 submission 不覆盖已有状态；完整 discovery helper 则按本次发现覆盖最新分类、准入与分数快照，不取历史最大值；
- URL 自身完成页面判断或一跳探索值修正后，使用现有 `score_version` CAS 同时更新相应投影，可升也可降；
- 不增加 provenance、首次 admission 原因、propensity 或模型 generation 字段；
- 不保存在线 admission audit ledger。

页面标签的 operational projection 使用当前 D、E1 与 discovery，不保留旧调度分作为下限：

- `strong`：D=1、`topic_score=100`，因此 `score=100`、`uncertainty=0`；
- `weak`：D=0.4、`topic_score=40`；没有当前 per-head trust 时保留旧 uncertainty；
- `irrelevant`：D=0、`topic_score=0`；没有当前 per-head trust 时保留旧 uncertainty；
- `abstain` 且 discovery 已知：保留原 D，写入当前 discovery 并重算调度分，不把 abstain 作为页面直接头的监督；
- 只有 `abstain+unknown` 是 no-op，不写标签行、不修改 URL state，也不产生训练更新。

每次有效写入均按 `scheduling_value(D, E1, discovery)` 重算：

```text
V_schedule = 1 - (1 - D) × (1 - E1) × (1 - 0.5 × discovery)
score = round(100 × V_schedule)
```

未知 E1/discovery 按 0 参与组合，`useful/not_useful` 分别对应 discovery 的 1/0；未知值仍与已确认的 0 区分保存。
因此 E1、discovery 均未知时，旧 score=70 的页面标为 weak 后为 40，标为 irrelevant 后为 0；不保留上一 Capture 的
discovery 贡献。标签与投影在同一事务提交并递增 `score_version`。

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

### 4.2 部分子页面观察与离线弱纠正对照

线上一跳目标只聚合实际子页面观察。选中页抓取后，将其直接价值加入 parent frame 的真实观察 Top-K；
只有 `exact_after_selected` 成立时更新 parent expansion。其余情况只记录 lower-bound telemetry，
不以未抓取子页的模型预测补齐训练标签，不保存预测排名、dominance 或整批冻结预测。
页面模型产生的软观察仍受 trust 和低权重约束，不增加独立校准证据。

G2 保留旧 `weak_top1` 作为离线对照：预测第一名被实测后，用观察替换该项，其余项使用冻结预测，
权重含 `weak_expansion_scale × parent_feature_trust × child_page_value_trust × top_dominance`，
其中 `top_dominance = q_j^p / Σ TopK(q_i^p)`，分母为零时权重为零。
这类模型补齐标签不进入 benchmark gold，也不代表当前线上结算。

### 4.3 重复页面处理

同一页面后续 sweep 再次处理时，可以重新解析当前直接子链接，并查询这些 child 的最新权威页面标签；只有权威标签或本次合法 page observation 才能把预测替换为已知 D。保存的 `topic_score` 或 `one_hop_score` 只能作为当前估计参与 scoring，不能升级为 strong training truth。仍不建立持久 edge/sample ledger。

## 5. 默认完整 discovery/admission/helper

### 5.1 一个高层默认接口

默认完整 helper 的接口为：

```text
urls.submit_discovered(
    links,
) -> DiscoverySubmissionResult
```

`DirectUrls` 在本次调用的 context 构造时绑定宿主 learning 与跨 package admission，SDK `learning` 只读请求
使用唯一 learning owner。宿主默认 discovery 调用同一能力，让默认 package 一次完成：

```text
按 DOM 顺序解析/规范化全部网页、资源和附件引用
→ target package can_admit_url
→ 读取提交前 history class
→ 模式允许预测时，由宿主唯一 learning owner 批量预测
→ 模式允许模型准入时执行普通 learning admission，否则沿用 target admission
→ 资源/附件检查双主题门槛；网页使用近期标注调节 fast 概率，并由同一 selector 至多选一个候选
→ final_admitted = normal_admitted OR selected_for_fast_feedback
→ final_admitted 候选创建 URL，已存在 URL 无论接受/拒绝均覆盖最新发现快照
→ 在本次 context 暂存 fast 选择，所需阶段 known COMMIT 且调用正常结束后由宿主发布并前插主队列
→ 训练开启时另保留配对证据，目标 completed 且所需阶段 known COMMIT 后才消费 X/Y
```

低分但被选为 fast-feedback 的新 URL 不使用第二套插入代码；它只是把 `final_admitted` 从 false 变为 true，随后与普通高分 URL 一起走同一个 `_persist_results()`、同一个 identity/target package admission、同一个 transaction 和同一个 `UrlSubmissionResult`。

2026-10-04 已确认：fast feedback 是所有模式共同使用的抓取路径，包括关闭 Learning 或训练时，不增加训练开关判断来停用 fast。
训练需要链接出现时的特征 X，以及抓到目标页面后才得到的结果 Y；尽快抓到页面可以及时用 X/Y 更新模型并释放 X，
避免链接特征长期留在内存。训练关闭时仍照常 fast 抓取，但不产生模型更新。

`DirectUrls` 独立暂存 fast URL ID，`CoordinatorLearningRuntime` 在 known COMMIT 后通过同一队列入口前插。
无模型或近期统计时仍保留基础 fast 路径；可用时按下述规则调节采样。训练证据独立消费。

### 5.2 共用 selector 与标注后补发

候选使用提交前历史分类：

1. `EXISTING_UNFETCHED`：URL 已存在但尚无成功处理；
2. `NEW`：helper 调用前没有该持久 URL identity；
3. `EXISTING_FETCHED`：URL 已经成功处理。

默认 helper 对全部已经通过 canonical validity 和 target package admission 的 HTML 候选执行：

```text
以基础 fast_feedback_probability、来源页面／出链价值和近期两轴标注比例决定首次触发
→ 触发或需要为当前标注保留候选时，调用同一个 selector 选一个；不重复提取和选链
→ 均匀探索分支：全部候选等概率，k=1
→ 其余分支：随近期正例稀缺程度增加预测选样占比，按链接直接／发现价值权重跨历史类别抽取
→ 无预测权重或剩余历史分支：最高非空历史类别内等概率抽取，k=1
→ 首次未触发且后来进入自动标注：候选仅随这个在途任务保留，标注落库后可补发一次
```

历史回退分支的类别顺序为：

```text
EXISTING_UNFETCHED > NEW > EXISTING_FETCHED
```

`fast_feedback_probability` 必须满足 `0 <= fast_feedback_probability < 1`，为 0 时首次与补发均关闭。
配置的 uniform exploration 是全候选均匀探索下限；关闭它不关闭预测分支。当前基础值以配置为准。
两轴 EMA、冷启动平滑和概率公式见[流式采样说明](2026-10-17-streaming-learning-and-lexicon.md#2026-11-13-自适应采样与标注后补发)。
首次已有 fast 链接则不补发；没有实际标签、Capture 已过期或全未知结果时不补发。
普通准入未写入的候选可在补发时经同一 canonical URL persistence 原语创建；当时复查抑制和响应类型。
提交后使用同一个 fast ingress，普通队列项可提升为 fast，已经 fast 或在执行的项不重复入队。
候选只存在当前在途内存，不跨重启恢复，也不为历史人工标注读取归档重建候选。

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
  html_link_one_hop_expansion ensemble
  html_link_discovery ensemble
  per-family calibration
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
status_lineage()
```

`status_lineage()` 只返回 discovery 所需的 `decision_policy` 与不可变 `keyword_matcher` 快照，不遍历或序列化模型 family。
同一次 operation 的快照由宿主缓存；同步与异步 SDK 请求均经过宿主阶段检查，不以 Cell 本地缓存绕过 SQL-only 业务块限制。
SDK policy 保留 `predicts`、`updates`、`changes_admission`、`uses_expansion_value` 四个能力属性；宿主模式映射独立维护。
预测自身仍携带对应模型的 lineage、schema 与服务时 update counter。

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
AND 所需 SDK 阶段 known COMMIT
AND 带 authority/trust 的 page/discovery facts 与 ticket/frame 合法
```

之后由应用内唯一 learning owner 更新。package operation 保存实际选中边对应的 X 与服务时预测，结算检查其 lineage、
feature schema、calibration contract 和允许的陈旧度；parent frame 的 expansion prediction 独立检查。
不要求整批未选中预测的 lineage 或 update counter 一致，正常的分批模型更新不会因此丢弃选中样本。

每个 family 只有一个 checkpoint 文件：`<learning_checkpoint_dir>/{page-direct,link-direct,link-one-hop,link-discovery}.json`。
写临时文件、fsync 后原子 rename 覆盖。第一行 header 记录 profile/format、family、feature schema、
calibration/bootstrap contract、超参数与 member 数，以及 lineage、bootstrap phase、sample count 和 member update counts；
第二行是 member 权重与 calibration 状态。文件缺失、contract 与当前 family 不一致或状态不可用时，该 family
以新 lineage 重新开始，不影响其他 family。按 `learning_checkpoint_every_updates` 和关闭时机保存有变化的模型；
被移除的领域词对应模型坐标立即清理并保存，不能因减少锁范围而推迟这个一致性边界。
Page head 恢复 checkpoint 并在线消费新标签，不从历史标签重建。

词典在构造时恢复一次。`lexicon.json` 损坏或与当前 profile 不兼容时，记录错误并将原文件改名为
`lexicon.json.rejected`，保留原字节但不迁移旧 pin/veto；从 profile-only 词典继续，词项 API 与 LLM 标注 provider
仍可使用。此策略不改变 `sampling.json` 或模型 checkpoint 的恢复规则。词典、sampling 与模型 checkpoint
复用现有原子持久文件原语，成功写入后才清除 dirty 状态。

页面预测先在 runtime 锁内取得模型预测及词典引用，再在锁外做词法融合；返回值保留服务时的基础概率与模型元数据。
模型更新、样本合法性、退役词过滤与 checkpoint 写入仍保留各自必要同步，不以此次锁范围收缩承诺吞吐或 RSS 改善。

Public `ProcessUrlResult.page_reward` 不独自构成训练 authority。默认 context 保存带显式 authority/trust 的
`PageRewardObservation`、本次 selected discoveries、有界 child summaries 与 completeness marker，所需阶段 known COMMIT
且调用正常结束后由宿主发布。Deferred 正常返回也可发布已提交 discovery，但不能作为 completed 成功标签；失败阶段
或 COMMIT unknown 不发布对应暂存提示。Partial/overflow summary 不能冒充 exact gold。调用处之后的 processing/schedule
事务失败不会撤销已提交 package effects；易失提示丢失也不删除持久 URL。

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
2. 默认 helper 提取 B 的直接 HTML 子链接，读取已有页面观察，并按当前模式预测以服务准入与选择。
3. 若可以直接形成精确 `E1(B)`，训练 `X_AB → E1(B)`，立即释放 `X_AB`。
4. 否则默认 selector 最多选一个 C。
5. 创建 ticket，保存当前边 `X_BC` 和一个只用于 B 的 parent frame。

### 7.2 处理 C

1. 得到 `D(C)`，known COMMIT 后训练 `X_BC → D(C)`。
2. 将 `D(C)` 加入 parent frame 的真实子页观察。
3. 若满足完整精确监督条件，训练 `X_AB → E1(B)`；否则只记录 lower-bound telemetry。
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
  served_expansion_prediction
  exact_after_selected
  existing_exact_trust?
  grounded_child_values
```

Prediction 自身携带 lineage、feature schema 和 calibration 合同，不再用 attempt ID 或 ticket lease 管理队列。
Ticket 只保存当前边和至多一个一跳 parent frame，不保存原始 HTML/DOM、完整 URL 或 ancestor chain。

所有权随同一主队列和学习结算移动：

```text
source 正常结束且阶段 COMMIT → Parent 保存 evidence，并将 URL 左插主队列
queued/in-flight            → URL 互斥，相关 evidence 留在 Parent
target completed + 阶段 COMMIT → 检查标签和合同，再训练或丢弃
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
discovery = useful | not_useful | unknown
source = human | llm
provider/model
prompt_version
```

人工页面审核、LLM batch 与 Stream 自动标注统一使用 `TopicReviewService.record_page_label` 写入路径。
serve 的 `LLMPageLabelProvider` 通过通用 LLMAdapter 进行一次性“提示 + JSON schema → 结构化结果”调用，
使用应用提供的 LLM 配置与场景策略，不在 Review 内维护第二套 adapter/model/effort 配置；本机 CLI auth/settings、
墙钟超时与进程树清理沿用共享 provider 边界。审核页的批次由用户触发并显式继续游标，不自动连续翻批；
Stream 的自动标注是独立入口。输出通过严格 JSON、schema 和标签合同校验，provider/model 等来源由宿主填写；
无效输出或调用失败不能转换成负标签。人工接口只接收 `url_id`、`observed_capture_id`、`label` 和 `discovery`，
provenance 由服务端构造。2026-10-22 起人工与 LLM 均只保留两标签和真实来源元数据；
删除恒定 confidence、空 reason codes 和无人消费的摘录。独立标签训练权重为 1，页面证据充分性与 Capture CAS 继续由宿主检查。
Fake-adapter 机制测试不代表真实标签质量，后者仍须评估。基础目标：

```text
strong      → 1.0
weak        → 0.4
irrelevant  → 0.0
abstain     → 不作为页面直接标签；discovery 可独立已知
```

每个 URL 只有一条当前标签，包含对应 `capture_id`，不按历史行的 `created_at/id` 排序重建权威状态。
同一 Capture 的 human 标签不能被 LLM 覆盖；新 Capture 的 LLM 标签可以替换旧 Capture 的 human 标签，人工纠正可以替换任意来源。
同 Capture 的 LLM 写入被拒绝时，先 rollback 释放 `FOR UPDATE` 锁，再记录 `human_label_current` 审计并返回 `None`，
不改投影、不调用训练回调。Stream 只在 `record_page_label` 返回标签行时构造独立 observation/discovery；
被丢弃的 LLM 结果不能再训练一次独立观察。

review 写请求携带本次展示的 `observed_capture_id`；当前 complete Capture 已变化时返回冲突，客户端重新读取证据后才能重交。
标签保存当前 Capture ID，但不保存页面 FeatureVector 或新增 content digest identity。页面训练 X 来自该次合法 Capture 的
文本/DOM，并在写标签前取得，不能从回写后的 `GetUrlState.score/topic_score/one_hop_score/uncertainty` 反向构造训练 gold。
仅 `abstain+unknown` 不写标签行、不改 state；`abstain` 加已知 discovery 会保留原 D、写入 discovery 并按第 3.5 节重算 V。
无足够页面证据时不得伪造负标签，LLM batch 用 opaque cursor 显式继续后续候选，不以 no-op 占位行阻止再次审核。

审核 queue 只返回 `url_id/url`，不为每一行读取 Artifact、提取特征或预测。选中页与“当前标签”共用
`GET /api/topic-review/labels/{url_id}` 的 subject、当前标签及一次新构建的 `review_item`，不再保留单元素历史列表或第二份纠正快照。
两者共用详情查询；queue/详情不参与定时刷新，显式刷新与 409 后的重读仍保留，词项和 Learning status 不受此限制。

人工 `POST /api/topic-review/labels` 的 `observed_capture_id` 必须是非空规范十进制字符串，不能先转浏览器 Number；
响应为已提交的当前标签记录或 JSON null，不再返回镜像回执字段。无训练目标时服务先返回 no-op，不读数据库/页面证据；
null 不表示删除旧标签。Queue 的 `abstain+unknown` 仅本地隐藏并保留纠正入口，不 POST、不刷新；非空成功回执先取消提交对象的
在途详情查询再发布该标签缓存，避免旧 GET 覆盖新写入；不额外重取详情，随后推进并在后台刷新 queue。
409 则等待该对象与 queue 的新证据，不能继续提交旧 Capture。

详情 pending/失败时，全部标签操作与快捷键（包括 abstain）禁用；成功读取但证据不完整时，只允许 queue 本地 abstain。
纠正表单不允许看似成功的 `abstain+unknown`，只有完整证据且 discovery 已知时才可提交 discovery-only 纠正。
Blind mode 隐藏当前标签、关键词、规则理由和模型/投影提示，但仍展示 DOM 证据。退出默认 queue 的 URL 仍可读取当前证据并纠正。

手动 LLM batch 是服务级 single-flight，重叠请求返回 409。批内单项的 Capture/响应类型变化计入
`skipped_evidence_changed_count` 后继续；provider 失败仍中止，已提交的前项不回滚。返回各类 outcome 计数和
`next_cursor`，不附带无人消费的逐项回执、请求 limit 镜像或重复 processed/has-more 字段。

页面与链接各 head 只恢复 checkpoint 并在线学习，不从历史标签重建，也不承诺对 correction 精确撤销旧梯度；
不为此增加样本表、自动反训练或复杂 UI 承诺。必要时 operator 只能在 coordinator 停止后的离线维护流程中显式重置，
从新反馈重新学习；第一版不提供在线 UI reset。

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

资源与附件使用来源页自身主题分和链接主题分双门槛；只有明确展示依赖可以推导 L=P，不叠加语义位置或回放奖励。

### 9.2 固定 tokenizer、动态关键词

当前模型特征与匹配使用固定、版本化 Unicode 层，不引入在线动态 tokenizer：

- NFKC；
- casefold；
- UAX #29 grapheme cluster；
- 固定 word/phrase 边界；
- 中日韩等无空格文字的 grapheme n-gram。

词项提案的候选边界见 `learning/topic/term_proposals.py`；真实短语召回和噪声仍需项目语料验证。
[分词与纯词统计方案](2026-09-07-term-mining-tokenization-and-streaming-statistics.md)记录的流式词级统计
（`StreamingLexicon`、`term_tokens.py`）已于 2026-11-22 删除，该文只作历史参考。

模型文本特征采用开放词表的可逆 UTF-8 frame 编码，保留 family/channel 和有界原始 feature value，不使用 feature hashing
或 learned vocabulary。Extractor/schema/checkpoint 记录结构化合同与显式版本。关键词匹配作为高精度规则通道：

- canonical name、aliases、transliterations 与 profile 的 approved terms；
- 人工 pin 的词，以及后续标签证据达标（`TermCandidateEvidence` 的 contrasting）的自动候选；它们并入发布快照的
  approved terms，参与链接准入的关键词命中和页面 keyword score，但不改变 `base_snapshot`（LLM 标注使用的固定主题定义）；
- profile 中的负向词规则，人工 veto 的词不参与启用。

2026-11-22 前学到的词只发布为 `domain_terms`，没有任何决策读取它；该字段已删除。`StreamingLexicon` 的词级统计
（support、cohesion、active）只衡量“是不是一个词”，不衡量主题相关性，接上消费者后仍无读取方，已一并删除。

关键词集合可以动态增加，但 tokenizer 与 feature schema 不动态变化：

```text
同一 Capture 首次持久化的有效分类标签及其正文
→ 正例提出词项提案，其后的正例标签累积每个提案的命中与曝光，并与固定参照样本中的命中率比较（TermCandidateEvidence）
→ 证据达标的自动候选及人工 pin/veto/clear
→ 独立原子保存 lexicon.json（人工决定与提案证据）并发布 immutable matcher snapshot
```

这些操作不与 Capture SQL 组成同一事务。

serve 进程内的 runtime matcher 是词表的唯一来源：启动时由 topic profile 与可恢复的 lexicon 状态构建，term 审核用同一 profile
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

- 独立人工/LLM 页面标签：权重均为 1，仍须通过证据和 Capture 校验；
- 页面模型给 link direct 的软标签：乘页面模型 trust；
- 精确 expansion：按标签完整度/trust；lower-bound 不冒充精确标量标签；
- G2 离线对照中的预测第一名纠正：再乘 `weak_expansion_scale × top_dominance`，不进入生产更新。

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
- 唯一 leader 在 dispatch 前 upsert/覆盖轮次状态；首次建轮与 rollover 共用这条持久化路径，不再比较旧 round 的全部字段或专门读回确认。
- 一个 sweep 内阈值、fixed tail 和结构化 policy state 冻结；此简化不删除 selected GET fetch failure 的四字段 CAS。
- 新插入 URL 超过 fixed tail，下一轮再进入普通 scan；被 fast 选中时仍可左插同一 deque 提前处理。

新轮 COMMIT 回执不确定时不专门读回；下一次 rollover 重试覆盖尚未 dispatch 的新轮，重启则读取实际持久化的
`sweep_state`。不保留旧 round 比较或 coordination-blocked 恢复分类。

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

普通 live package 按 SDK 阶段提交，`db.transaction()` 将相关业务 SQL 组成一个阶段；异常只回滚尚未完成的阶段。
`completed`、`skipped`、`deferred` 与 render 的正常返回都不能把先前多个阶段合并成一笔根事务。正常结束时才发布
已提交阶段的 discovery/fast 提示；随后调用处另用短事务结算 processing/schedule/apex/job 事实。阶段间或结算前崩溃
可能重复执行，不存在通用 operation ledger；后处理或结算失败不能回滚 package 已提交的数据。
Validation 保持外层原子事务并最终 rollback；activation prepare 与发布事实同事务，详见 Runtime 合同。

标准 selected GET 的 transport failure 已确认必须独立保存：按调用前 `last_fetch_attempted_at`、`last_fetch_success_at`、
`last_http_status`、`last_fetch_error_kind` 四字段 baseline 做 CAS，operation 同时异常时与 processing failure
在同一短事务结算，不能因 package 未完成阶段回滚而丢失这次网络失败记录，也不能覆盖较新的 fetch observation。
Cell 已通过完成的响应传回确认失败，由宿主执行独立 CAS。多次 fetch 的本次成功 baseline 推进、grace 内确认失败及
未知 COMMIT 的完整边界见
[持久化决定](persistence-density-decisions.md#113-processingfetch-error-kind)。Frontier 事实写入或 COMMIT 失败时尝试 rollback，
返回 `settlement_failed` 并释放 selection；不在同次调用读回，不保留 deferred 已确认的保证，也不进入恢复阻塞。
下一次正常扫描使用实际落库事实；四字段 CAS 仅防止覆盖并发 fetch，不恢复提交回执。
显式 Capture 请求只有在最终请求状态提交成功后，才保存 `result.status=settlement_failed`、请求 state=failed；
遗留 running 在启动恢复时变为 indeterminate，不自动重新执行。不新增 `GetUrlErrorKind`，也不能推断此前 package 阶段已回滚。
这类失败仍不构成模型负样本。

人工词项决定与提案证据由进程内 `TopicKeywordMatcherRuntime` 维护并独立写入 `lexicon.json`，不与 Capture
共用 SQL 根事务或 SAVEPOINT，也不保存逐页贡献供回滚或历史重建。模型、词典与 sampling 各自保留恢复规则；
Capture 已提交不等于其后的内存学习更新已持久化。进程退出可能损失训练机会，不承诺 exactly-once，也不增加样本账本。
快速反馈训练统一由 stream observer 结算；缺少 observer 时不能退回 runtime 内联训练的第二条路径。

在线 link 反馈训练只发生在：

```text
fast selection 保留合法 ticket/frame
AND target result == completed
AND page/aggregate Y 合法
AND target 所需 SDK 阶段 known COMMIT
AND model lineage/feature schema 兼容
```

以下不训练为负样本：

- skipped、deferred；
- fetch/process failure；
- challenge、非 HTML、解析失败；
- 所需阶段 rollback 或 COMMIT unknown；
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
- 当前人工/LLM 来源与 correction，不提供历史标签重放列表；
- blind labeling 模式。

词项审核展示提案的后续标签证据、自动候选状态和人工决定，不展示旧窗口或逐页历史；以词项本身定位，不使用数字候选 ID。
人工操作为 `pin/veto/clear`，自动统计门槛不阻止人工决定；清除决定后重新服从自动资格判断。
`abstain` 是页面标签的返回值，不是词项操作。

`GET /api/topic-review/term-candidates` 返回 `{items, candidate_total}`：`items` 包含全部人工 pin/veto 项，以及受 limit
限制的自动候选（按证据强弱排序）；`candidate_total` 是截断前的全部自动候选数，未达标提案在 `pending_items`。人工总数从完整的 pin/veto 列表派生，
不另存 `manual_total`。即使统计过期，人工决定仍显示并可纠正；limit 只截断未决定项，不隐藏人工决定。
limit 默认 50、范围 1..1000；matcher 不可用时返回 503，不提供搜索。
这是当前词典的只读视图，没有数据库候选表、手动 mine/refresh 入口或逐页回填流程。

`/api/topic-review/status` 只返回 `policy`、`checkpoints`、`sweep`：启动时加载的 policy、已提交 checkpoint header
和数据库 sweep 摘要。不附带实时 `runtime` 块，不读取模型权重或未保存 update count，也不提供在线 link-head reset。
Header 状态不证明模型 body 已完整恢复。整体 `/api/readiness` 可另外读取 AppResources 的运行状态，不能混作 durable 学习证据。
Topic review 展示：

- policy 的 disabled/shadow/training/admission/active/expansion_active；缺失或无效时为 `available=false`、`mode=disabled`
  和启动错误 `error`，后续运行时 degradation 不覆盖该启动错误。服务继续启动，不通过第二次加载或隐藏默认值取得有效 policy；
- 四个 family 各自的 `missing`、`invalid` 或 `committed` 状态；无效 header 可附 `error_kind`；
- 最近成功 checkpoint 的 update count、feature schema、lineage 和 calibration contract，只读 header，不解析模型状态；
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
当前 Runtime 使用常驻 Cell、SDK 阶段提交与调用方独立结算，不能把旧 execution-gate/worker settlement 结果迁移为当前证明。

当前实现应分别验证已提交阶段的 discovery 发布、rollback/COMMIT unknown 不发布、调用处 processing/schedule 结算、
多线程 safe-prefix、唯一 leader 的轮次 upsert/覆盖、selected GET fetch 四字段 CAS、restart/rollover 与 evidence 释放。
实际结果统一登记于[当前状态与债务](current-state-and-architecture-debt.md)，不在此复制易失效的总通过数。
旧 SQL 挖词与 Capture 根事务/SAVEPOINT 原子性、多 Capture 并发锁序、阈值相等与过期读取、
审核和完整词库输入的历史回归仍只证明对应旧实现；不为当前内存词项状态声称数据库原子性，
也不替代后续验证或真实语料质量、容量证据。

Benchmark authority unit tests 只验证测量机制，不能证明真实数据、模型收益、F0、sealed replay 或 Gate A–E 通过。
版本化 policy 当前为 `mode: active`；真实实验与模型效果验收须分别记录。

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
目前完整 F0 和 Gate 证据仍缺；版本化 policy 已启用 `active` 进行真实实验。分阶段开放规则及所有模式共用 fast feedback 的决定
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
- G2 离线弱纠正对照的 weak expansion scale、最低权重和 top-dominance 门；
- admission threshold/floor 与普通 admission 探索概率；
- fast feedback 概率与 uniform exploration 概率；不增加 capacity 或 burst 参数；
- ensemble member 数是否从 3 增到 5；
- urgency 的 `ε/η/α/base_interval`；
- round target fraction、deadband、阈值变化上下限和 adapt rate；
- 页面模型软标签的 sample weight；独立人工/LLM 标签当前权重固定为 1。
