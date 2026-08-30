# 主线二代码修改执行方案

> 设计真相：`docs/learning-link-value-and-adaptive-frontier-design.md`  
> 状态：**production 与 benchmark authority 机制已落地；真实数据、F0、sealed replay 与 Gate A–E 尚未执行**  
> 基线：fresh PostgreSQL 18、唯一 `0001_fresh_schema`、当前 policy `mode: disabled`  
> 证据边界：尚无真实 train/validation/frozen-test 数据或 sealed replay；本机 PostgreSQL 18.6 临时测试环境已取得
> fresh schema/status/readiness、事务 settlement、learning feedback 与 adaptive frontier 并发组合证据，但这不是 production
> rollout 证据，也不改变当前 `mode: disabled`。  
> 信任边界：sealed 机制只在受信代码和 registry/authority 假设下证明后续内容绑定；同一 OS identity 仍可在
> `prepare-sealed` 前读取或替换 fixed gold/frozen-test。真实 unseen-label 时序与权限隔离尚需独立 OS principal、sealed
> service，或只在 durable output/final receipt 后释放解密能力的独立 key authority。  
> 实际偏差：原计划要求先用项目数据通过 F0，再改 production；实际先完成了机制代码，但保持 disabled，未进入 rollout。

本文件同时保留原工作包设计和当前实施台账。正文中的未来式步骤描述工作包原始验收意图；当前事实以本节状态矩阵、
第 17 节清单和 as-built 文档为准。

| 工作包 | 当前状态 | 准确边界 |
|---|---|---|
| WP-00 | 数据未完成；freeze 机制已实现 | path-only raw authority 已实现；真实 windows、slice、数值门与 receipt 未冻结 |
| WP-01 | 机制已实现；F0 未执行 | producer/F0 evaluator/可信同进程吞吐已实现；没有真实数据，F0 未运行、未通过 |
| WP-02 | 机制已实现；PG 已实证 | PostgreSQL 18.6 fresh migration/schema/status/readiness 与完整 sweep round facts 已通过临时环境实测 |
| WP-03 | 机制已实现 | value/trust/fixed-point、urgency、threshold、strict policy primitives 与聚焦测试存在 |
| WP-04 | 机制已实现 | coordinator singleton、三族 ensemble/checkpoint、bounded read-only RPC 已接线 |
| WP-05 | 机制已实现 | immutable page features、label authority、provider contract 与训练重建路径已接线 |
| WP-06 | 机制已实现 | SDK X/Y、private codec、complete helper 与 bounded summaries 已接线 |
| WP-07 | 机制已实现 | HTML/link features 与 asset scorer 分流；当前 disabled 不产生活跃 scoring 决策 |
| WP-08 | 机制已实现；PG 已实证 | known-COMMIT feedback、root rollback cancel、实际 COMMIT 后 ACK loss/COMMIT-unknown 均有真实 PG 组合证明 |
| WP-09 | 机制已实现 | normal admission、fast override 与 unified persistence 已接线 |
| WP-10 | 机制已实现；PG 已实证 | multi-session/thread safe-prefix、fixed-tail rollover、policy version/full-fact CAS 与 stale-writer 阻断已有真实 PG 组合证明 |
| WP-11 | 机制已实现；rollout 未执行 | review/status、single-use sealed authority、typed trace 与 fail-closed dossier 已实现；production harness、真实 dossier 与 Gate A–E 未完成 |

PostgreSQL 实证使用本机 `5432` 端口的 PostgreSQL 18.6，并为本轮创建隔离的临时 database/role；它不是 production
数据库，也不授权 activation。SQLAlchemy 路径使用 `postgresql+psycopg://` 测试 DSN，直接 psycopg/bootstrap 路径使用
`postgresql://` 测试 DSN，并显式提供临时 owner role。命令结果如下；这些命令的测试集合存在重叠，数字不得相加为总用例数：

| 命令类别 | 代表命令 | 结果 |
|---|---|---:|
| fresh migration/schema/status | `pytest -m integration tests/integration/db/test_schema_status.py` | 21 passed |
| schema readiness | `pytest -m integration tests/integration/db/test_schema_readiness.py` | 2 passed |
| DB + PostgreSQL execution-gate integration | `pytest -m integration tests/integration/db tests/integration/execution_gates/test_postgres_gate.py` | 70 passed |
| adaptive frontier + learning + matcher PG 组合 | `pytest -m integration tests/integration/application/execution/frontier/test_runner.py tests/integration/application/execution/frontier/test_learning_postgres_composition.py tests/integration/application/learning/test_keyword_matcher.py` | 13 passed（frontier 7 + transaction proof 4 + matcher 2） |

PG 组合中的 4 个 transaction proof 分别覆盖：known-COMMIT 持久 discovery 后 feedback；root rollback 同时撤销 shared persist
并 cancel reservation；数据库实际 COMMIT 后模拟 ACK 丢失，以 COMMIT-unknown readback 恢复 durable success 但不发布学习反馈；
多 session/thread 乱序完成只推进 contiguous safe-prefix，并联合证明 fixed-tail rollover、policy version/full-round-fact CAS 与
stale writer fail-closed。2 个 matcher proof 覆盖 durable generation 的跨 session 可见性与 immutable snapshot 原子切换。其余 PG frontier 测试覆盖 ID 顺序、inactive exclusion、fresh singleton 全 facts、same-version restart、
soft skip 不改 attempt/suppression、超过 fixed tail 的 URL 等待下一轮，以及 incompatible policy 显式开启新轮。

独立的 `pytest -q tests/unit/g2_benchmarks` 当前为 `253 passed`；它是 benchmark authority 机制回归，不是 PostgreSQL、
真实 F0、sealed replay 或 rollout gate 证据。

## 1. 完成定义

完成后系统应具备：

```text
页面人工/LLM标签
→ PageDirectModel
→ HTML link direct + one-hop expansion 双头预测
→ 默认完整 helper：target admission + normal admission + fast override + 单一 URL persist
→ 主进程唯一 LearningRuntime singleton
→ package 通过只读 ctx.learning batch RPC 预测
→ known-COMMIT direct/one-hop expansion 更新
→ get_url_states 持久 nullable one_hop_score，NULL=未知、0=无一跳价值
→ ID 升序 scan + 动态 fetch urgency 软门
→ sweep_state 持久 fixed_tail / threshold_round / urgency_policy_version
→ 重启复用同一轮 scheduler facts
→ 完整轮结束后有界调整下一轮 threshold
```

机制与 activation 必须保持：

- 当前 policy 未切换前 production learning 继续准确显示 disabled；disabled 不得被解释为机制不存在。
- canonical URL validity、target package admission、显式 blacklist/suppression 和 learning 分离。
- URL identity、cursor safe-prefix、operation settlement 和 recovery 语义不退化。
- learning 完全不可用时 package execution 仍能完成。
- 默认完整 helper 内所有最终 admitted URL 共用一个 `DirectUrls` 持久化路径。
- 默认 helper 每次调用最多选择一个 fast URL；不增加 operation-global 多调用强制状态机。
- fast lane、RPC request、FeatureVector、ticket 和一跳 frame 都有严格数量/字节上限。
- 不引入持久优先队列、link sample ledger、admission audit ledger、完整 edge graph或无限训练轨迹。
- 不增加 URL admission reason、propensity、model generation 等持久字段。
- `score/topic_score/uncertainty` 继续是 SMALLINT；只增加 nullable SMALLINT `one_hop_score` 保存当前 E1 估计，`NULL` 与 `0` 分离；learning/scheduler 公式边界 clamp 到 `0..100`。
- exploration 只训练一跳 direct-child value，不递归传播 expansion，也没有 `γ`。
- 网络失败、超时和限速不作为 D/链接模型负样本，也不进入 urgency backoff。
- ordinary sweep 不设置每轮 URL 数量预算；threshold controller 只调节目标比例。
- fresh 项目直接修改 `0001_fresh_schema`，不写 upgrade/backfill/compat migration。

## 2. 总体依赖图

```text
WP-00 当前事实、数据集与 baseline
  └─ WP-01 离线可行性原型与 F0 gate

原计划条件：F0 通过（实际未执行）
  ├─ WP-02 fresh schema / scheduler durable facts
  ├─ WP-03 value / urgency / policy primitives
  ├─ WP-04 coordinator learning singleton + IPC + model families
  └─ WP-05 page features / labels / LLM provider

WP-03 + WP-04 + WP-05
  └─ WP-06 SDK/context/private codec/default complete helper contract

WP-06
  └─ WP-07 HTML/asset split、feature extraction、shadow scoring

WP-02 + WP-04 + WP-07
  └─ WP-08 fast-feedback direct + one-hop expansion training

WP-07 + WP-08
  └─ WP-09 normal admission + fast override + unified persistence

WP-02 + WP-03 + WP-09
  └─ WP-10 adaptive ID-sweep gate

WP-05 + WP-08 + WP-09 + WP-10
  └─ WP-11 review UI、rollout、最终证据与文档收敛
```

原计划要求核心 benchmark 不在最后一个工作包才首次出现，并由 F0 在 schema/SDK/runtime 改造前决定
direct/one-hop expansion/admission/urgency 是否值得继续。实际实施顺序已经偏离这一要求；偏差不能追溯性改写成通过，
只能靠保持 disabled、补齐真实数据并从 F0 开始执行 activation gates 来控制风险。

## 3. WP-00：冻结实施前现状、数据与验收口径

### 3.1 实施前事实（历史基线）

以下是制定本计划时要求确认的旧基线，不是当前 as-built 描述：

- production learning 当时为 disabled；
- public SDK surface 当时只有旧 request/result，不包含 learning prediction、FeatureVector 或 page reward；
- default `can_admit_url()` 当时为 exact `True`；
- 中央持久路径当时是 canonicalize → route target package → `can_admit_url` → persist；
- default discovery 当时把 HTML/asset URL 压成裸 `UrlCandidate`，未使用已有 link text/DOM extractor；
- frontier 当时只按 ID 选择，score/topic/uncertainty 不参与选择；
- `sweep_state` 旧 schema 只有 cursor/start；
- `get_url_states` 旧 schema 没有独立 E1 投影；
- 页面 label 旧路径会修改 URL score，并让 irrelevant 直接 suppression；
- training export 旧路径从被标签修改后的 URL state 构造 X，存在泄漏；
- score API/DB 当时允许 SMALLINT，而不是 `0..100` 写入合同；
- operation 已在 disposable child process 中运行。

### 3.2 数据集

在不修改 production runtime 前建立项目自有数据：

```text
train window
validation window
frozen test window
```

按 apex/template/language/page-length 分组，避免模板泄漏。

页面 gold：

- human 永远高于 LLM，同一权威级别内最新标签生效；
- LLM 标签需保留 provider/model/prompt version，并从随机样本人工抽检；
- 持久 gold 只有 strong/weak/irrelevant；abstain 不写 label row、不进入训练集。

链接 direct gold：

```text
X(source→target) 的 Y = target 当前权威 D
```

One-hop expansion gold：

- 选取一小批可控页面；
- 尽量抓取其全部有界直接 HTML 子 URL；
- 使用这些 child 的权威 D 计算真实 `E1`；
- 不用 expansion 模型预测补 gold。

Admission/调度 replay：

- 保存离线候选页面和 link evidence；
- pure-ID baseline；
- keyword/rule baseline；
- direct-only ranking；
- one-hop expansion shadow；
- normal admission recall；
- urgency/threshold round simulation。

不建立 production `url_admission_audits` 表。

### 3.3 基线命令

记录并运行：

- SDK contracts；
- parsing/link extraction；
- topic scoring/term mining；
- model/calibration；
- frontier state/runner/pool；
- process settlement/recovery；
- DB model/schema status；
- review API/frontend。

provider/browser skip 只写“未取得证据”；PostgreSQL 18.6 已按本文件顶部证据表完成临时环境实测，不再记为 skipped。

### 完成门

- current behavior 与缺陷形成可复核报告；
- frozen test 集不可被后续调参修改；
- 在查看 validation 结果前冻结各 gate 的数值门槛、最小 slice 样本量和置信区间算法；
- current learning readiness 仍 disabled；
- 工作树其他主线修改不被回退。

## 4. WP-01：离线可行性原型与 F0 Gate

### 4.1 纯原型范围

只在 benchmark/实验目录实现，不改 SDK、schema、worker 或 frontier：

- page text/DOM FeatureVector；
- HTML link direct FeatureVector；
- keyword matcher；
- direct FTRL baseline；
- one-hop aggregate；
- prediction-top1 correction weak target；
- admission simulation；
- urgency/threshold simulation。

### 4.2 One-hop aggregate

实现：

```python
aggregate_one_hop(values, *, top_k, power, saturation)
```

数学：

```text
E1 = 1 - exp(-κ × Σ TopK(D(child)^p))
```

测试：

- empty → 0；
- canonical target 去重；
- 高分主导；
- 一到三个高值快速饱和；
- 大量低值不能靠数量满分；
- 输入顺序和 tie-break 确定；
- 输出有限且在 `[0,1]`。

### 4.3 精确与 lower-bound expansion 样本

离线计算：

- no children → exact 0；
- 所有合格直接 child D 都已知、最终 Top-K 可确定 → exact；
- 未知 child 有经过证明的上界、且不可能进入最终 Top-K → exact；第一版默认不实现这种上界证明；
- grounded known children 已使 lower value 进入高分饱和区间 → lower-bound/high-positive telemetry。

lower-bound 不是精确标量 E1。第一版 FTRL head 如果不实现 censored/lower-bound loss，不用它更新 expansion head。

### 4.4 Top1 correction 弱样本

在 link direct 预测快照中：

```text
j = 预测贡献第一名
q_i = 全部冻结 direct predictions
y_j = 抓取后 child 真实/高可信 D
E1_corrected = Aggregate(y_j, q_i for i != j)
```

权重：

```text
weak_scale × parent_feature_trust × child_D_trust × top_dominance
```

测试：

- selected 不是 top1 → 不产生弱 expansion sample；
- top prediction mass 分母为 0 → weight 0；
- model lineage/feature schema 不兼容 → 丢弃；同一兼容 lineage 内允许有限陈旧的冻结预测；
- q_j 被真实值修正后聚合方向正确；
- weak sample 不进入 test gold。

### 4.5 Admission simulation

比较：

- all-admit baseline；
- keyword/rule；
- direct model；
- direct + expansion shadow；
- optimistic uncertainty bonus；
- normal admission + default fast override。

重点测高价值页面 Recall@admitted-count，不宣称 production 在线 propensity audit。

### 4.6 Urgency simulation

模拟：

- never-attempted `URGENCY_MAX`；
- high/low score；
- high uncertainty；
- completed count；
- repeated network/process failures 不改变 urgency；
- age recovery；
- round threshold deadband/change caps；
- restart reuse threshold/fixed-tail。

### F0 Gate

进入 production 改造前，按 WP-00 预先冻结的数值门槛、slice 最小样本量和置信区间算法，在 validation 上至少证明：

- 页面模型或关键词+页面模型能产生可用 D；
- link direct 明显优于静态 baseline；
- one-hop exact samples 数量达到预先冻结的最低覆盖，并与 lower-bound telemetry 分开；
- top1 correction weak samples在 validation 上不劣化 expansion shadow；
- admission 在 validation replay 上达到预先冻结的高价值召回门；
- urgency/threshold 模拟不存在明显永久饥饿或不可达阈值；
- feature/model吞吐适合每页最多数百候选。

F0 不通过时优先调整算法或放弃 expansion，不先完成大规模 runtime 改造。

## 5. WP-02：Fresh schema 与 scheduler 持久事实

### 5.1 nullable `one_hop_score`

修改 `GetUrlState`、fresh migration、schema fingerprint/status、SDK score state 和 context fixtures：

```text
one_hop_score SMALLINT NULL
```

语义：

- `NULL` = 尚无 E1 估计；
- `0` = 当前估计或确认 E1 为 0；
- 新 URL 的 E1 未知时 `score` 暂用 D̂ lower projection，缺失 expansion head 反映在总 uncertainty；
- learning/default helper 只写 `0..100`，public/DB 仍保持 SMALLINT 边界；
- 它是 operational projection，不是 expansion gold，也不带 provenance/model generation；
- `score_version` CAS 把 `score/topic_score/one_hop_score/uncertainty` 作为一组返回和更新，避免分量撕裂；
- existing ordinary submission 仍不覆盖任何已有分数。

### 5.2 `processing_completed_count`

修改：

- `src/aichiver/db/models/frontier.py`
- `migrations/versions/0001_fresh_schema.py`
- schema/status/fingerprint tests
- PostgreSQL context integration fixtures
- operator serialization
- processing settlement SQL/tests

字段：

```text
processing_completed_count INTEGER NOT NULL DEFAULT 0
CHECK processing_completed_count >= 0
```

语义：

- completed known COMMIT → increment；
- skipped → unchanged；
- deferred/failure/rollback/COMMIT unknown → unchanged；
- 饱和递增或上界 fail closed，不能 wrap；
- retry API 不重置历史 completed count。

### 5.3 `sweep_state`

目标字段：

```text
id = 1
cursor
sweep_started_at
fixed_tail
threshold_round
urgency_policy_version
```

约束：

- cursor/fixed-tail/threshold non-negative；
- `cursor <= fixed_tail`；
- threshold `<= URGENCY_MAX`；
- policy version 是全部 urgency/threshold 参数的稳定短 digest；
- singleton 首次建立时在同一事务读取 max URL ID 并写全部字段。

修改：

- ORM/migration/bootstrap/reset；
- schema status/model schema tests；
- `SweepStateReadback`；
- `SweepRollover`；
- runner init/rollover/recovery；
- operator payload。

### 5.4 Rollover CAS

CAS/readback至少比较：

```text
cursor
sweep_started_at
fixed_tail
threshold_round
urgency_policy_version
```

正常 rollover 同事务写：

```text
cursor = 0
new sweep_started_at
new fixed_tail = current max URL ID
new threshold_round
new urgency_policy_version
```

重启续接相同 policy version 时复用持久 fixed tail；不能重新读取 max ID扩大当前 round。

当前程序不支持 stored policy version 时：

- 显式开始新 round；
- 不静默用新 formula 继续旧 round；
- 允许重复扫描，但不得错误声称同轮决策一致。

### 完成门

- fresh reset 后 model/migration/fingerprint 一致；
- nullable E1 的 NULL/0/SMALLINT/CAS round-trip 通过；
- E1 NULL 时 lower projection/uncertainty、E1 非空时 V 重算通过；
- completed count outcome matrix 通过；
- rollover committed/retry/conflict/blocked/COMMIT unknown 全覆盖；
- restart 同 round 复用 fixed-tail/threshold/version；
- soft gate 尚未启用，current execution 行为不变。

当前证据：PostgreSQL 18.6 临时环境中的 fresh migration/schema/status `21 passed`、readiness `2 passed`；真实 PG
frontier 组合同时验证 fresh singleton 持久全部 round facts、same-version restart、fixed-tail 与 policy-version 行为。
这些结果完成 WP-02 的数据库机制证据，不表示 F0 或任何 rollout gate 已通过。

## 6. WP-03：Value、Trust、Urgency 与 Policy Primitives

### 6.1 目录建议

```text
src/aichiver/link_value.py

src/aichiver/learning/value/
  trust.py
  fixed_point.py

src/aichiver/learning/scheduling/
  urgency.py
  threshold.py

src/aichiver/learning/discovery/
  policy.py
```

文件可以适度合并，但每个模块只拥有一种职责。

### 6.2 Value primitives

实现：

```python
url_value(direct, one_hop_expansion)
aggregate_one_hop(values, *, top_k, power, saturation)
correct_one_hop_values(frozen_values, selected_index, observed_direct)
top_dominance(values, selected_index, *, top_k, power)
```

canonical target 去重和确定性 identity tie-break 在 URL context 冻结快照前完成；
plane-neutral primitive 只接收该快照中的有界数值，不再创建 test-only snapshot/贡献对象。

禁止 `gamma`、recursive expansion 或 ancestor state。

### 6.3 Score normalization

实现统一纯函数：

```python
normalize_url_score(value: int) -> float
normalize_one_hop_score(value: int | None) -> float | None
normalize_url_uncertainty(value: int) -> float
```

语义：

```text
clamp(value, 0, 100) / 100
```

不修改 public SDK/DB 的 SMALLINT 合同。`one_hop_score=None` 保持未知，不自动转成 0；非空值按同一规则 clamp。只测试公式对 NULL、负值、`>100` 和 SMALLINT 极值安全、有限、确定。

模型/helper 写分数时自然生成 `0..100`。

### 6.4 Trust

实现：

```python
model_trust(global_readiness, feature_support, calibration, agreement)
weak_expansion_weight(parent_trust, child_trust, top_dominance, weak_scale)
```

不能把 `1-prediction` 当 uncertainty，也不能让关键词命中制造统计 confidence。

### 6.5 Urgency

Typed input：

```text
score
uncertainty
processing_completed_count
last_processing_attempted_at
last_fetch_attempted_at
sweep_started_at
```

规则：

- `last_processing_attempted_at is None` → `URGENCY_MAX`；
- 其他 URL 按 interest × age / effective_interval；
- output fixed-point `0..URGENCY_MAX`；
- score/uncertainty read-time clamp；
- completed/recent attempt 单调方向正确；
- 网络/处理失败事实不改变 urgency；
- 相同输入跨进程/重启完全相同。

### 6.6 Threshold controller

```text
RoundThresholdController
  threshold_round
  recovered_round
  considered_count
  selected_count
```

规则：

- current threshold immutable；
- fast lane不计 ordinary counters；
- recovered round 下一次保持 threshold；
- deadband；
- min/max single-round factor；
- final range `[threshold_min, URGENCY_MAX]`；
- considered=0 保持；
- `target=ceil(considered_count × target_fraction)`，只用于调节 threshold，不是 selected count 硬上限；
- 不宣称任意 workload 数学收敛。

### 6.7 Policy v2

建议：

```json
{
  "version": "topic-learning-policy-v2",
  "mode": "disabled",
  "value": {
    "aggregate_top_k": 8,
    "aggregate_power": 4.0,
    "aggregate_saturation": 1.6,
    "lower_bound_expansion_floor": 0.8,
    "weak_expansion_scale": 0.2,
    "weak_expansion_min_weight": 0.05
  },
  "admission": {
    "threshold": 0.6,
    "floor": 0.2,
    "cold_exploration": 0.9,
    "mature_exploration": 0.02
  },
  "fast_feedback": {
    "uniform_exploration_probability": 0.1,
    "capacity": 256,
    "max_burst": 8
  },
  "sweep": {
    "urgency_max": 1000000,
    "threshold_initial": 1000000,
    "threshold_min": 1,
    "target_fraction": 0.1,
    "adapt_rate": 0.25,
    "deadband": 0.05,
    "min_change_factor": 0.8,
    "max_change_factor": 1.25
  }
}
```

数值只是 F0/validation 起点。admission prediction、bonus、threshold 和 floor 全部使用归一化 `0..1` 并在比较前 clamp。`urgency_policy_version` 由完整 sweep 参数计算稳定 digest，不能只信任可重复使用的人工 version 字符串。

unknown fields fail closed；invalid policy 使 learning decision unavailable，但 execution 必须回到 disabled/pure-ID 高召回基线，不能因 policy 错误停止 package execution 或 cursor recovery。

### 完成门

- 算法纯函数无 DB/model owner；
- property/edge tests 完整；
- no gamma/recursive path；
- current production 尚无行为变化。

## 7. WP-04：Coordinator Learning Singleton、IPC 与模型

### 7.1 Model families

建立：

```text
page_direct
html_link_direct
html_link_one_hop_expansion
```

每个 family 默认 3 个同构 FTRL members，使用 deterministic online bootstrap。异构 challenger 不进入 production trust。

FTRL 增加：

```python
update(x, reward, *, sample_weight=1.0)
```

拒绝负权重/NaN/Inf；零权重 no-op。

### 7.2 唯一 mutable owner

新增 coordinator-owned：

```text
CoordinatorLearningRuntime
```

职责：

- 所有 model prediction/update；
- serialization lock；
- calibration；
- model lineage、update counter 与 feature schema；
- checkpoint；
- mode/status；
- RPC dispatcher。

不得在 disposable worker 中 import 全局 mutable MODEL 并更新。

修改 composition：

- `composition/coordinator.py` 构造 execution + learning singleton；
- `composition/execution.py`/frontier runner 注入窄 learning port；
- API runtime仍可拥有 disabled/query facade，但不是第二个 checkpoint writer，也不直接读取 coordinator live singleton；第一版只查询 durable sweep/checkpoint manifest 摘要。

### 7.3 `ctx.learning` RPC

向 process context 注入只读 proxy：

```text
predict_page(features)
predict_links_batch(features[])
status_lineage()
```

推荐每个 worker 一个 bounded socketpair：

- parent 等待最终 result时 multiplex learning RPC/result/timeout；
- request/response strict codec；
- batch item/feature/byte limits；
- request id；
- one operation deadline；
- child exit/reap 后关闭 socket。

禁止 package 调用：

```text
update/record/save/reset
```

### 7.4 Updates

Parent only：

```text
completed
+ known COMMIT
+ valid private training item
→ record direct / expansion
```

RPC 返回 model lineage、feature schema、calibration contract 和请求时 update counter。frame 保存冻结预测；结算时只要求 lineage/schema/contract 兼容，同一 lineage 内允许有限陈旧，不要求当前 update counter 与请求时完全相等。主进程更新期间可以串行预测，第一版优先正确性，不先做复杂 lock-free snapshot。

### 7.5 Checkpoint

每 family 独立：

```text
<base>.page-direct.member-N.waft
<base>.link-direct.member-N.waft
<base>.link-one-hop.member-N.waft
calibration sidecars
manifest/generation metadata
```

只有 singleton 写入。partial/corrupt mismatch只重置对应 family。

不保存 link training sample ledger；link checkpoint损坏时从空模型重新在线学习。

### 完成门

- 3-member weighted FTRL tests；
- IPC batch/timeout/crash/oversize/malformed tests；
- parent single writer proof；
- concurrent workers无 checkpoint overwrite；
- learning unavailable package operation仍可完成；
- mode仍 disabled/shadow，不改变 URL insertion。

## 8. WP-05：页面 Feature、Label、LLM 与页面模型

### 8.1 Page FeatureVector

新 owner：

```text
src/aichiver/learning/topic/features.py
```

文本为主：

- readable body text tokens/ngrams；
- approved/negative keyword features；
- 有限 DOM text/region/layout；
- URL/host/path/query不作为第一版 page model 特征。

固定 tokenizer/feature schema version。

D 的标签 rubric 同时评价主题价值与稳定内容质量；临时网络失败、超时和限速不进入 D，也不生成 irrelevant。

### 8.2 Immutable page X

修正标签泄漏：

```text
先生成 page FeatureVector
→ 写 label + immutable X
→ 再更新 URL operational projection
```

可在 `topic_page_labels` 增加：

```text
feature_schema_version
feature_blob
sample_weight
source_kind
```

或使用紧邻一对一表；优先少 join 的单表实现。该持久 feature 只服务 page model rebuild，不是 link sample ledger。label 和 immutable X 继续绑定 `url_id`，不增加 capture/content digest 外键。review 请求只把展示时的 capture ID 当作瞬时 CAS：锁定 URL state 后发现 complete capture 已变化就拒绝旧证据写入；它不进入 label identity。没有足够当前页面证据时必须 abstain，abstain 不读取 capture、也不写 label row。

`export_training_examples()` 不再读取 `GetUrlState` 构造 X。

### 8.3 Label semantics

```text
strong=1.0
weak=0.4
irrelevant=0.0
abstain=no label row / no update
```

abstain 不建立 label row。权威解析固定为 human 高于 LLM；同一权威级别内按 `created_at, id` 最新者生效，后写 LLM 不能覆盖已有人工标签。

删除 `_apply_page_label_to_url()` 中：

- irrelevant 自动 suppression；
- weak 把总 score 压低；
- strong 直接把全部 score状态当标签特征。

页面 label 更新：

- `topic_score` 可投影 D；
- `one_hop_score` 非空时按当前 E1 重算 score；
- E1 为 NULL 时，strong 直接令 score=100；weak 只保证 score>=40；irrelevant 保留旧 score，直到取得 E1；weak/irrelevant 没有当前 per-head trust 时保留旧 uncertainty；
- suppression 独立。

### 8.4 Provider

建立：

```text
PageLabelProvider
TermDecisionProvider
```

Human/LLM共用一个合法 write path。LLM strict schema、bounded evidence、provider/model/prompt version；failure/abstain不生成负标签，abstain也不持久化。

### 8.5 Correction

Page head 可以从每 URL 按 human > LLM、同级最新规则解析出的权威 label + immutable page X rebuild。

不为 link correction增加：

- 可重放 link sample表；
- 自动反梯度；
- 历史 propagation修正。

UI 不承诺 correction 立即撤销 link head旧梯度，也不提供在线 link-head reset。必要时只允许 coordinator 停止后的离线维护 reset。

### 完成门

- leakage regression test；
- human/LLM label path；
- human > LLM、同级最新与 abstain-no-row tests；
- irrelevant 不 suppression；
- page rebuild只读取 human > LLM、同级最新规则解析出的权威 label；
- current link models仍不 active。

## 9. WP-06：SDK、Context、Private Codec 与默认完整 Helper

### 9.1 Public/host types

新增有界：

```text
FeatureVector(indices)
HtmlLinkReference
LearningPrediction
DiscoverySubmissionResult
```

FeatureVector验证 exact int、排序、去重、维度和字节上限。

`UrlCandidate`/`UrlScoreState`/score CAS 增加 optional nullable `one_hop_score`，保持 SMALLINT 写入边界；default helper/model 只生成 `0..100`。不增加 admission provenance持久语义。

`ProcessUrlResult` 已增加 finite optional `page_reward`；only completed可携带。public scalar 不独自授权训练：默认 pipeline 只把
authoritative observation 放进 public result，parent update读取带显式 authority/trust 的 host-private `PageRewardObservation`。

### 9.2 `ctx.learning`

更新 public context protocol和 host adapter：

```text
ctx.learning.predict_page
ctx.learning.predict_links_batch
ctx.learning.status_lineage
```

它是有 request/batch/frame/deadline 上限的 child-side proxy，不是模型 owner，也没有 update/checkpoint/reset surface。

### 9.3 默认完整 helper

优先建立 host-backed：

```text
ctx.urls.submit_discovered_html(...)
```

SDK `defaults.discovery` 只做薄封装。一个 helper call内：

1. 解析/规范化一批 HTML links；
2. target package admission；
3. 读取 pre-submit history class；
4. batch model prediction；
5. normal learning admission；
6. fixed selector 先掷一次 uniform exploration 概率：命中时在全部候选中等概率抽一项；未命中时按 `EXISTING_UNFETCHED > NEW > EXISTING_FETCHED` 选最高非空类并在类内等概率抽一项；
7. `final_admitted = normal OR selected`；
8. 所有 final candidates走相同 `DirectUrls._persist`；
9. selected item进入 private operation result。

现有 `submit_many()` 继续作为低层自由接口。

### 9.4 不强制跨调用 one-per-page

SDK注释/prompt写明：

> 每页优先一次性把全部链接交给完整 helper；拆成多次调用会使每次调用独立拥有一次 fast selection机会。

不增加 operation-global collector/validator。默认 helper单次最多一个；custom trusted package自行负责。

### 9.5 Private result

host-private receipt严格区分 public result 与训练 sidecar。receipt包含：

```text
public typed result
known root outcome
call-local selected discoveries：url_id/history/features/served predictions/lineage/frozen child snapshot
bounded child summaries + explicit completeness marker
PageRewardObservation(value, trust, authority/source)
```

只有 source root transaction known COMMIT 后 parent接收并消费 sidecar。deferred/rollback 不发布；COMMIT unknown 没有 receipt。
existing/new都可发布；不是只回传 inserted。one-hop parent frame由coordinator从当前 ticket和本次 discovery snapshot构造，不由
worker回传祖先/frame链。

receipt/frame/items严格有界，不保存 URL文本/DOM/raw text；容量或完整性丢失 fail closed 为不训练，而不是把 partial summary
冒充 exact gold。

### 9.6 Protocol/tests

修改：

- SDK exports/context types；
- `site_ai/runtime/protocol/codec.py`；
- worker result envelope；
- runtime validation；
- authoring reference/guide/prompt；
- contract tests。

### 完成门

- public/private round-trip/malformed/oversize tests；
- helper低分 fast-selected URL 与高分 URL共用 `_persist` proof；
- helper单次最多一个 selector result；
- 多次 helper call不被平台强制合并，文档准确；
- uniform exploration p=0 时仍走历史类别 fast selector；learning unavailable 行为有明确 fallback；
- 尚未 update模型。

## 10. WP-07：HTML/Asset 分流、文本特征与 Shadow

### 10.1 Extraction

复用 `parsing/links.py` 现有：

- anchor text；
- surrounding text；
- bounded DOM region/path；
- container position/count/text length。

默认 discovery不再立即压成裸 URL。

HTML：

- `a[href]`；
- 明确可导航 HTML references。

Asset：

- image/script/stylesheet/audio/video/source/track/embed/font/附件等。

### 10.2 Link features

优先顺序：

1. anchor text；
2. left/right/surrounding context；
3. DOM container text；
4. region/path/position/count；
5. source D bucket弱特征；
6.少量 text×region interaction。

固定 Unicode normalization、word/phrase、no-space grapheme ngram和 feature hashing。对每 namespace设有界 budget。

### 10.3 Dynamic keyword matcher

- existing term mining产生 candidate；
- human/LLM decision；
- immutable matcher snapshot；
- atomic swap；
- tokenizer/schema不变。

### 10.4 Asset scorer

独立规则：

```text
source D
+ role/type/text/DOM
+ replay necessity
- cost
```

资产不进入 HTML direct/expansion/fast selector。

### 10.5 Shadow

默认 helper生成 prediction和分数，但：

- 不改变 normal admission；
- 不选择 fast target；
- 不改变 URL insertion；
- 不更新模型；
- telemetry有界。

### 完成门

- extraction/feature invariance；
- HTML/asset split；
- batch RPC throughput；
- cold trust=0；
- shadow与 baseline insertion/dispatch完全一致。

## 11. WP-08：Fast-feedback Direct 与一跳 Expansion Training

### 11.1 Lane

新增：

```text
BoundedFastFeedbackLane
FastFeedbackTicket
OneHopParentFrame
```

与 ordinary lane共用 hard eligibility、queued/in-flight去重、settlement/recovery和rollover barrier；有独立 capacity/max burst。

### 11.2 Selector

默认 helper固定：

```text
先掷一次 uniform exploration 概率
命中 → 全部候选等概率，bounded uniform reservoir k=1
未命中 → EXISTING_UNFETCHED > NEW > EXISTING_FETCHED
          取最高非空类，类内等概率 bounded uniform reservoir k=1
```

只要有合格候选且 lane 可接收，每 helper call 最多选择一个。`uniform_exploration_probability=0` 仍走历史类别分支；custom package多次调用不做全局强制。

### 11.3 Direct update

Fast target completed known COMMIT：

```text
current edge X → D(target)
```

page D可来自：

- human/LLM authoritative；
- page model soft label × page trust；
- invalid/abstain → no update。

网络失败、超时、限速、challenge 和解析失败都不作为 D=0 或 direct negative。

### 11.4 One-hop parent frame

处理 parent B 时，frame保存：

```text
X(parent_of_B → B)
frozen direct predictions of B children
selected child index
selected was prediction top1
top dominance
trust / model lineage / feature schema / served update counter
```

处理 selected child C后：

- train current `B→C` direct；
- replace selected frozen q with observed D(C)；
- exact sample：no children，或所有合格 child D 已知并可确定最终 Top-K；
- grounded lower saturated 只记 lower-bound telemetry；没有 censored loss 时不更新标量 expansion head；
- weak sample：selected was prediction top1，重算 corrected aggregate并低权重 update；
- 其它情况 no expansion update；
- finally立即释放 parent frame。

不读取/传播 `E1(C)`，不携带祖先链。

### 11.5 下一步 discovery

C处理完成后可以独立作为新来源调用默认 helper并创建新的 C→child one-hop frame。旧 B frame先结算/释放；新 frame不继承 A/B ancestors。

### 11.6 Release matrix

测试每个 terminal path frame live count回零：

- direct only completed；
- exact expansion completed；
- top1 weak correction；
- selected not top1；
- no children；
- no eligible candidate；
- queue full；
- duplicate/in-flight；
- skipped/deferred；
- package failure/timeout；
- COMMIT unknown各 readback分支；
- shutdown/clear/rollover。

### 完成门

- known-COMMIT-only update；
- weak label不进入 benchmark gold；
- one-hop frame无 ancestor/γ；
- frame内存只与 lane capacity/workers/K有关；
- uniform exploration p=0 仍有历史类别 fast training；
- ordinary backlog不被 fast burst饿死；
- expansion仍 shadow。

当前证据：真实 PostgreSQL 组合 proof 已覆盖 known-COMMIT discovery/feedback、root rollback cancel，以及数据库实际
COMMIT 后 ACK 丢失所形成的 COMMIT-unknown；最后一种情形只接受 durable readback，释放 lane/reservation 且不发布
provisional learning feedback。policy 仍为 `disabled`，因此该证明只关闭 WP-08 的事务边界，不激活训练或 expansion。

## 12. WP-09：Normal Admission、Fast Override 与统一 Persist

### 12.1 Admission

默认 helper：

```text
canonical validity
→ target can_admit_url
→ predict
→ normal admission
→ fast selector
→ final = normal OR fast-selected
→ one persist path
```

Fast-selected低分 NEW URL与 normal URL共用同一 `_persist()`。不写第二条 insert function。

### 12.2 Cold/high-recall policy

```text
optimistic = predicted V + bonus × (1-trust)
```

prediction、bonus、threshold 和 floor 统一使用 `0..1`，optimistic 相加后先 clamp。normal threshold/floor/band。低区间概率准确描述为 per-observation，不称为长期 guarantee。

Learning unavailable：

- 使用 cold high-recall fallback；
- 不拒绝全部；
- 不创建依赖 model snapshot的 training frame。

### 12.3 Existing URL

继续现有普通 submission不覆盖 existing score state。URL自身页面/one-hop结果可通过 existing score_version CAS 原子更新 `score/topic_score/one_hop_score/uncertainty`，可升可降。

不新增 provenance fields或独立 value table。

### 12.4 Score values

Model/helper 对非空分数写 `0..100`。`one_hop_score=NULL` 保持未知、`0` 表示当前 E1 为零；外部/历史 SMALLINT不强制修改，scheduler/learning公式对非空值统一 clamp。

现有测试使用 `200/201/202` 的 CAS concurrency case可继续存在，不需要改成范围 rejection；新增的只是在 formula test中证明 clamp。

### 12.5 No audit ledger

不增加：

- admission audit table；
- reason/probability/generation字段；
- rejected candidate store；
- online propensity evaluation。

Gate依赖预先冻结门槛的 sealed test replay、聚合运行指标和 disable switch，不宣称可逐 decision复现。

### 完成门

- fast low-score/normal high-score single persist test；
- target package rejection在 selector eligibility前生效；
- NEW/existing history class在 helper调用内正确；
- admission disable恢复 baseline；
- sealed test replay满足预先冻结召回线；
- ordinary sweep gate仍未 active。

## 13. WP-10：Adaptive ID-Sweep Soft Gate

### 13.1 Scan projection

扩展 `_scan()`读取：

```text
id
score
uncertainty
processing_completed_count
last_processing_attempted_at
last_fetch_attempted_at
hard eligibility facts
```

读取 persisted start/fixed-tail/threshold/policy-version。

### 13.2 Soft decision

- `last_processing_attempted_at is None` → urgency max；
- otherwise pure `fetch_urgency()`；
- urgency >= threshold → queue；
- below → soft skip；
- scan/safe cursor推进；
- 不写 attempt/suppression/next-run。

Selected order仍保持扫描 ID顺序；不是 priority queue。

网络/处理失败事实不进入 urgency multiplier。ordinary lane 没有每轮 URL 数量预算；`target_fraction` 只调节下一轮 threshold，不截断本轮 selected count。

### 13.3 Restart

`_ensure_state()`：

- new singleton同事务初始化全部 round facts；
- same version restart复用 fixed-tail/threshold；
- config initial threshold不覆盖 current；
- incompatible version显式新 round；
- recovered flag使下一 rollover不适应一次。

### 13.4 Rollover

完整 round：

```text
threshold_next = controller.next_threshold()
new fixed_tail = current max id
new policy version = digest(current complete sweep policy)
CAS all round facts
```

Recovered round：

```text
threshold_next = threshold_round
```

### 13.5 Threshold stability

测试：

- deadband；
- high/low ratio方向；
- max/min factor；
- threshold <= urgency max；
- selected=0/target=0；
- alternating workload；
- stationary replay；
- step change；
- no considered；
- all below/all above；
- repeated network/process failures不改变相同其余输入下的urgency；
- target fraction不形成hard selected-count cap；
- no permanent never-attempted starvation。

### 13.6 Frontier correctness

- soft skipped safe-prefix；
- out-of-order completion；
- persisted cursor lag；
- restart same round；
- new URLs > fixed tail wait next ordinary round；
- fast item可提前处理；
- COMMIT unknown readback；
- multiworker no cursor jump。

### 完成门

- no durable priority/next-run row；
- selected rows ID order；
- threshold/fixed-tail/version recovery一致；
- ordinary fallback独立于 model singleton；
- benchmark selected ratio/recall达到 gate。

当前证据：PostgreSQL 18.6 的 multi-session/thread 组合测试以乱序完成验证 contiguous safe-prefix，不允许快任务越过
慢任务推进 durable cursor；同一组合还验证 fixed-tail rollover、policy version 与全部 round facts 的 CAS/readback，
并让 stale writer fail closed。它证明 WP-10 的并发持久化与恢复机制，不替代仍未执行的 Gate D replay、收益和成本门。

## 14. WP-11：Review UI、Rollout 与最终证明

### 14.1 Backend

修改：

- `application/learning/review.py`
- `review_payloads.py`
- `api/routes/learning/topic_review.py`
- learning status/provider composition。

API：

```text
GET page review queue
POST human page label
POST/trigger LLM page label batch
GET label history
GET/POST term candidates/decision
GET durable learning checkpoint/sweep snapshot
```

具体边界：

- label history 首页带当前 review snapshot，已有标签也可用最新 evidence append correction；capture 已变化返回 409，客户端刷新后重试；
- LLM batch 接受并返回 queue opaque cursor，abstain/无证据不持久化且不会迫使调用者永远停在同一页；
- disabled 或 invalid policy 不加载残留 page checkpoint 作为 review prediction；
- durable status 只有在 manifest、全部 member 与 calibration 构成完整可加载 generation 时才报告 committed。

不提供 link importance人工标签、coordinator live singleton 查询或在线 link-head reset。必要的 link-head reset 只能在 coordinator 停止后的离线维护流程执行。

### 14.2 Frontend

拆分：

```text
PageReviewCard
PageEvidence
PageLabelActions
LabelHistory
LearningStatus
TermCandidateReview
```

显示：

- URL、readable text、keyword breakdown；
- PageDirectModel mean/trust/disagreement；
- current D/E1/V projection；
- human/LLM source；
- blind mode、快捷键、自动下一项；
- correction是新 append-only label；
- 不承诺 retroactively undo link gradients；
- 最近成功 checkpoint 的 lineage/schema/calibration 和 update counts；
- exact-expansion/lower-bound-telemetry/weak-expansion counts；
- threshold/fixed-tail/policy version/round counts。

RPC latency/failure、fast lane live size 和未 checkpoint counters 只进入 coordinator 有界日志/metrics，不作为 API 实时状态。

### 14.3 Rollout modes

```text
learning_mode =
  disabled
  shadow
  training
  admission
  active
  expansion_active
```

| mode | predict | update | admission | ordinary gate | expansion in V |
|---|---:|---:|---:|---:|---:|
| disabled | 否 | 否 | baseline/cold | 否 | 否 |
| shadow | 是 | 否 | baseline | 否 | 否 |
| training | 是 | 是 | baseline | 否 | shadow |
| admission | 是 | 是 | 是 | 否 | shadow |
| active | 是 | 是 | 是 | 是 | shadow |
| expansion_active | 是 | 是 | 是 | 是 | 是 |

### 14.4 Final metrics

页面：

- ordinal confusion；
- strong AUPRC；
- MAE/Brier/ECE；
- human/LLM agreement；
- language/short/noisy slices。

Direct link：

- Recall/NDCG@K；
- direct calibration；
- high-value pages per fetch budget。

One-hop expansion：

- exact sample count/coverage；
- lower-bound telemetry count/coverage；
- weak top1 correction count/weight；
- expansion gold error on fully observed pages；
- search/navigation recall；
- false-positive amplification；
- expansion shadow vs active差异。

Admission：

- sealed test replay high-value recall；
- admitted count/cost；
- fast override contribution；
- disable baseline。

Scheduler：

- selected ratio/count；
- threshold trace；
- never-attempted first fetch；
- revisit distribution；
- failure facts对urgency无影响的invariance；
- restart/rollover consistency。

System：

- RPC latency/throughput/error；
- model update/checkpoint latency；
- ticket/frame live count；
- queue full/drop/restart loss；
- normal backlog fairness；
- DB query/row/byte cost。

### 14.5 Gates

以下所有“通过/目标/acceptable/显著/可控”在 WP-00 中转换为具体数值、slice 最小样本量和置信区间规则，并在查看 validation 结果前冻结。F0 和调参只使用 train/validation；frozen test 只执行一次完整 rollout dossier，不用于回头调参。

#### Gate A — shadow

- no insertion/dispatch difference；
- extraction/RPC throughput达到预先冻结门槛；
- telemetry满足预先冻结的数量/字节边界。

#### Gate B — training

- known-COMMIT-only tests；
- direct metrics达到预先冻结门槛；
- exact、lower-bound telemetry 与 weak expansion behavior符合各自语义；
- expansion仍 shadow。

#### Gate C — admission

- sealed test replay达到预先冻结的高价值 recall目标；
- fast override使用同一 persist path；
- disable switch恢复 baseline；
- 不宣称 online propensity audit。

#### Gate D — adaptive sweep

- persistent threshold/fixed-tail/version正确；
- no never-attempted starvation；
- replay中selected ratio与threshold调整方向稳定；不要求每轮 selected count 硬有界；
- network/process failure不产生urgency backoff；
- cursor/recovery不退化。

#### Gate E — expansion active

- independent expansion gold达到预先冻结门槛；
- top1 weak correction不劣化；
- search/navigation收益达到预先冻结门槛；
- expansion false-positive低于预先冻结上限；
- one-hop frame全部释放。

### 14.6 As-built evidence authority

这里的 authority 是**应用层 content binding**，“gold-blind”是 trusted-code 的调用与数据流属性，不是 OS/filesystem 的
保密属性。当 registry/authority 本身可信且未被拥有同一文件系统权限的 principal 篡改时，当前实现可以证明它们
建立之后的 prepare claim、execution manifest、freeze receipt、F0 report、split/partition、fixed input/gold、output 和 final receipt
指向同一组已承诺内容，并使事后文件替换 fail closed。

这条链不能证明 `prepare-sealed` 之前未预览标签。当前 fixed `frozen-test`/`gold` 与 runner 处在同一 OS identity 权限边界；
该 identity 可以预先读取内容，也可以在 prepare 前替换文件再创建内部一致的 authority。`O_NOFOLLOW`、`O_EXCL`、digest、固定
路径和 single-use claim 都不能在这个威胁模型中证明 unseen-label，也不能代替权限隔离。

真实 frozen-test sealed replay 因此需要独立 external authority：由与 runner 不同的 OS principal、不可篡改 sealed service，
或加密保管数据且只在 durable output/final receipt 后释放解密能力的独立 key authority 持有并预承诺 frozen-test/gold。
单纯的签名 key 不能证明未预览。runner 在承诺完成前不得读取，之后才由 evaluator reveal，并验证 identity、content
commitment、解密授权与时序证据。在该 prerequisite 落地前，本计划的已实现项只表示受信代码约束和内容绑定，不表示已取得
真实盲测证据。

WP-00/WP-01 的可执行 authority 已从 generic DTO/report 输入收敛为两个 path-only use case：

- `freeze` 严格读取并验证三个 raw split，检查 schema/window/identity/leakage 后 write-once + fsync freeze receipt；
- `run-f0` 只读取 train/validation，内部重跑 producer和固定 run-spec throughput；path-only authority decoder 再从六个固定路径
  重建 receipt/config/policy/producer/workload/gate census 与 fresh timing；两者都不 stat/open/read frozen-test，也不接受 caller
  elapsed time、metric row、bootstrap strata 或 pass/fail。

WP-11 的 sealed 链以仓库固定绝对路径运行：

```text
prepare-sealed
  path-only F0 + run-profile/environment + execution-manifest strict preflight
  → O_EXCL/0600/file+dir-fsync prepare claim
  → first frozen-test open → deterministic partition → byte-exact fixed input/gold
  → prepare-claim-bound single-challenge write-once registry

run-sealed
  registry verify → claim → code-bound trusted-code gold-blind harness
  → output envelope → final receipt

evaluate-rollout
  registry/claim/output/receipt verify → gold reveal
  → sealed join + typed runtime trace + code-bound conformance
  → 52 metric families / 20 assertions / Gate A-E dossier
```

`run-sealed` 与 `evaluate-rollout` 不提供 registry、runner、plugin、input、output、gold 或 receipt 参数。harness 只能由
composition 私有 factory 签发 exact final capability；当前 production harness 尚未安装，因此 command 在 claim 前以
`sealed_runner_unavailable` fail closed。这个结果不是一次 sealed run，也不能用来勾选任何 gate。

Runtime run profile 在执行前冻结 exact case census、grouping、scenario、minimum cases 与 event/byte bounds。trace 只接受 typed
primitive facts：paired shadow decisions、COMMIT committed/rolled-back/unknown、training/admission、完整 Gate D sweep scenario 和
horizon/CAS、RPC/queue/resource/DB projection、23 类 one-hop terminal path。缺失、重复、extra、scenario drift、overflow 或
finalize 后 append 全部不可形成有效 artifact。DB byte 只称 application-visible typed projection bytes，不称 wire bytes。

Evaluator 不接受 caller-shaped rollout evidence、generic metric、assertion digest 或 caller bool。offline evidence 只能从验证后的
`SealedEvaluationInput` 重建，runtime evidence 只能从 census-verified trace 重建，静态约束只能由 challenge code digest 绑定的
closed conformance projection 重建。完整且唯一的 A–E、metric/assertion census、page slices、最小样本量与有限 CI 都是 pass 的
必要条件；missing/undefined evidence 必须使 dossier failed。持久 dossier 只能经 bounded stable read 与 strict canonical JSON
校验后，与从上述 sealed authority 链 fresh 重建的 evaluator result 逐字节匹配；decoder 不会把 raw dossier 重新签发为 evaluator
authority。

以上均为机制状态。真实数据 windows、全部数值门、composition-owned production harness、真实 F0 和一次 frozen-test sealed
replay 均未完成；production policy 继续是 `mode: disabled`。

### 14.7 Final docs

完成后：

- requirements改为 as-built active contract；
- architecture描述 singleton IPC/default helper/frontier gate；
- g2文档删除尚未实现注记；
- debt只保留未取得证据；
- learning proposal redirect删除；
- 本计划转执行历史并记录真实命令/结果。

## 15. 建议提交顺序

1. `test(learning): add project replay baselines and one-hop feasibility gate`
2. `feat(schema): persist one-hop score completion count and sweep round facts`
3. `feat(learning): add one-hop value trust urgency policy primitives`
4. `feat(learning): add coordinator singleton ftrl families and worker rpc`
5. `fix(learning): bind page labels to immutable page features`
6. `feat(sdk): add learning proxy feature vectors private result and complete discovery helper`
7. `feat(discovery): split html and assets with shadow scoring`
8. `feat(frontier): add direct and one-hop fast feedback training`
9. `feat(discovery): activate normal admission and fast override through one persist path`
10. `feat(frontier): add adaptive id sweep with persisted round facts`
11. `feat(review): add page and llm review plus learning status`
12. `test(learning): run rollout gates and sealed test replay`
13. `docs(learning): promote implemented contract and close plan`

每个提交独立通过定向测试；不要在一个提交同时改 schema、IPC、frontier、UI 和模型。

## 16. 关键风险与已选处理

### One-hop expansion仍有弱标签偏差

处理：exact样本优先；grounded lower-bound 与 exact 分开且首版不冒充标量标签；只有 prediction top1被实测时允许低权重 corrected weak sample；weak不进gold；expansion长期 shadow直至独立验证。

### 未通过 ordinary admission 的 NEW URL 可能不入表

处理：冷模型高 admission；默认 fast selector 的 uniform exploration 可从全部 target-admitted 候选抽样，未命中时按历史类别选择；selected 低分 NEW URL覆盖 normal gate并与 normal URL共用 persist。某次观察中未被 ordinary 或 fast 选中的 URL 不保存；不建立在线 audit ledger，不宣称逐 decision可复现。

### Multiple helper calls可能产生多个 fast URL

处理：默认 helper单次最多一个；注释/prompt要求每页一次批量调用；fully trusted package可绕过，不增加operation-global复杂状态。

### Cross-process model split-brain

处理：coordinator唯一 mutable singleton；package只读 RPC；parent known-COMMIT更新；singleton唯一 checkpoint writer。

### Historical score超出0..100

处理：formula read boundary clamp；model/helper writes 0..100；不扩展DB/SDK范围限制。

### Link correction不能撤销旧梯度

处理：不保存 link samples、不做retroactive correction；必要时只在 coordinator 停止后的离线维护中 reset link heads，第一版无在线 UI reset。

### E1 的 NULL 与零值混淆

处理：持久 nullable `one_hop_score`；NULL=未知，0=当前估计或确认无一跳价值。它只用于 operational projection，不能反向当作 expansion gold。

### Memory leak

处理：one-hop parent frame单一所有权；每 terminal path finally release；无祖先链/独立pending cache。

### Sweep restart drift

处理：persist fixed-tail/threshold/policy-version；same-version restart复用；unsupported version显式new round；recovered round不adapt一次。

### Threshold不可达/振荡

处理：threshold上限等于urgency max；never-attempted urgency max；deadband和single-round factor caps；replay/property验收，不夸大数学保证。

### 新 URL 大批量进入 ordinary lane

处理：产品明确不设置每轮 URL 数量预算；`target_fraction` 只调 threshold。通过 fixed tail、hard eligibility、worker concurrency和process-local queue/lane容量保证资源边界，不声称 selected count 有硬上限。

### 重复失败 URL 继续被考虑

处理：产品明确不让网络/处理失败降低 D 或 urgency；依靠现有限速、operation deadline、deferred 与显式 suppression/blacklist，公式不加入 failure backoff。

### Dirty tree conflict

处理：每WP开始重读目标文件和diff；只改owner文件；不回退主线三并行修改。

## 17. 最终验收清单

勾选“机制”只表示当前源码和聚焦 unit/contract 测试覆盖该合同，不表示真实数据效果或 rollout 通过。

### 17.1 机制实现

- [x] 页面、HTML direct、one-hop expansion、asset语义不混用。
- [x] exploration只统计直接 child D，没有γ/recursive E。
- [x] exact expansion、lower-bound telemetry与top1 corrected weak expansion区分，lower-bound/weak不进gold。
- [x] 主线二只标页面；human/LLM与immutable page X绑定。
- [x] human永远高于LLM、同级最新生效；abstain不持久化。
- [x] history correction 使用当前 capture snapshot；409 刷新恢复；LLM batch 可用 opaque cursor 越过 abstain/无证据候选。
- [x] training export不读取标签回写后的 URL state作为X。
- [x] irrelevant不自动suppression，weak不直接压低总V。
- [x] fixed tokenizer/hash features + dynamic approved keyword snapshot。
- [x] 3-member FTRL、weighted update、独立 family checkpoint。
- [x] coordinator唯一 mutable singleton；worker只读 batch RPC。
- [x] default complete helper一次完成 target admission/predict/normal admission/fast override/persist。
- [x] fast-selected低分URL与normal URL共用同一 `_persist`。
- [x] default helper每call最多一个；不强制custom process_url全局one-per-page。
- [x] selector只做一次 uniform-vs-history 判定；history优先级为 `EXISTING_UNFETCHED > NEW > EXISTING_FETCHED`，两条分支都等概率抽样。
- [x] direct update only after target known COMMIT。
- [x] one-hop parent frame在所有terminal路径释放，不携带祖先。
- [x] 不建立 link sample/admission audit ledger或额外URL provenance字段。
- [x] nullable one_hop_score持久E1；NULL与0分离；不被当作训练gold。
- [x] score/topic/one_hop/uncertainty读取公式统一clamp 0..100，storage仍SMALLINT。
- [x] processing_completed_count only completed known COMMIT increment。
- [x] ID scan选中顺序仍升序；low urgency soft skip不写attempt/suppression。
- [x] never-attempted URL urgency max，已入表新URL有first-fetch机会。
- [x] sweep_state持久 fixed-tail/threshold/policy-version，restart复用。
- [x] rollover所有round facts同事务CAS/readback。
- [x] recovered round不使用残缺统计adapt。
- [x] threshold范围可达、deadband/change caps有聚焦测试。
- [x] 没有每轮URL预算；failure不改变urgency。
- [x] uniform exploration p=0仍走历史类别；lane capacity、restart/timeout/rollback/COMMIT unknown/out-of-order/rollover有聚焦测试。
- [x] learning unavailable不破坏execution/cursor/package settlement。
- [x] readiness/UI只显示完整可加载的 durable checkpoint/sweep摘要并准确显示mode；disabled 不读取残留 page prediction，不提供live singleton/reset假象。
- [x] raw freeze 为 path-only、严格读取三个 split、验证 schema/leakage，并以 write-once + file/dir fsync 烧录 receipt；失败路径不可复用。
- [x] 受信 F0 代码路径内部重跑 producer和固定同进程吞吐，只读 train/validation，不 stat/open/read frozen-test，也不接受 caller metrics/timing；这不证明同 OS identity 下的外部代码未读取它。
- [x] 应用层 sealed authority 在全部 non-test preflight 后先 durable prepare-claim，再首次打开 frozen-test；partition/input-gold
  失败会永久烧毁 claim。registry/dossier绑定该摘要，随后 run claim → trusted-code gold-blind execution → durable output → final
  receipt 全部验证后才允许 evaluator 打开 gold；该勾选只表示内容绑定机制存在。
- [x] sealed CLI 使用仓库固定 authority/artifact 路径，不接受 registry/runner/plugin/gold/output 替换；缺 production harness 在 claim 前 fail closed。
- [x] runtime trace 使用预冻结 exact census 与 typed primitive facts；COMMIT 三态、Gate D scenario/horizon/CAS 和 23 类 frame terminal matrix 完整，overflow/census drift永久失败。
- [x] rollout evidence 由 verified sealed join、typed trace 和 code-bound conformance 重建；不接受 generic evidence/pass bool，52 metric families、20 assertions与A–E census缺失时不能通过；持久 dossier raw bytes 必须与 fresh evaluator result 严格逐字节一致。

### 17.2 数据、环境与 rollout 证据

以下 PostgreSQL 勾选只表示在隔离临时环境取得 schema 与事务/并发机制证据；不表示 production rollout、F0 或
Gate A–E 已通过，当前 policy 仍为 `mode: disabled`。

- [ ] F0 在 production改造前通过（实际顺序已偏离，不能追溯勾选）。
- [ ] 真实 train/validation/frozen-test windows、leakage groups、slice最小样本量、置信区间和全部数值门已冻结。
- [ ] frozen-test/gold 由独立 OS principal、sealed service 或 release-gated key authority 预承诺并保管，runner 在 durable output/final receipt 前无读取或解密权限，evaluator 已验证 identity、content commitment、解密授权与 reveal 时序。
- [ ] composition-owned production sealed harness 已安装并对预冻结 run profile 执行；当前 `sealed_runner_unavailable` 不是运行证据。
- [x] PostgreSQL 18.6 临时环境已取得 fresh migration/schema/status/readiness、known-COMMIT feedback、rollback cancel、
  实际 COMMIT 后 ACK loss/COMMIT-unknown、multi-session/thread safe-prefix、fixed-tail rollover 与全事实 CAS/stale-writer 证据
  （schema/status 21、readiness 2、相关 DB integration 70、frontier/learning/matcher 组合 13〔7 + 4 + 2〕passed；命令集合有重叠）。
- [ ] Gate A shadow：无 insertion/dispatch 差异，且真实 extraction/RPC throughput 和 bounded telemetry 过门。
- [ ] Gate B training：direct指标过门，exact/lower-bound/weak行为符合冻结语义，expansion保持shadow。
- [ ] Gate C admission：sealed replay的高价值 recall、fast override shared persist和disable baseline过门。
- [ ] Gate D adaptive sweep：真实 replay的selected ratio/threshold方向、first-fetch、restart/recovery和成本过门。
- [ ] Gate E expansion active：独立expansion gold、top1 weak、navigation收益、false-positive和frame release过门。
- [ ] 预冻结数值门槛后的一次sealed test replay证明direct、one-hop、admission、scheduler收益和成本。
