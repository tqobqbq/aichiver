# G2 主线二:高性能极简 fast-feedback 主题 frontier 方案(v2 定稿)

> **2026-07-11 取代注**:本方案中的 urls 单表 + `state` 状态机 DDL、CAS claim 租约与 `RuntimeFrontierQueue` 投影队列已被 2026-07-10 GET/POST 分离 + 轮转扫描方案取代(`docs/2026-07-10-get-post-split-and-sweep-frontier-design.md`):`get_urls`/`post_urls` 两表、无 state/claim、sweep 完成水位 + 轮次屏障、单进程线程池。概率准入、fast lane、WAFT 模型文件等其余定稿内容仍有效。

> **2026-07-24 fast-feedback 取代注**：概率准入、fast lane 和单文件 FTRL
> 训练闭环仍有效，但本文中的 URL/path/query/suffix、host/apex、same-domain、
> `title`/`aria-label` 相关评分或采样设想均已废止。普通 `a[href]` 只按
> 可见文本、可见上下文与有限 DOM 布局评分；嵌入资源按来源 selector/响应
> content type 分流，不以目标 URL 后缀改变主题相关性。旧的单一 fast-feedback
> 概率也已由三类 generation 快照取代；现行细节见
> `docs/candidate-discovery-learning1.md`。

最后更新:2026-07-24

v1(2026-06-27)经代码逐条核查后修订为本 v2。v2 的每条"现状"描述均以 `文件:行号` 为准;所有开放决策已于 2026-07-02/03 拍板,本文即施工依据。

## 0. v2 相对 v1 的修订摘要

| 主题 | v1 | v2(定稿) |
|---|---|---|
| 准入 | `min_admit_score=60` 硬阈值 | **分数→概率映射**:≥T 必入,[L,T) 线性概率入,<L 不入;天然自带低分探索 |
| kind 列 | urls 增加 kind(html/asset/document) | **不加**。抓完后按 `CaptureResult.content_type` 分流;抓取前的判断用后缀函数现算、不落盘 |
| 模型持久化 | `model_state` 表(v1 误将其列为已存在) | **单个二进制权重文件**;FTRL 现状为纯内存,持久化是新增工作,必须显式排期 |
| frontier 表 | 合并或降级 `topic_frontier_states` | **`topic_frontier_states` 与 `frontier_attempts` 都删除**;urls 增加 5 列 |
| robots | 移出主线二范围 | **全仓库彻底删除**(`fetch_robots_txt` 本就是无调用方的死代码) |
| 训练语义 | §6 全部按新任务撰写 | 改为"现状 + 差异":pending 命中才训练等骨架**已实现**,真实改造点只有 5 个 |
| reward | `compute_page_topic_score`(未注明不存在) | 明确:页面级主题打分器**需要新建**;现有 reward 是 `candidate_learning_reward` |
| 分数刻度 | 无上界(默认权重下最高 120) | **夹到 0-100**,T/L/奖励阈值才有稳定语义 |
| topK | 策略层废弃 | 废弃;仅保留一个大额 safety guard |
| 哈希维度 | Phase 5 降到 2^20 | **保持 2^22**(FTRL dict 内存只随见过的特征数增长,与模数无关;降维只增碰撞) |

## 1. 决策摘要

1. **不要 URL-only 模型。**(现状本就没有;保留为防回归不变量。)
2. **概率准入。** hard gate 拒绝的 URL 永不入表;score < L 不入表;L ≤ score < T 按线性概率入表(每页限额);score ≥ T 全部入表。不再有 topK 策略截断。
3. **fast-feedback 是唯一训练通道。** 本批插入前按持久 URL 历史把可训练链接分为 `EXISTING_UNFETCHED > NEW > EXISTING_FETCHED` 三个硬优先级；只对最高非空类做一次概率门，失败不降级，同类内加权抽样，每页最多发布 1 个。`FastFeedbackLane.push(..., prepare=...)` 在发布锁内先预登记 feature/prediction snapshot，再发布 lane id。
4. **训练只认即时抓取的 HTML 结果。** 抓取完成且相同 attempt token 仍命中 pending，才用该目标本次 `page_topic_score`、质量与 hub credit 形成 reward。历史 capture reward 不回放，旧/新预测不平均成伪标签；失败、非 HTML 与 pending miss 一律不训练。
5. **静态资产要抓,走 frontier。** admission 时按后缀预判打分(父页分 − 惩罚)走同一概率准入;抓到后按响应 content-type 只存 bytes,不解析、不抽链、不训练。
6. **robots 逻辑全删。** (实施修正:`scheduler/rate_limits.py` 一并删除——它在运行路径上零调用方,是虚构的礼貌层;域级节流待真实需求出现再建。)
7. **运行时队列 volatile。** fast lane 与优先级堆只在进程内,可从 `urls` 重建。
8. **`urls` 是唯一 frontier 持久化表。** `topic_frontier_states`、`frontier_attempts` 删除;执行历史从此只有日志。
9. **FTRL 权重 = 内存单份原地更新 + 磁盘单文件。** 多轮训练后落盘一次,tmp+rename 原子替换,frontier-loop 单写者。
10. **所有 topic/priority 分数夹 0-100。**

目标流程:

```text
HTML page captured
  -> 抽取 a/img/script/link/iframe 候选 + urljoin        (现状已具备)
  -> hard gate(绝对拒:危险/不可抓,不参与概率)
  -> 规则分 + FTRL 分,夹 0-100
  -> 概率准入:>=T 必入;[L,T) p=(score-L)/(T-L),受每页概率名额限制;<L 丢弃
  -> 入 urls 表(四元组身份不变)
  -> 使用本批 INSERT 前持久快照标记 EXISTING_UNFETCHED / NEW / EXISTING_FETCHED
  -> 过滤可训练 a[href],选择最高非空类
  -> 读取一份三类概率的 generation 快照,只做一次概率门;失败不降级
  -> 在该类内按分数加权抽 <=1 个 fast-feedback
  -> lane 容量/重复检查 -> 锁内预登记 pending snapshot -> 发布 fast id
  -> fast lane 优先弹出,很快抓取
  -> 本次目标响应是 HTML 且 pending attempt token 命中 -> 页面主题分 -> reward -> FTRL 原地更新
  -> 其余情况一律不训练,丢弃 pending
```

---

## 2. 当前实现现状(经代码核查)

> **历史快照说明**:本节记录 2026-07 重构前的代码状态,其中的文件与行号引用(如 exploration.py)已随重构失效,仅作决策背景保留;现行事实见 `docs/g2-topic-frontier-loop.md` 与 `docs/candidate-discovery-learning1.md`。

### 2.1 已实现、直接复用(不要重做)

- 抽链选择器与 `urljoin`:`candidate_discovery/pipeline.py:155-162`。
- `apply_hard_filters` + `score_candidate` + `predict_expected_reward`,priority = max(0, round(rule + ml×20)):`pipeline.py:194-211`。
- hashed 稀疏特征,维度 2^22:`candidate_discovery/features.py:11`。
- pending cache 三重淘汰(TTL/全局/域):`candidate_discovery/pending.py`。
- **训练骨架已在**:抓取成功 → pop pending → 命中才 `update_expected_reward`,miss 不训练且无任何回退(`application/frontier_run_state.py:102-109`);失败与 parked → discard(`:82`,`:138`)。全仓库唯一训练入口就在这里。
- capture 结果已带 content_type:`capture/base.py:13`;requests 与 playwright 两条路径都填充(`requests_capture.py:46-55`)。
- retry/revisit 判定已从 `urls` 自身的 `last_attempted_at/last_success_at/last_http_status/consecutive_failures` 推导(`frontier_projection_builder.py:28-35`),**不依赖** `topic_frontier_states`——这使 §7 的表删除可行。

### 2.2 真实差距(即 v2 施工范围)

1. 准入是"按分排序 + `accepted[:accepted_per_page_limit]` 截断"(`pipeline.py:215-218`),不是概率准入。
2. 训练抽样池含 soft/hard rejected(`exploration.py:87-98`),且 **probe 并不在队首**:probe 的 `priority_score=10_000` 只映射到排序因子 `path_priority`,排在 topic_score、branch_yield、uncertainty 之后(`scheduler/frontier_strategy.py:50-58`,`application/frontier_projection_policy.py:126-141`);再叠加堆按 url-id keyset 低水位 refill(`frontier_runtime_queue.py:175-198`),probe 等待时间无界,而 pending TTL 只有 3600s——**现学习闭环在实践中基本失效**。(v1 称现机制为"低概率探索"有误:`probe_probability=0.9`。)
3. 特征在 ingest 时就 put,与队列位置无关(`pipeline.py:258-264`)。
4. 现有 reward 是 capture 状态 + 存量代理(`application/frontier_feedback.py:11-26`),不是页面主题分;**页面级主题打分器不存在**。
5. 资产后缀被 hard reject(`hard_filters.py:72-73`);且两条 capture 路径都只持久化主 HTML(playwright 子资源仅为渲染瞬时经过,`playwright_capture.py:87`)——归档回放确实没有本地资产。
6. robots:评估链路存在(`frontier_gate.py:23-31`、`frontier_robots_policy.py`)但 `fetch_robots_txt`(`scheduler/robots.py:95`)无任何调用方,robots body 只能人工塞进 apex `notes_json`——机器基本空转。
7. FTRL 纯内存:`MODEL = HashedFtrlModel()` 模块级全局(`ai/online_model.py:48`),重启归零,多进程各一份互不同步。
8. 分数无上界:`hit_score = max(0, sum(breakdown))`(`topic_link_scorer.py:81`),默认权重最高 120。
9. `topic_frontier_states`/`frontier_attempts` 仍是持久层核心,消费方约 12 处(§7 清单)。
10. 缺本地安全 gate(localhost/内网 IP/凭据 URL/控制字符/畸形百分号编码)。

---

## 3. 目标架构

### 3.1 持久化边界

只持久化:

```text
urls(现有四元组表原地加列,身份/去重/ingest_discovered_url 全不动):
  state VARCHAR(16) NOT NULL DEFAULT 'queued'
                                       -- 实施修正:字符串词表替代原计划的 SMALLINT 0-3,直读直写;
                                       -- 运行态 queued/fetched/failed + 操作员覆盖态
                                       -- pending_human/suppressed/retired(配套 suppression_reason 列)。
                                       -- 实施修正(2026-07,取代下两行原计划):inflight 最终落地为
                                       -- 持久 CAS 租约(state='inflight'+last_attempted_at,
                                       -- frontier_repository.py:90),unsafe POST 另有终态 post_completed;
                                       -- 过期 GET/replay-safe POST 租约可恢复。原计划的
                                       -- "inflight 只在内存(_inflight set)" 未被采用。
  score INTEGER NOT NULL DEFAULT 0     -- 0-100 优先级分
  topic_score INTEGER NOT NULL DEFAULT 0
  uncertainty INTEGER NOT NULL DEFAULT 100
captures / artifacts:现状不变(资产 bytes 走 content-addressed artifact)。

单个模型权重文件(§3.4),不在数据库里。
```

不再持久化:`topic_frontier_states` 全表、`frontier_attempts` 全表、score_breakdown、feature_log、source-target 边、全量 outlinks、候选特征、decision audit、rejected URL 行、kind。

### 3.2 urls 迁移(基于现表加列,不重建)

1. `ALTER TABLE urls ADD` 上述 4 列。
2. 回填:JOIN `topic_frontier_states`(crawl_status→state 映射:queued/retry→0,revisit→1,其余按语义;priority_score/topic_score/uncertainty 夹 0-100)。
3. 改写全部读写点(§7 清单)。
4. `DROP TABLE topic_frontier_states, frontier_attempts`。
5. 索引:`CREATE INDEX ix_urls_frontier ON urls (state, score DESC) WHERE state = 0;`
   仅服务统计与重建。**refill 保持现有 url-id keyset 分页 + 内存堆排序设计**(避免热行扫描与饥饿),不改为 `ORDER BY score DESC` 全表方式。

实施修正(2026-07-06):实际落地走仓库的 `0099_final_schema` 全量建表 DDL 流水线——模型定义原地改写,**没有增量 ALTER,也没有回填**,旧 `topic_frontier_states` 数据随 schema 重置直接废弃(与"执行历史只剩日志"同级的知情取舍)。索引落地为普通复合索引 `ix_urls_state_score (state, score)`,非 partial DESC 形式;"仅服务统计与重建、refill 走 keyset 分页"的约束不变。

### 3.3 运行时队列

现有 `RuntimeFrontierQueue`(堆 + keyset refill + `_seen`/`_inflight`,`application/frontier_runtime_queue.py`)保留,新增 fast lane:

```python
self.fast_lane: deque[int] = deque()          # 存 frontier_id(现实现中即 url id,
                                              #  frontier_projection_builder.py:105)
def push_front(self, frontier_id: int) -> bool:
    # 已在 _seen/_inflight 则 False;否则 appendleft 并登记 _seen
def pop(self):
    # fast_lane 优先,其次堆
```

实现要点:fast lane 弹出后仍走既有"重投影 + `is_executable` 复查"路径——**插队不豁免限速与域压制**。崩溃语义:fast lane 与 pending 一起丢,URL 留在 `urls`,以后照常抓,只是不训练。

实施修正(2026-07-06):落地为独立的 `FastFeedbackLane`(FIFO,容量 256),`push` 只查 lane 自身成员——**不查队列 `_seen`/`_inflight`**(pipeline 层拿不到 runner 的队列实例,不为此引入耦合)。因此同一 id 可能同时在 lane 与堆中登记,由"弹出后 `is_executable` 复查"兜底:后到的副本按 stale 丢弃,代价一次多余投影。弹出时若 id 已 inflight 则直接丢弃不回排——并发中的那次抓取会照常消费 pending 并训练。

### 3.4 FTRL 单文件持久化

- **内存:单份,原地更新,锁内读写——现状即是(`ai/online_model.py:20-37`),训练与推理天然都用最新权重,不改。** FTRL 是逐样本稀疏更新(每次约 30 个键),无需训练前/后双缓冲。
- 文件格式(小端,元数据内嵌,无 sidecar):

```text
header: magic 'WAFT' | format_version u16 | hash_dim u32
      | alpha f32 | beta f32 | l1 f32 | l2 f32
      | update_count u64 | feature_count u32
body:   feature_count × (idx u32, z f32, n f32)      # 每特征 12 字节
```

  10 万特征 ≈ 1.2MB,100 万 ≈ 12MB;stdlib `struct`/`array` 实现,不引新依赖。
- 读:进程启动 `load(path)`;文件不存在,或 magic/format/hash_dim/超参不匹配 → 从零开始(符合"可丢失"语义)。
- 写:每 `model_save_every_updates`(默认 200)次 update 保存一次,外加 frontier-loop 正常退出时一次;先写 `<path>.tmp` 再 `os.replace` 原子替换——磁盘静止态永远只有一个文件,崩溃不会写烂唯一副本。
- **单写者**:全仓库唯一训练入口在 `frontier_run_state.py:109`,只有 frontier-loop 进程保存;其余进程(API 等)只在启动时读。约束:不得同时跑两个 frontier-loop(last-writer-wins 会互相覆盖)。
- 哈希维度保持 2^22。

---

## 4. 准入与评分

### 4.1 分数夹 0-100

`topic_link_scorer.py:81` 的 hit_score 夹 `min(100, ·)`;pipeline 的 priority_score 同样夹 0-100。`uncertainty = 100 - min(hit, 100)` 本就按 100 刻度,无需改。

### 4.2 概率准入(替代 min_admit_score 硬阈值与 topK 策略)

```python
def admit_probability(score: int, *, threshold: int, floor: int) -> float:
    if score >= threshold:
        return 1.0
    if score < floor:
        return 0.0
    return (score - floor) / (threshold - floor)
```

- 默认 `admit_threshold=60`,`admit_floor=20`。
- **≥T:全部入表**(不占概率名额;仅受 `page_admit_safety_limit`(默认 300)这一纯粹的病态页保护)。
- **[L,T):按 p 抽,且每页最多 `probabilistic_admit_per_page`(默认 2)个**——低分行是永久落盘的,必须限量。(实施注记:该段按随机顺序抽签消耗名额——若按分数顺序,名额会集中在 T 下沿,低分尾部被重新截断,§5.3 反对 min_score 的同一理由在这里同样成立。)
- **低分探索由此天然存在**:概率入表的低分 URL 仍可进入自己的 fast-feedback 历史类；最高非空类通过该类概率门后，同类内以权重下限 1.0 加权抽样(§5.3)，因此低分样本不会再被 min-score 截断。硬优先级会改变不同历史类之间的采样占比，三类概率必须单独观测和热调，而不能再描述为一个无差别混合池。
- **冷启动可行**:无 profile 时分数集中在 15-45,概率通道保证每页仍有少量入表,闭环能启动(v1 的硬阈值 60 会导致第一天零 admission、训练死锁)。
- hard gate 拒绝的 URL **不参与概率**,绝对不入表。

### 4.3 hard gate 与 soft penalty

hard gate(绝对拒):

```text
现有:非 http(s) scheme、missing-host、超长 URL、query 爆炸、路径重复、
     auth/utility/trap 路径 token
新增:localhost / 环回 / 内网 / link-local / metadata IP、
     带凭据的 URL、控制字符/NUL、畸形百分号编码
```

soft(只降分/只作特征):

```text
nofollow:从 soft reject 降为小惩罚
search 结果页:从 hard reject 改为强惩罚
tracking/session 参数:照旧 normalize + canonical 去重
中等长度/中等 query 数/轻度路径重复:惩罚
```

### 4.4 静态资产(没有 kind 列)

- **admission 时**:`path.endswith(asset_suffixes)` 后缀预判(纯函数现算,不落盘)→ `score = clamp(source_page_score − asset_cost_penalty, 0, 100)`(默认惩罚 10),走同一概率准入。效果:高分页面的资产 ≥T 全收(在题页面归档完整),低分页面的资产进概率通道限量收。
- **执行时**:所有 URL 统一 GET;**处理路径由响应 content-type 决定**——非 HTML → `store_artifact(bytes)` + capture 行,跳过解析/抽链/save_data/主题打分;是 HTML → 完整流水线。判断以响应为准:无后缀的伪装资产、返回 HTML 的"资产 URL"(错误页)都自愈,预判错了也不产生错误处理。
- **训练**:fast-feedback 挑选时按后缀现算排除资产;即便漏网被选中,训练门(content-type 非 HTML 不训练)兜底,丢 pending 即可,无害。
- **回放**:经 `replay_urlkey_capture_index` 按 URLKEY 关联(现机制)。
- **实施修正(2026-07-06)**:`scheduler/path_heuristics.py` 原本把资产后缀分类为 `non-html-asset` 投影压制,导致入表资产永不执行——本清单(§6)当初漏列该文件。已修复:asset 类只降排序(priority −40),不再压制;后缀判定统一复用 `url-filter-policy.json` 的 `asset_suffixes` 单一真相源(消除本地表含 .pdf、缺字体/媒体的分叉;`.pdf` 现按普通链接打分)。另:browser tier(escalation)抓到的非 HTML 现以 `response.body()` 原始 bytes 归档(此前是 Chromium DOM 包装),且 content-type 缺失不再回退 `text/html`。
- 已知取舍(知情决策):事后经队列抓到的资产可能与页面捕获时刻的版本不一致或已 404。

---

## 5. fast-feedback 训练:现状 + 差异

### 5.1 已实现语义(保持不动,只加测试钉住)

pop 命中才训练 / miss 不训练且无回退 / 失败与 parked discard / TTL 与容量淘汰。
(`frontier_run_state.py:102-109`、`:82`、`:138`;`pending.py:54-75`)

### 5.2 现行实现要点

1. **持久历史快照**：`UrlOperationPool.flush_with_history` 对 canonical URL 身份执行批量 `INSERT ... ON CONFLICT DO NOTHING RETURNING`；只有被本次语句实际插入的 identity 是 `NEW`，冲突 identity 按返回行的既有 `last_success_at` 分为另外两类。因此两个 worker 并发提交同一 URL 时，冲突方不会也被误标为 `NEW`。
2. **三类硬优先抽样池**：只保留本批已入表、accepted、具有正数持久 id 和非空 feature vector 的普通 `a[href]`；严格按 `EXISTING_UNFETCHED > NEW > EXISTING_FETCHED` 选择最高非空类。
3. **单次概率门**：一个页面只读取一次不可变 generation 快照，并且只对最高非空类抽一次；失败即结束，不访问低优先级类。同类内才使用带 1.0 下限的加权蓄水池。
4. **原子发布**：`FastFeedbackLane.push(..., prepare=...)` 持锁运行 `PENDING_TRAINING_FEATURES.put`，拿到 attempt token 后才发布 ticket；lane 满、重复或 pending 冲突不会留下新 snapshot。每页最多一个 ticket。
5. **唯一训练门**：本次目标抓取必须返回 HTML、携带整数 `page_topic_score`，并且相同 attempt token 仍命中 pending；否则丢弃，不产生负例。reward 只来自这次立即抓取，不回放历史 reward，也不使用预测伪标签(§5.4)。

改名与紧凑化顺带做:`PendingProbeFeature→PendingTrainingFeature`、`PendingProbeFeatureCache→PendingTrainingFeatureCache`、`PENDING_PROBES→PENDING_TRAINING_FEATURES`;`x` 从 `dict` 改 `tuple(sorted(int(fid) for fid in x))`(特征值恒 1.0)。

### 5.3 `choose_fast_feedback`

```python
def choose_fast_feedback(
    admitted: Iterable[UrlCandidate],
    *,
    probabilities: FastFeedbackProbabilitySnapshot,
    rng: random.Random,
) -> FastFeedbackDecision:
    eligible = [c for c in admitted if trainable(c)]
    groups = partition_by_fast_feedback_class(eligible)
    target_class = first_non_empty(
        groups,
        order=(EXISTING_UNFETCHED, NEW, EXISTING_FETCHED),
    )
    if target_class is None:
        return decision("no_eligible")
    probability = probabilities.probability_for(target_class)
    if rng.random() >= probability:        # 只抽这一次；不降级
        return decision("probability_rejected", target_class)
    selected, total = None, 0.0
    for c in groups[target_class]:
        weight = max(1.0, float(c.score.priority_score))   # 下限 1:低分样本可被抽中
        total += weight
        if rng.random() < weight / total:  # k=1 加权蓄水池(Chao)
            selected = c
    return decision("selected", target_class, selected)
```

**注意：历史类只控制采样，不进入规则分、FTRL feature 或 reward。** selector 没有
`min_score`；加上它会让概率准入带来的低分样本永远得不到训练，原样恢复截断偏差。
不可训练候选在分组前过滤，所以高类中的资源节点、临时 id 或空向量不会遮蔽低类；
但最高可训练类的概率失败绝不降级。

### 5.4 reward：只使用立即抓取的目标结果

`scoring/topic_page_scorer.py` 对本次抓回的目标 HTML/readable text 输出 0–100；
`shaped_training_reward` 再组合页面质量和可见子链接 hub credit：

```python
page_score = score_topic_page(html, profile)     # 0-100
topic_reward = 1.0 if page_score >= 70 else 0.4 if page_score >= 40 else 0.0
reward = max(topic_reward * quality_factor, hub_credit)
# fetch 失败:不训练(pending 已在 record_failure 中 discard)
```

该 reward 只配对发布 ticket 后立即执行的目标抓取及其 prediction-time snapshot。
持久库中的旧 capture reward 不会被重放到新链接上下文，旧预测与当前预测也不会被
加权平均成训练标签。三类历史状态和三类概率只决定采样，不调用 FTRL update，也不增加
calibration evidence。

### 5.5 pending 参数收紧

`max_pending_training_features=1024`、`pending_training_ttl_seconds=300`。pending 只按全局
容量和 TTL 管理，不按域保存配额；fast lane 使正常消费延迟保持短暂，进程重启时允许
连同 ticket 一起丢失。

---

## 6. 代码修改清单(按文件)

### 6.1 `config/url-filter-policy.json` / `candidate_discovery/config.py`

新增:

```yaml
admit_threshold: 60
admit_floor: 20
probabilistic_admit_per_page: 2
asset_cost_penalty: 10
page_admit_safety_limit: 300        # 纯病态页保护,非策略
fast_feedback_probabilities:
  existing_unfetched: 0.9
  new: 0.9
  existing_fetched: 0.9
max_pending_training_features: 1024
pending_training_ttl_seconds: 300
# model_save_every_updates:实施修正——落地为 settings 项 frontier_model_save_every_updates(默认 200),不在本 JSON 中
```

静态 JSON 提供启动值；运行时通过 `GET/PATCH /api/frontier/fast-feedback-policy`
读取或部分更新三类概率。controller 在锁内先校验、合并并构造完整不可变 snapshot，
再一次替换引用并递增 `generation`。每个页面只读取一次 snapshot，因此并发 reader
只能看到完整旧代或完整新代；非法 partial update 保持原代不变。该 controller 明确是
单进程易失控制面，响应携带 `scope=single_process_memory` 与 `persistent=false`；它不宣称
跨 API/crawler 进程广播或重启持久化。多进程部署必须逐个更新实际执行 selector 的进程，
或修改静态 JSON 后统一重启。

删除:

```text
probe_probability
probe_candidate_pool_limit / probe_rejected_pool_limit / probe_hard_rejected_pool_limit
hard_rejected_weight_multiplier / soft_rejected_weight_multiplier
accepted_per_page_limit             # 由 page_admit_safety_limit 接替
max_pending_probe_features / max_pending_per_domain / pending_ttl_seconds  # 改名收紧
```

(v1 的 `min_admit_score`、`fast_feedback_min_score`、`fast_feedback_only_html`、`persist_feature_log`、`persist_score_breakdown`、`robots_admission_enabled`、`asset_inherit_source_topic_score` 全部不再需要:前两者被概率准入与无-min-score 抽样取代,持久化开关随表删除而无意义,robots 无开关直接删,资产继承是固定规则。)

### 6.2 `scoring/`

- `topic_link_scorer.py:81`:hit_score 夹 0-100。
- `topic_page_scorer.py`:**新建**(§5.4)。

### 6.3 `candidate_discovery/`

- `hard_filters.py`:资产后缀不再 reject(改由打分处理);nofollow 降级为惩罚;search 改强惩罚;新增本地安全 gate(§4.3)。
- `fast_feedback.py`：三类 hard-priority selector、单次概率门和同类 weighted reservoir(§5.3)。
- `fast_feedback_policy.py`：三类概率的 immutable generation snapshot、原子热更新 controller。
- `pending.py`:改名 + tuple 紧凑化。
- `pipeline.py`:`_accepted_candidates` topK → 概率准入(§4.2)；每页读取一个概率 generation，并用 `push(..., prepare=...)` 原子发布 pending/ticket。
- `script_runtime/url_pool.py`、`context.py`：用 conflict-safe `INSERT ... RETURNING` 判定本批实际新行，flush 后把真实 id 与 `FastFeedbackClass` 回填候选。
- `frontier_gate.py`:只留 apex banned/paused gate(robots 部分删除)。
- `types.py`:不加 kind/trainable/expand_links(v1 的 §7.2 作废)；`FastFeedbackClass` 只表示 INSERT 前持久历史，不进入模型特征。

### 6.4 `application/` 与 `ai/`

- `frontier_runtime_queue.py` + `frontier.py`:fast lane(§3.3)。
- `ai/online_model.py`:增加 `save(path)`/`load(path)`(§3.4)。
- `frontier_run_state.py`:record_* 只更新 urls 列(不再写 TFS/attempts);训练门加 content-type 判断;reward 换 §5.4。

### 6.5 `scripts/system/baseline_script_base.py`

- 执行侧 content-type 分流:非 HTML → `store_artifact` + capture 行后直接返回,跳过解析/抽链/save_data/打分。
- `ensure_topic_frontier_state` 改写为 urls 列 upsert(随 §7 迁移)。

---

## 7. 大迁移:urls 合并 + 双表删除(单独一个 PR)

消费方改写/下线清单(约 12 处,已逐一核实):

```text
改写:candidate_discovery/pipeline._ensure_topic_frontier_state
     scripts/system/baseline_script_base.ensure_topic_frontier_state
     application/frontier_run_state.py(record_* 只写 urls)
     application/frontier_projection_builder / _service / _policy / _repository
     api/routes_overview.py(计数改源)
     cli seed-topic --reset(改为 UPDATE urls 重置 state/score)
下线:api/routes_frontier.py 的 attempt 端点
     application/frontier_attempt_audit.py
     application/topic_frontier_learning_payloads.py
     site_ai/generation_inputs.py 中的 attempts 输入(换源或砍掉)
```

步骤:加列 → 回填 → 改写读写点 → 删表(§3.2)。执行历史从此只有日志——知情取舍。

## 8. robots 全删清单

```text
整文件删除:scheduler/robots.py
           application/frontier_robots_policy.py
           tests/unit/test_robots_policy.py
           scheduler/sitemaps.py + tests/unit/test_sitemaps.py   # 无调用方死模块,顺带清理
编辑:candidate_discovery/frontier_gate.py       # 只留 banned/paused
     application/frontier_projection_builder.py # evidence / next_eligible / disallowed 压制
     application/frontier_projection_policy.py
     application/frontier_types.py              # robots_policy_evidence 字段
     application/frontier_run_policy_evidence.py
     scheduler/frontier_strategy.py             # robots_policy 块及序列化
测试:test_candidate_discovery / test_frontier_runner / test_frontier_run_payloads 相关断言
文档:g2-topic-frontier-loop.md、candidate-discovery-learning1.md(随实现更新)
```

行为损失(知情):robots 的 crawl-delay/request-rate 提示消失。实施修正:`scheduler/rate_limits.py` 也一并删除——审计发现它零调用方,从未真正限速;保留只会假装有礼貌层。

## 9. 测试计划

1. **概率准入**:≥T 全入;<L 不入;[L,T) 注入 rng 验证概率与每页名额上限;hard gate 不参与概率;safety limit 只在病态页触发。
2. **分数夹紧**:scorer 与 priority 均 0-100。
3. **资产**:后缀候选按父页分−惩罚入表;抓到非 HTML 只存 artifact、不抽链、不训练;伪装资产返回 HTML 时走完整流水线(content-type 自愈)。
4. **fast-feedback**:三类齐全时严格选择 `EXISTING_UNFETCHED`，缺少它时 `NEW` 胜 `EXISTING_FETCHED`；跨类权重不能越级。只对最高非空可训练类抽一次概率门，失败不降级；每页 ≤1，无 min_score。
5. **generation 热更新**:partial update 原子校验；并发 reader 只能看到完整旧代或新代；一次页面决策的三类概率与诊断 generation 不混代。
6. **训练门**:pending miss/过期不训练;content-type 非 HTML 不训练；历史 reward 和预测平均都不能调用 update，只有立即抓取目标的 HTML reward 可训练。
7. **fast lane**:pop 优先于堆;插队仍过 `is_executable`;崩溃后从 urls 重建、不训练。
8. **模型文件**:save/load 往返一致;header 不匹配从零开始;每 N 次落盘;tmp+replace 原子性(写一半的 tmp 不污染主文件)。
9. **urls 迁移**:5 列读写;全仓库无 TFS/attempts 引用;seed-topic --reset 新语义。
10. **robots 删除**:frontier_gate 只看 banned/paused;全仓库 grep 无 robots 引用。
11. **现状钉住**(防回归,今天已通过):相对 URL 先 urljoin;`https://#x`、`http:///a` 真 missing-host 拒绝;pending 命中才训练。

## 10. 分阶段落地

- **P1 文档收敛**(本文;删除坏的 `webarchiver-fast-feedback-doc-full.patch`)。✅ 已完成。
- **P2 训练通道最小改造**:pending 改名与收紧、admitted-anchor 抽样、INSERT 前历史分类、原子 pending/ticket 发布、fast lane、content-type 训练门。
- **P3 准入与过滤**:分数夹 0-100、概率准入、hard/soft gate 重划(含本地安全 gate)、资产打分入表 + 执行侧 content-type 旁路存储。
- **P4 学习闭环**:`topic_page_scorer` 新建、reward 切换、FTRL 单文件持久化。
- **P5 持久化大迁移**(单独 PR):urls 加列回填、TFS + frontier_attempts 删除、12 处消费方改写、robots + sitemaps 全删。

每阶段 `make test` 全绿后再进下一阶段。

## 11. 最终不变量

```text
hard gate URL 永不入 urls;score<L 不入;[L,T) 概率入且每页限额;>=T 全入。
可训练类硬优先级恒为 EXISTING_UNFETCHED > NEW > EXISTING_FETCHED。
每页只对最高非空类读取同一 generation 并抽一次概率门;失败不降级。
每页最多 1 个 fast-feedback HTML 训练样本;pending snapshot 与 lane ticket 原子发布。
pending 不落盘、可丢失;miss/过期 => 不训练;无 URL-only 模型。
训练只对该 ticket 立即抓取且 content-type 为 HTML 的目标结果。
历史 reward 不重放;历史/当前预测不生成伪标签;三类状态和概率本身不训练。
非 HTML 响应只存 artifact:不解析、不抽链、不打分、不训练。
处理路径由响应 content-type 决定;库中没有 kind 列。
urls 是唯一 frontier 持久化表;无 topic_frontier_states、无 frontier_attempts、
无 score_breakdown/feature_log 落盘。
运行时队列与 fast lane 可丢失,可从 urls 重建。
模型 = 内存单份原地更新 + 磁盘单个权重文件;多轮一存;单写者;可丢失重学。
所有 topic/priority 分数 0-100。
全仓库无 robots/sitemaps/rate_limits 逻辑;礼貌层待真实需求出现再建。
```

已知取舍(均为知情决策):事后抓取的资产可能与页面捕获时刻版本不一致或 404;执行历史只剩日志;不得并行运行两个 frontier-loop(模型文件单写者)。

一句话:

> 主线二只训练“按 `EXISTING_UNFETCHED > NEW > EXISTING_FETCHED` 选出的一个链接、立即抓回来确实是 HTML、且相同 attempt snapshot 仍在内存里”的目标；三类概率只决定该页是否采样，不制造标签；除此之外的一切只做抓取、按 content-type 存储和状态更新。
