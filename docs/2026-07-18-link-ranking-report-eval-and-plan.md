# 深度研究报告评估与执行方案(v3)— 链接重要性与主题相关性排序

日期:2026-07-18(v3)
评估对象:`docs/Deep Research Report on Link Importance and Topical Relevance Ranking for WebArchiver.txt`(下称"报告")
代码核查基线:本地 working tree(main,f1d2e7f 之后未提交改动)

> **2026-07-20 取代注**：本文评估的是 visible-DOM 重构前的实现快照。
> URL/path/query、host/apex、same-domain、site-type、`title`/`aria-label`
> 特征以及 host-coverage term gate 均已废止；当前契约见
> `docs/2026-07-20-visible-dom-topic-learning-design.md`。正文中的旧指标、
> file:line 和施工优先级按历史原样保留，不应作为现行实现说明。

> **2026-07-23 归并注**：后续 visible-DOM 文本表示、term mining 和置信度工作以
> `docs/2026-07-22-visible-dom-text-learning-summary-and-execution-plan.md` 为唯一执行
> 主文档。本文 P3 的 CJK run+bigram、P4 的 post-fetch 标签/PENDING evidence 已落地，
> 不应重复施工；本文 P0/P1 的 benchmark parity、replay trace 和 rollout gate 仍是
> 新计划的前置条件。本文的 below-floor admission exploration 与新计划的 uncertainty
> weighting 不是同一个开关，必须分别评估。

> **2026-07-26 范围取代注**：页面正文 SHA/SimHash、exact/near-duplicate 窗口、
> duplicate reward gate 与 `get_urls.content_signature` 已按最终决定删除。下文关于这些
> 能力“已接通”或待 rollout 的文字只描述旧实验分支，不再是现行实现或待办。Artifact
> `(size_bytes, content_hash)` 的字节身份与完整性校验不受影响。

> 版本说明:v1 经复审发现五处实质错误(漏掉 g2-dataset-benchmark 实证、
> 误判签名数据流已接通、"delta 训练"表述错误、未声明推翻多跳拒绝决策、
> 对报告过度反驳)。v2 修正后再次复审,又发现一处关键问题:
> **v2 引用的 WebKB "current admission" 数字本身不忠实于生产语义**——
> 基准冷启动路径(`webkb_benchmark.py:_cold_start_priority`)只返回规则分,
> 跳过了生产路径的 FTRL 融合(`pipeline.py:358`,空模型固定 +10 分)。
> 按 "+10" 语义复跑后 Recall@200 约为 course 0.25 / faculty 0.10 /
> student 0.002(10 种子均值),仍全面低于 FIFO(0.49/0.33/0.47),
> 但 "student 必为零、已被实证严重饿死" 的表述过强。
> v3 据此重排优先级:先修 benchmark parity 与 FTRL 融合,再谈探索配额。
> v1/v2 均废弃。

---

## 第一部分:报告评估

### 1.1 总体判断

报告方向正确、文献扎实,但对本仓库现状的描述滞后(基于过时 GitHub 快照)。
其核心架构主张——热路径不用 LLM、浅层稀疏在线模型、LLM 只做低频控制面——
与本项目既有决策一致。它最大的遗漏是不知道仓库已有 WebKB replay 基准及其
结论;而该基准本身又有 parity 缺陷(见 §1.4),两层问题都影响优先级判断。

### 1.2 事实准确性核查(对照代码)

准确的描述:

| 报告声明 | 代码证据 | 结论 |
|---|---|---|
| canonical key + tracking 参数剥离 | `scheduler/url_identity.py` | 准确 |
| 概率准入 threshold/floor + 诊断 | `candidate_discovery/pipeline.py:140` | 准确 |
| 哈希稀疏特征(URL/DOM 区域/anchor/context/title/惩罚) | `candidate_discovery/features.py:16` | 准确 |
| 加权水库采样 + 不确定度加权默认关 | `candidate_discovery/fast_feedback.py:21` | 准确 |
| shaped reward:duplicate→0、hub_credit 封顶 | `application/frontier_feedback.py:63` | 准确 |
| term miner:contrastive occurrence/document frequency + weighted log-odds + 边界熵 | `scoring/term_mining.py` | 当前无 host evidence/coverage gate；旧结论已取代 |
| "打分器仍以规则为主"([76]) | `pipeline.py:359`(ml 仅 0–20 加分) | 基本准确 |
| "内容层去重弱于 URL 层"([79]) | 签名数据流断裂,见下第 3 条 | 准确 |

需要修正/滞后的描述:

1. **FTRL 已接线但报告未提及——不过它只是规则分的有界加分项,且融合公式
   本身有结构缺陷。** `pipeline.py:358`:
   `priority = clamp(rule_score + ml_score × 20)`。三个问题:
   - 空模型 sigmoid(0)=0.5 → 冷启动所有非资产候选无条件 +10 分;
   - ml 项∈[0,20] **只能加分,不能把高规则分陷阱压到基线以下**——
     学习信号的惩罚侧在结构上被丢弃;
   - 训练门极窄(`frontier.py:370`):每页 ≤1 个 pending、已准入、成功抓回、
     显式 HTML、int page_topic_score;失败/challenge/非 HTML 直接丢弃特征,
     所以模型看不到网络失败与认证页等 utility 负例。
2. **"legacy 残留 `application/topic_learning.py`"([78])——文件已不存在**,
   scorer-version 机制已删除。
3. **内容签名数据流在审计基线断裂,现已修复**:simhash64/SHA 在
   `extract/readable_text.py` 生成,
   但 `page_quality_evidence()` 只透传 readable/ratio/block_count;默认
   baseline result 无顶层 `content_hash`,而 `frontier_content_signature.py:7`
   只读顶层字段 → 当时默认路径下窗口拿到 None。现实现已改为独立
   `readable_text_sha256` / `readable_text_simhash64` 字段、exact reward gate 与
   SimHash shadow window。
4. **隐私论证需限定**:LLM 经本地 codex CLI,但 provider/token 由
   `~/.codex/config.toml` 决定,可能仍连外部服务;隐私顾虑有条件成立。
5. 报告不知道 `g2_benchmarks/webkb_benchmark.py`、
   `docs/g2-dataset-benchmark.md` 已存在。

### 1.3 建议合理性评估

**接受(进执行方案):**
- 评估基准与 decision trace——形态为"修 parity + 扩展现有 WebKB replay +
  确定性 replay trace",不另建平行基准,不承诺严格 OPE(见 P1)。
- 去重级联——第一步是接通数据流,SimHash 先 shadow,且须与 CJK
  tokenization 同批修(见 P2)。
- CJK 处理——真缺口是 tokenization 粒度(FTRL 特征与 SimHash 两处),
  修复为"保留完整 run + 附加 bigram",不建 LID/分词器(见 P3)。
- term mining 生命周期——标签源改用现场 `score_topic_page()`,复用现有
  PENDING + evidence_json,不动 DDL(见 P4)。

**有条件搁置(需翻案论证):**
- **折扣后代信用(1–3 跳)**:已被 `docs/2026-07-12-g2-link-importance-grafts.md`
  §3 明确拒绝(需持久化边)。翻案前提:P1 replay 给出 bridge-recall 证据 +
  不存边的有界实现 + 显式翻案记录。技术上还需注意:FTRL `update()` 是
  绝对 label 步进,不存在"delta 修正",只能延迟单次训练;γ=0.5、reward≤1
  时信用上限 0.5,CAP 参数须 ≤0.5 才有意义。
- 独立 page-role/state/site-type 分类头:等 P1 误差分析。
- 失败结局(网络错误/challenge/非 HTML)是否应以低 reward 训练而非丢弃:
  现行丢弃是防瞬时故障污染模型的刻意决策,若要改须单独论证。

**拒绝(违背简化令或重复已有):**
River / Vowpal Wabbit、multilingual-e5、ClueWeb22 预训练、co-training、
PKUSEG/THULAC/jieba、LID 路由、全局 best-first(与轮转扫描定稿冲突)、
运行时逐页 LLM。

### 1.4 基准 parity 缺陷与准入问题的忠实表述

`docs/g2-dataset-benchmark.md` 的 WebKB replay 显示 current admission
Recall@200 = 0.026/0.045/0.000,全面低于 FIFO。但该基准的冷启动路径
(`webkb_benchmark.py:_cold_start_priority`)在 `score_candidate()` 后直接
返回,**没有加生产路径的 FTRL 融合项**;空模型下生产候选一律 +10 分,
显著改变 [20,60) 概率带内的位置。按 "+10" 语义复跑(本地 WebKB 数据,
10 随机种子)得到约:

| topic | 基准原值 | +10 语义复跑(均值) | FIFO |
|---|---:|---:|---:|
| course | 0.026 | ~0.25 | 0.490 |
| faculty | 0.045 | ~0.10 | 0.330 |
| student | 0.000 | ~0.002 | 0.474 |

结论的忠实表述:**准入/评分确实需要修**(仍全面低于不做 relevance 准入的
FIFO,student 几乎为零),但"生产准入已被实证严重饿死、student 必为零"
过强——现有数字是 parity 有缺陷的公共语料代理证据。由此,第一优先级是
修 parity 与融合公式,让基准能忠实回答"生产语义下差多少、改成什么样更好",
而不是在失真数字上直接上线探索配额。

---

## 1.5 本次复核新增修正

以下事项在开始实现前必须并入方案:

1. **生产与 benchmark 不得各自复制融合语义。** 提取唯一的纯函数负责
   `rule_score + ml_adjustment`、clamp 和参数校验;生产 pipeline、WebKB replay
   与参数扫描全部调用它。P0 parity 的验收不再是"手工补 +10",而是同一函数、
   同一 policy 参数、空模型预测 0.5 时结果逐候选一致。
2. **artifact hash 与 readable-text hash 分离。** artifact hash 表示存储对象身份,
   codec artifact 还包含 `source_url` 等 envelope 字段,不能替代正文去重。
   capture result 使用独立字段 `readable_text_sha256` 与
   `readable_text_simhash64`;frontier exact duplicate 只消费前者。
3. **CJK 修复覆盖第三处路径:**除 `features.py:_text_tokens` 与
   `readable_text.py:_TOKEN_RE` 外,`features.py:_path_tokens` 也会把连续 CJK
   path 合成单 token。共享 tokenizer 必须同时覆盖 anchor/context/title/path/
   readable text,并保留各通道独立的截断预算。
4. **P4 必须记录标签语义。** 每次 mining run 记录 topic-profile digest、
   `TOPIC_PAGE_SCORER_VERSION`、采样窗口/游标与输入 capture 集合 digest。
   先选取 capture 再现场评分,禁止继续用预抓取 `GetUrl.topic_score` 预筛语料。
5. **shaped reward 不能直接作为 term promotion 强门。** 该 reward 只覆盖
   fast-feedback 选中的成功 HTML,存在明显选择偏差。现阶段只能作为附加诊断,
   promotion 仍以跨 host、跨窗口 log-odds 稳定性和人工 review 为准。
6. **模型权重迁移必须由 replay 决定。** 旧公式不保留为生产兼容分支;
   现有 WAFT 权重在新公式下是否继续使用、重置或重新训练,必须由 replay 校准
   和模型 digest 记录决定。不能用"WAFT 文件格式兼容"替代模型语义迁移方案。
7. **可复现性是验收项。** 报告必须记录 commit、working-tree 状态、WebKB
   fingerprint、完整 seed 集合、命令、policy/profile/model digest 和产物路径。

## 1.6 当前执行状态

已落地:

- production 与 WebKB 共用 centered priority fusion;空 FTRL prediction=0.5 时 ML 调整为 0;
  `ml_priority_scale=40` 已进入 `url-filter-policy-v3`。
- WebKB parity baseline 已重跑,产物为
  `.artifacts/g2-benchmark/webkb-neutral-fusion-report.json`。中性融合修复了语义
  漂移,但默认 admission gates 仍显著落后 FIFO,所以没有擅自修改 floor/quota。
- readable-text SHA/SimHash 已以独立字段接通;SimHash 仅做 bounded shadow 计数,
  不改变 reward。
- anchor/context/title/path/readable text 共用 CJK full-run + bigram tokenizer。
- term mining 已改为 post-fetch `score_topic_page()` 标签,并对 PENDING 候选按
  run id 幂等累计 evidence;APPROVED/REJECTED 不自动复活。

尚未落地:

- P1 deterministic trace 与 production rollout gate。
- 探索配额、独立 role/state/site-type heads 和多跳 descendant credit。
- term promotion 的真实线上效果评估;当前 evidence 仍必须经过人工 review。

## 第二部分:执行方案(v4 优先级)

原则:不加新调度器、不加新第三方 ML 依赖、不新增生产表(见 P1 契约约束)、
复用既有接缝、每步 TDD、policy 开关默认关、本地 `make test` 绿。

顺序:**P0A 单一融合函数 + benchmark parity → P0B shadow trace →
P0C 融合/门槛/quota 联合校准 → P2.1 readable exact hash 接线 →
P3 共享 CJK tokenization → P2.2 SimHash shadow → P4 term 标签与生命周期 →
(其后依项目 trace 决定探索配额、独立分类头和多跳信用)**。

### P0 — benchmark parity + FTRL 融合修复(~1 周,最高优先级;P0A/融合已落地)

**P0A 单一实现:**新增纯函数作为唯一融合入口,生产与 benchmark 共用。
禁止 benchmark 通过硬编码 `+10` 或复制 pipeline 公式模拟生产。空模型预测固定
为 0.5,必须得到零 ML 调整。

**P0.1 parity**:`webkb_benchmark.py` 冷启动路径调用生产融合函数。benchmark
显式注入 prediction provider:空模型为 0.5;持久模型测试必须同时记录 WAFT 内容
digest,不能只记录 update_count。重跑三 topic 基线并更新
`g2-dataset-benchmark.md` 的表格与结论措辞。

**P0.2 融合公式中性化**:唯一生产公式为以 0.5 为中性点的形态:

```
ml_adjustment = (prediction − 0.5) × SCALE    # SCALE 初值 40,replay 校准
priority     = clamp(rule_score + ml_adjustment)
```

冷启动零调整(消除无条件 +10),模型可学惩罚(压制高规则分陷阱)。旧公式不作为
生产兼容分支保留;迁移期只允许 shadow 对照。
SCALE 与 20/60 门槛、概率曲线、quota 在修好 parity 的基准上做联合参数扫描,
指标:Recall@budget + frontier exhaustion + cost/positive(不允许单指标)。
student 零/极低召回的门槛校准是同一扫描的输出。

**P0.3 探索配额:降级为扫描输出,不预设方案。** 若扫描显示中性化融合 +
门槛校准后 FIFO 差距仍主要来自 below-floor 剪枝,再加有界探索配额
(per source-page 或 per apex,`admission_reason="exploration"` 诊断标记)。
动机的忠实表述:探索只能产出"成功抓回 HTML 且页面分低"的负例——
失败/challenge/非 HTML 的 pending 特征会被丢弃(`frontier.py`),
所以它改善的是 relevance 负样本覆盖,不是完整 utility 负例覆盖。

**验收**:parity 后基准数字发布;空模型冷启动逐候选零 ML 调整且生产/benchmark
一致。中性化本身不是性能通过条件;门槛、quota 和探索方案必须以三指标扫描
结果决定,不得在扫描前宣称 recall 改善。

### P1 — 确定性 replay trace(~1–2 周)

**目标**:项目自有决策可回放。**明确不承诺严格 off-policy evaluation**:
准入是"排序 + 带内 shuffle + 逐项随机抽样 + 成功 quota"的序贯过程
(`pipeline.py:140-172`),单候选边际 propensity 依赖同页竞争者,加上
below-floor 零支持、未准入无结果、后代不可观察、candidate set 随策略漂移,
IPS 类估计不成立。做的是**确定性 replay**:回答"换参数/换模型会准入谁"。

**记录内容**(每次 ingest):完整候选集(含被拒者)的 feature vector、
rule_score、ml_score、admission 决策与 reason、RNG 种子与抽样顺序、
quota 状态、策略参数 digest、**模型文件内容 digest + feature-schema 版本**
(`update_count` 不做版本——WAFT load 只验格式/维度/超参数,不同权重可同
count)、topic-profile digest、代码 commit、source-page/candidate 顺序摘要。

**存储契约**:`requirements-and-framework.md:182` 明确"不维护独立
append-only event 表、学习证据留在 row 上"。因此 trace 为 **opt-in、
TTL 有界的 JSONL artifact**,不新增生产表,默认关闭,由 policy 开关启用
于评测窗口。URL/query 可能含敏感值,artifact 默认只记录 canonical URL digest
和结构化特征;明文样本必须显式启用、限制目录权限并设置更短 TTL。

**验收**:同一 trace 上现行 vs 候选参数的确定性重放结果可复现;
`g2-dataset-benchmark.md` P2"项目自有 trace"诉求由此满足。

### P2 — 去重数据流接通(~1 周 + shadow 期,exact+SimHash shadow 已落地)

1. **exact hash 接线**:capture result 携带独立顶层 `readable_text_sha256`,
   `ExactSignatureWindow` 只消费该字段。artifact hash 继续留在 artifact/
   manifest 语义中,不得复用字段名冒充正文 hash。纯接线,先做。
2. **SimHash shadow**:simhash64 带上 result,窗口旁只记 shadow 命中计数进
   诊断,不动 reward;用 P1 trace 评估误杀率后再启用。启用时海明距离 ≤3
   查找用 4 段鸽笼分表(单前缀桶漏检)。
   **前置依赖:P3 的 CJK tokenization 修复**——`readable_text.py:25` 的
   `_TOKEN_RE = [\w]+` 同样把连续 CJK 并成单 token,CJK 页面 simhash 由
   少数巨型 token 主导;不修则 shadow 数据在 CJK 站点上误导。
3. **containment / 模板配额**:推迟到有 shadow 数据后。度量用有方向的
   containment:`|A∩B| / |A|`(A 为被检页,Broder 定义)。
   (v2 写的 `|A∩B|/min(|A|,|B|)` 是对称的 overlap coefficient,更正。)

**验收**:shadow 阶段出误杀样本清单;启用后重复浪费率降、Recall@budget 不降。

### P3 — CJK tokenization(~3–5 天,已落地)

**问题的忠实定性**:`features.py:_text_tokens` 与 `readable_text.py:_TOKEN_RE`
的 `\w` 含 CJK,连续中日文并成单 token。后果不是"特征为空"而是
**泛化差**——整段是稳定哈希桶,等价于句子级记忆特征,能精确匹配不能泛化。

**做法**:anchor/context/title/path/readable text 共用一个无第三方依赖的 tokenizer:
检测 CJK 码位 run,**保留完整 run token,
附加**该 run 的 bigram 序列(不替换——保留精确匹配信号,附加泛化信号,
对既有 FTRL 权重零破坏)。FTRL 侧沿用 `_TEXT_TOKENS_PER_CHANNEL` 截断;
SimHash 侧注意 bigram 会改变既有 CJK 页签名,启用时 shadow 窗口需重建。

**验收**:ja/zh 样本上 bigram 特征命中;拉丁语系特征输出逐字节不变
(回归测试);P2 shadow 在 CJK 站点的近重复判定合理性抽查。

### P4 — term mining 标签源与生命周期(~1 周,已落地)

**标签源修正(不动 DDL)**:正负语料现按预抓取 `GetUrl.topic_score` 划分
(`topic_term_mining.py`)。改为先按确定性 capture 窗口取样、加载 readable text,
再**现场调用 `score_topic_page()`** 得抓取后分数划分语料——不新增
`page_topic_score` 列。run evidence 记录 profile/scorer/input digest。

**证据累计(复用现有表)**:`_known_terms` 现把所有已知词永久跳过。改为:
**仅 PENDING** 词累加窗口统计到现有 `evidence_json`(JSONB,已存在于
`TopicTermCandidate`);APPROVED 跳过;**人工 REJECTED 永不自动复活**。
当 PENDING 词的跨窗口证据达标(跨 host 覆盖、log-odds 稳定)时在
evidence_json 置 `review_ready: true`,
浮入人审短名单。**不加 PROBATION 枚举、不建新表、人审门不变。**
shaped reward 仅附加为带 selection-bias 标记的诊断,不做 promotion 门。
mined 词对 FTRL 特征 shadow-only(只记诊断),是否开特征桶待证据。

**验收**:标签源切换前后 top-k mined 词对比报告;人审短名单通过率提升。

### 明确不做(本轮)

River/VW、e5、ClueWeb22、co-training、PKUSEG/THULAC/jieba、LID 路由、
全局 best-first、独立 role/state/site-type 头(待 P1 误差分析)、
后代信用(待翻案,见 §1.3)、失败结局进训练(待单独论证)、
LLM 控制面扩展(待 P0–P2 稳定,LLM 输出一律作为提案进人审)。

### 汇总

| 阶段 | 内容 | 工期 | 依赖 |
|---|---|---|---|
| P0 | benchmark parity + 融合中性化 + 参数扫描(探索配额为扫描输出) | ~1 周 | 无 |
| P1 | 确定性 replay trace(JSONL、opt-in、TTL;非 OPE) | 1–2 周 | P0 |
| P2 | 去重接线:hash → SimHash shadow → 方向性 containment | ~1 周+shadow | P1 观测;P2.2 依赖 P3 |
| P3 | CJK run+bigram(features.py 与 readable_text.py 同批) | 3–5 天 | 可并行,先于 P2.2 |
| P4 | term 现场 score_topic_page + PENDING evidence 累计 | ~1 周 | 独立 |

总计 ~4–6 周。每阶段单独可交付、policy 开关可回退,无 CI workflow,
本地 `make test` 验收。
