# Codec 数据集基准与修复记录

本文记录主线三 template-tree codec 的外部数据集测试、确定性模板选择模拟、
失败证据、修复门槛和扩容协议。基准入口为
`scripts/benchmark_codec_datasets.py`，实现不得导入或调用真实 LLM。

截至 2026-07-18，确定性数据集结果仍以 §14 为准；当前 Prompt v29 / Guide v25 的真实 Codex authoring 过程与
repair 精度在 `docs/site-ai-codex-prompt-evaluation.md` §15--§16 记录。§5--§13 保留历史演进，不应拿其中旧
speedup 覆盖 §14 的同代码复测。post-v24 顺序不变性已在相同确定性代码上完成，见 §14.5；v27/v24 新增
raw-text/embedded-data maximality 排除和 repair progress gate，但尚未产生新的 SWDE/Dragnet dataset/scaling 报告，
不能改写 §14 的速度或准确率数字。v29/v25 只改变生成期 prompt handoff、budget fail-closed 和 target-local repair
gate；r61/r63/r65 的真实 synthetic staging 与 r62/r64/r66/r67 的失败不会进入 §14 的确定性字段、速度或顺序分母。

## 1. 范围与原则

测试覆盖五条相互独立的能力链路：

1. 从同站页面归纳恰好一个统一 `Template`，用局部/根部 `oneof` 表达结构形态，生成
   `codec.html` 并编译为 `Plan`；
2. 在 induction、development、holdout 页面上执行 `assert_extract()`；
3. 校验 codec 固定点、masked round-trip、治理物化和受控 mutation；
4. 用 SWDE gold value 测结构化字段提取，用 Dragnet gold text 测正文保留和噪声泄漏；
5. 用确定性策略评估统一 codec 的 form 路由和字段选择，并以 oracle 仅计算上界。

统一归纳遵守三个硬规则：字段值、文本和属性值差异只生成 `var`；只有 DOM 结构差异才进入
`oneof`/`var` 判定；没有至少两个重复、互不兼容 DOM 形态时，不允许生成一页一个 form，退回
一个 `rich_html var` 并输出紧凑 `structural_decisions` 证据。证据仅供后续模型或人工判断，测试
不会调用、模拟或伪造真实 LLM。

用户原始描述中的 `jacknet` 按网页正文抽取领域最接近且有公开数据的
**Dragnet** 解释。仓库和公开数据源中没有找到同用途的 Jacknet 数据集。

所有策略均为纯确定性代码：

- `identity`：不修改归纳结果；
- `maximal`：先最大化 induction 样本覆盖，再最大化冻结 literal bytes；这是当前主选；
- `balanced`：按自然页状态、residual 和复杂度选候选；
- `supervised`：只用 development 标签学习临时洞名到 SWDE 字段的映射；
- `conservative`：自洽、固定点和治理任一不通过就 abstain；
- `evidence`：只根据 `profile_codec_holes` 的观测标 volatile；
- `aggressive`：把所有变化 scalar 标 volatile，作为过度删除负对照；
- `oracle_*`：使用标签计算能力上界，不计为可部署成绩。

`maximal` 不读取 development/test 状态或标签。heldout `drift` 是 repair signal，不能反向
淘汰生成页自洽的最大模板；`balanced`、`supervised` 和 `oracle_*` 仅保留为比较轨。

benchmark 模块有 AST 测试，禁止导入 OpenAI、agent、provider 或生成 runner；
每份报告固定输出 `uses_real_llm: false` 和
`llm_policy: deterministic-candidate-simulation-only`。

## 2. 数据集与本地布局

原始数据均放在 gitignored 的 `.artifacts/codec-benchmark/`，不提交网页、gold
正文或派生 block 标签。

### 2.1 SWDE

- 数据镜像：`W1ndness/SWDE-Dataset`；调查时固定提交
  `e6f48bcbc9adc8adddcc596e954e2b9454bd7be8`；
- 8 个 vertical、80 个站点、124,291 页、32 个属性、320 个 ground-truth 文件；
- 展开 HTML 约 7.688 GiB，必须按站流式读取，不能整体载入；
- ground truth 的 `<NULL>` 映射为空集合，多作者/地址等保留为多值；
- HTML 用 `utf-8-sig` 加 `surrogateescape` 读取，原始页面内容仍用于 byte-faithful
  round-trip。

当前本机子集：

- `camera/camera-beachaudio(247)`；
- `camera/camera-newegg(220)`；
- `nbaplayer/nbaplayer-espn(434)`；
- `nbaplayer/nbaplayer-wiki(420)`；
- 对应 `groundtruth/camera` 和 `groundtruth/nbaplayer`。

### 2.2 Dragnet

- 数据源：`seomoz/dragnet_data`；调查时固定提交
  `95559bee8812387d8e2cca2e8090004319ab9602`；
- 官方固定划分为 966 train、415 test，共 1,381 页；
- 原始 gold 是正文/评论文本，不是 DOM path 或结构化字段；
- 本基准从 gold text 构造同模板正文槽和噪声槽，用于测正文 recall、boilerplate
  leakage、volatile 标注和 round-trip；不把 Dragnet 伪装成模板选择标签集。

Dragnet 为 AGPL-3.0；SWDE 镜像虽声明 Apache-2.0，但其中包含第三方网页抓取，
因此仓库只提交 adapter、manifest、测试代码和聚合报告说明。

网络不可用时使用本机代理 `http://127.0.0.1:20171`：

```bash
rtk git -c http.proxy=http://127.0.0.1:20171 clone --depth 1 \
  https://github.com/seomoz/dragnet_data.git .artifacts/codec-benchmark/dragnet_data
rtk tar -xzf .artifacts/codec-benchmark/dragnet_data/dragnet_HTML.tar.gz \
  -C .artifacts/codec-benchmark/dragnet_data
rtk tar -xzf .artifacts/codec-benchmark/dragnet_data/dragnet_Corrected.tar.gz \
  -C .artifacts/codec-benchmark/dragnet_data

rtk git -c http.proxy=http://127.0.0.1:20171 clone --depth 1 --filter=blob:none --sparse \
  https://github.com/W1ndness/SWDE-Dataset.git .artifacts/codec-benchmark/swde
rtk git -C .artifacts/codec-benchmark/swde \
  -c http.proxy=http://127.0.0.1:20171 sparse-checkout set \
  'camera/camera-beachaudio(247)' 'camera/camera-newegg(220)' \
  'nbaplayer/nbaplayer-espn(434)' 'nbaplayer/nbaplayer-wiki(420)' \
  groundtruth/camera groundtruth/nbaplayer
```

## 3. 可复现切分

SWDE 在站内按 `sha256(seed|vertical|site|page_id)` 排序，固定 seed 为
`webarchiver-codec-bench-v1`。induction、development、test 是连续且互斥的嵌套切分，
扩大 `k` 时不会重排页面顺序，但 dev/test 起点会随 `k` 移动，因此 k=2 与 k=5 的 heldout
不能解释为同页因果对比；多页生成速度和 in-sample 精度由固定前缀的 scaling benchmark 比较。
SWDE 字段映射只能在 development 学习，test 只评分。

Dragnet 使用明确指定的官方清单（当前基准为 `training.txt`），再按固定 seed 选源页面。每个源页面生成多个
可控变体，induction 变体和 holdout 变体严格分离。

Exact-repeat 命令：

```bash
rtk python3 scripts/benchmark_codec_datasets.py \
  --swde-root .artifacts/codec-benchmark/swde \
  --dragnet-root .artifacts/codec-benchmark/dragnet_data \
  --site camera/beachaudio \
  --site camera/newegg \
  --site nbaplayer/espn \
  --site nbaplayer/wiki \
  --max-swde-pages-per-site 10 \
  --induction-count 2 \
  --dev-count 2 \
  --test-count 2 \
  --dragnet-cases 4 \
  --output .artifacts/codec-benchmark/report-maximal-k2-v3.json
```

Induction scaling 命令：

```bash
rtk python3 scripts/benchmark_codec_induction.py \
  --swde-root .artifacts/codec-benchmark/swde \
  --site camera/beachaudio --site camera/newegg \
  --site nbaplayer/espn --site nbaplayer/wiki \
  --count 2 --count 5 --count 10 \
  --output .artifacts/codec-benchmark/report-induction-comparison-k2-k5-k10-v4.json
```

## 4. 指标定义

### 4.1 模板生成与治理

- candidate/compilable candidate 数、compile failure 分类；
- 在 tracemalloc 开启条件下测得的 induction wall time、induction/group 分离 peak、codec bytes 和 hole 数；
- maximal candidate 的 sample count、递归 frozen literal bytes、hole/codec bytes，以及每页 induction 吞吐；
- in-memory Template 与 serialized Plan 的 induction-page `ok` 率；
- `to_codec_html(from_codec_html(codec)) == codec` 固定点率；
- `prepare_codec_template()` 治理通过率及拒绝原因；
- singleton rate、候选 codec SHA-256、所有 selector 的原始 score 和 API candidate exposure rate。

### 4.2 提取与保真

- SWDE field micro/macro precision、recall、F1；
- 页面 exact match、集合值 micro/macro F1、mapped attribute rate、extra-value rate；
- natural status confusion、drift reason histogram、residual ratio mean/p95；
- repair-signal rate、每页 drift item 数，以及与生产 evidence 同源、最长 300 字符的 `drift_hint`；
- masked round-trip rate、unexplained residual bytes/rate；
- assert mean/p50/p95、pages/s；每个 rate 同时保留可复算的 count/denominator。

### 4.3 Mutation

Mutation 分成 `induction` 与 `test` 两轨。induction 轨的 baseline 必须 100% `ok`，用于验证
assert 契约；test 轨只描述 heldout 可适用覆盖，不能因 maximal 页面自然 drift 而污染硬门。

- 空白/缩进改变应保持 `ok`；rich HTML record 用 canonical whitespace 比较，同时保留 exact record 指标；
- 数据值替换只在 gold 与 baseline atomic extracted value 对齐时适用，并应保持 `ok`；
- 必填值删除只在上述值来自 required stored scalar hole 时适用，并应为 `extract_incomplete`；
- 稳定结构修改应被 `drift` 或 `route_mismatch` 检出；
- foreign site 页面应为 `route_mismatch`；
- 属性重排、单双引号和合法无引号变体应避免 false drift；
- 属性名或稳定属性值变化仍必须检出。

### 4.4 统一 form 路由与 LLM 可读证据

- form discriminator coverage、strict/acceptable form accuracy、form-label ambiguity、
  wrong-route rate；
- train/test form coverage、未知 form、同 vertical/cross vertical false accept；
- 同 vertical hard negatives 与跨 vertical easy negatives 分开报告；
- URL-aware 和 structure-only 两轨，后者屏蔽 `<base>`、canonical、绝对域名和站点 ID。

### 4.5 Dragnet 正文策略

- useful-content recall；
- noise leakage rate；
- volatile precision/recall/F1；
- natural assert `ok`、content-complete-without-labeled-noise、round-trip；
- evidence-to-oracle regret，并用 aggressive 策略验证过度 volatile 的数据损失。

### 4.6 可审计性与失败语义

- 顶层 `status` 为 `ok`、`partial` 或 `failed`，并输出机器可读 `status_reasons`；CLI 对
  `partial/failed` 返回非零，输出文件使用同目录临时文件原子替换；
- 每个 SWDE split 和 Dragnet train/test 都输出 page ID、HTML byte count/content SHA-256、
  annotation SHA-256、partition fingerprint 和跨 partition ID/content-hash overlap；
- 数据集层输出本次实际加载输入的 fingerprint；它证明本次输入一致，但不替代上游 Git commit；
- 所有候选输出 codec SHA-256、三种原始 selector score、固定点/治理/自洽状态，并明确同分时按
  candidate index 破平；oracle test score 只作为上界，不参与 `supervised` 选择；
- URL-aware 与 structure-only 使用相同 train/test page ID；structure-only 同时屏蔽 `<base>`、
  canonical、absolute URL 和 site token，并把 URL 置空；
- benchmark 直接及确定性依赖面有 AST guard，端到端测试同时禁止 socket 和 subprocess。
  这是工程回归防线，不宣称对任意动态 Python 代码作形式化证明。

### 4.7 多页归纳速度

完整 benchmark 的 tracemalloc 会显著放大大型页面 wall time，因此速度另由
`scripts/benchmark_codec_induction.py` 在关闭内存跟踪的条件下测量。每个站点、每个 k 只加载一次
固定前缀，历史 oracle `induce_legacy(samples)` 与生产默认 `induce(samples)` 共享同一 input
fingerprint。legacy 保留 clustered multi-codec 契约；production 使用无 page-pair clustering 的
统一单 codec 契约。两者分别通过生成页 zero-drift、round-trip、fixed point 和治理硬门后才比较
速度与质量，不再要求 codec digest 相等。执行顺序按 fingerprint 确定性交错，减少固定先后顺序
带来的热缓存偏差。计时区间严格只包含 inducer 调用，codec 编译、治理、assert、round-trip 和字段
评分均在区间之外。

报告同时保留：

- 每站每 k 的两实现 wall time、seconds/page、pages/s 和 production speedup；
- 每站与聚合相邻 k 的 wall-time/seconds-per-page 增长倍率；
- 每站和按 k 聚合总时间的 log-log 幂律斜率；
- 两实现总归纳时间、归一化 seconds/page 和总相对加速；
- 生成页 zero-drift、masked round-trip、fixed point、治理与 in-sample field precision；
- legacy candidate union coverage、production form count/coverage、模板尺寸、字段质量差与 codec digest 诊断。

性能比较只有在两实现分别通过生成页硬门后才有效；两侧允许契约和 codec digest 不同，但必须独立
达到生成页全覆盖、零 drift、round-trip、fixed point、semantic fixed point 和治理通过。完整
benchmark 继续负责 peak memory，两种时间不得混写。若 `induce_legacy` 尚不可用，脚本
fail-closed，不会悄悄用 production 实现冒充历史对照组。

## 5. 2026-07-14 修复前基线

报告：`.artifacts/codec-benchmark/report-final-k2.json`。总耗时约 99 秒，加载
4 个 SWDE 站点，3 个完成候选评测，Newegg 在编译前失败；另完成 4 个 Dragnet
构造案例。

| 站点 | candidates | compilable | Template induction ok | Plan induction/test ok | fixed point | governance |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| camera/beachaudio | 2 | 2 | 0% | 0% / 0% | 0/2 | 2/2 |
| camera/newegg | 1 | 0 | 0% | n/a | n/a | n/a |
| nbaplayer/espn | 2 | 2 | 0% | 0% / 0% | 0/2 | 2/2 |
| nbaplayer/wiki | 1 | 1 | 0% | 0% / 0% | 0/1 | 0/1 |

汇总结果：

- SWDE field micro/macro F1、record exact、round-trip 均为 0；这些数值被无效模板
  主导，不能解释为字段算法的真实上限；
- conservative coverage 为 0，属于正确 abstain；
- 可编译候选治理通过率 80%；Wiki 被拒绝，原因为
  `embedded JSON carrier lacks structural align plan: script`；
- profile/relation development sample skipped rate 均为 100%，存在只观察幸存 `ok`
  样本的偏差；
- mutation 中 foreign rejection 和稳定结构检出均为 100%，但其余为 0%，因为自然页
  已全部 `route_mismatch`；
- 混合归纳得到 3 个候选、2 个可编译，工具只暴露 1 个，exposure 为 33.3%；
  Top-1 为 0，8/8 页面 unrouted；
- root oneof 可编译，但治理以 `codec template must contain at least one literal anchor`
  拒绝，8/8 holdout 仍 route mismatch；
- `k=5` ESPN 额外暴露 `fb:like_href` 非法 provisional name，以及由贪心聚类产生的
  singleton 候选。

高频 drift reason 为 `anchor:anchor_missing`、`slot:slot_absent`、
`iterator:too_few_items`、`json:json_carrier_unparseable` 和
`route:root_anchor_absent`。

Dragnet 四案例结果可用，说明构造和指标本身有效：

| 策略 | content recall | noise leakage | volatile F1 | round-trip |
| --- | ---: | ---: | ---: | ---: |
| identity | 100% | 21.13% | 0% | 100% |
| evidence | 100% | 0% | 100% | 100% |
| aggressive | 0% | 0% | 34.87% | 100% |
| oracle | 100% | 0% | 100% | 100% |

`evidence` 到 oracle regret 为 0；`aggressive` 丢失全部正文，证明负对照确实能发现
过度 volatile 的破坏。

## 6. 根因与修复清单

1. iterator signature 跨父节点全局复用，把无关的 `<div>`/`<meta>` 单例折叠成伪 iterator；
2. optional/iterator 边界缺少可编译的 leading anchor，且控制属性可能泄漏进 literal；
3. iterator count 被插到自闭合 `/` 之后，parser 又不清除 `void` 标签控制属性，破坏固定点；
4. provisional name 直接吸收 namespace 字符，产生 `fb:like_href` 等 marker 非法字段；
5. JSON carrier 在样本不可解析或 align 为空时仍被标 embedded；
6. 聚类采用首代表贪心 Jaccard，输入顺序改变会产生不同 cluster/singleton；
7. `induce_page_codec()` 只返回 `templates[0]`，未知 page type 静默 fallback；
8. profile/relation 只统计 `status == ok`，丢弃仍有 extracted record 的 partial evidence；
9. root oneof 在 Plan、治理和 runtime schema 三处契约不一致；
10. `derive_codec_meta()` 会覆盖 `record_schema.oneof_forms`；
11. 属性顺序/引号等价变化缺少受控回归，可能产生 false drift；
12. 生成候选没有以 induction self-consistency 作为硬门，后续指标被坏模板污染。

### 6.1 Benchmark 自身审计与修复

本轮同时审计了测试工具自身，避免用错误量尺评价 codec：

1. `split_group()` 原先允许负 `dev_count/test_count`，Python 负切片可令 test 与 induction
   重叠；现在 benchmark 配置要求非空 dev/test，底层 split 至少拒绝负数；
2. Dragnet split 拼写错误原先静默选择 `test.txt`；现在只接受明确枚举；
3. SWDE selector 未匹配、ground truth 目录缺失、属性文件为空或页面缺任一属性标签均 fail-closed，
   不再让空属性产生伪 `record_exact_rate=1`；
4. mixed-template probe 原先位于异常隔离之外，长跑末尾一次异常会丢失整份报告；现在 URL-aware
   和 structure-only 各自隔离，dataset 结果仍写入 partial report；
5. 失败组启动的 tracemalloc 原先可能不关闭并污染后续组；现在外层 `finally` 兜底，induction
   peak 与完整 group peak 分开；外部已开启 tracer 时不伪装成组内 peak；
6. `compile_codec_html()` 原先使用全局 Plan cache，compile time 受同进程历史运行影响；benchmark
   所有编译现均显式 `cache=False`；
7. `round_trip_rate` 原先缺 passed count；字段、round-trip、Dragnet role 和 mutation 现均保留
   pooled numerator/denominator，避免 mean-of-means 掩盖支持量；
8. mixed candidate 训练覆盖并列时原先由 `Counter` 输入顺序任意贴单标签；现在主标签按字典序
   确定破平，同时保留完整 acceptable set，并报告 Top-1/Top-3/MRR、candidate overlap、
   route ambiguity、unrouted、wrong-route 及同/跨 vertical pairwise false-accept；
9. Dragnet `selection_exact_rate` 实际允许未标注额外值，名称过强；现改为精确的
   `content_complete_without_noise_rate`；
10. 稳定结构 mutation 原先总改页面尾部 `</body>`，可能只命中 residual；现在只修改 Plan 中
    唯一出现、实际受 assert 的 literal/dynamic tag，无合格锚时记为 not applicable；
11. gold data/required-empty mutation 原先可改到未提取值或 optional hole；现在必须与 baseline
    atomic record 对齐，required-empty 还必须命中 required stored scalar；
12. whitespace 的 rich HTML 只因缩进不同而 exact record 不等，原先会误判；现在同时报告
    exact 与 canonical semantic record preservation，严格判定采用声明的 preservation mode。

### 6.2 Codec 实现修复

本轮不只修 benchmark，也修复了 codec 本身暴露出的确定性错误：

1. semantic fixed-point 的洞地址改为局部 ordinal，避免相邻 literal 合并造成同一语义模板被
   错判为不一致；
2. residual 扫描补齐最后锚点之后的页面尾段，恢复 Newegg 的 byte-faithful round-trip；
3. root oneof 在编译、治理、schema 和 runtime assertion 中采用同一契约；
4. 属性匹配先走 exact 快路径，再按完整属性名和值做语义比较；属性顺序、单双引号和合法无引号
   不再产生 false drift，稳定属性名和值仍受断言；
5. optional scalar、embedded JSON carrier、非法 provisional field name、iterator 局部上下文、
   profile partial evidence 和工具候选暴露分别补齐；
6. 候选生成增加 conservative envelope 与按 gap 细化的 hybrid candidate，在结构泛化和原子字段
   之间提供可选择的候选，而不是让一个过拟合模板垄断结果；
7. selector 改为 development evidence 的词典序排序，先比较自然状态覆盖和路由覆盖，再比较字段
   F1、残差和复杂度；只有 `oracle_test_upper_bound` 使用 test label，且仅作为上界；
8. token 扫描和 Myers trace 减少重复遍历与 trace 复制，候选 codec SHA 保持不变；
9. whitespace mutation 改为 tokenizer-aware，只修改标签之间的缩进，不碰 `script`、`style`、
   `pre`、`textarea`、`title` 等 raw-text 内容；
10. mixed selection 将同标签多候选命中定义为 `candidate_overlap`，将跨确定性 route label 命中
    定义为 `route_ambiguity`，不再用一个含混的 `ambiguity_rate` 同时表达两件事。

修复应保持实现紧致：删除错误抽象优先于增加兼容分支；旧行为只有在存在明确调用方或
契约测试时保留。每个根因必须先有最小复现，再通过原基准验证，不以 synthetic 单测替代
真实页面证据。

## 7. 扩容前验收门

精确重跑第 3 节的同一命令，以下条件全部满足后才允许增加 `k` 或站点：

- 4/4 SWDE 站点至少产生一个可编译候选；
- maximal 候选覆盖其全部 induction 页，in-memory 和 serialized replay 均为 100% `ok`、零 drift；
- codec 固定点、治理物化均为 100%；
- candidate exposure 为 100%，未知 page type 明确失败；
- profile/relation 对有 extracted record 的 partial 样本不再跳过，状态计数可审计；
- root oneof 编译、治理、per-form schema 和 runtime assertion 一致；
- induction mutation 轨 baseline coverage 为 100%；对有 applicability 的 whitespace、数据变化、
  必填删除、稳定结构、foreign route mutation，
  status/record/round-trip 分指标达到 100%；无适用样本必须明确显示 `total=0` 和 coverage，
  不得把不可适用伪装成失败或成功；
- 属性重排/等价引号 false-drift 为 0，真实属性变化检出率为 100%；
- 所有 eligible 页面 masked round-trip 为 100%，同时独立报告 eligible coverage；
- heldout `drift`、`extract_incomplete` 和 `route_mismatch` 按原因和 `drift_hint` 计 repair load，
  不作为 maximal induction 失败；
- SWDE field F1 必须从 0 明显上升；若单站仍为 0，报告中必须给出字段映射或边界根因，
  不能用总体均值掩盖。

性能只允许在语义门通过后比较。速度使用无 tracemalloc scaling benchmark；peak memory 使用完整
benchmark。两者均按站报告，不能用总体均值掩盖单站热点。

## 8. 扩容协议

扩容按阶段进行，每阶段保留前一阶段完整报告用于回归：

1. **Exact repeat**：4 站，`k=2/dev=2/test=2`，只验证修复前后因果；
2. **Local depth**：同 4 站依次跑 `k=5`、`k=10`，development/test 扩到 8/12；
3. **Vertical smoke**：每个 SWDE vertical 固定选择 2 站，每站 64 页，约 1,024 页；
4. **Medium**：80 站各 200 页，共约 16,000 页，Dragnet 全量 1,381 页；
5. **Full**：SWDE 124,291 页加 Dragnet 全量，按站独立进程记录 timeout/OOM。

每个阶段必须报告与前阶段相同的核心指标，并新增 candidate-count 曲线、shuffle stability、
站点分位数和失败 bucket。扩大样本后如任一 P0 门回退，停止继续扩容，先保存失败页面 ID、
候选 codec digest 和确定性 seed，再回到最小复现修复。

## 9. 历史 Supervised Exact Repeat

> **2026-07-14 失效声明**：本节至第 11 节记录 `supervised` 作为主选时的历史结果，
> 不再代表当前 maximal 语义。当前代码和正式复核见第 12 节。

最终同配置报告为
`.artifacts/codec-benchmark/report-final-fixed-k2-v5.json`。报告顶层
`status=ok`、`status_reasons=[]`、`uses_real_llm=false`，策略声明为
`deterministic-candidate-simulation-only`，总耗时 211.02 秒。4/4 SWDE 组和 4/4
Dragnet case 均完整执行。

本次实际加载输入的指纹为：

- SWDE：`93a564f86c304f996f7ac5ecf8f6ee885eaf29d96c99983c42a7b82eb89c4bbe`；
- Dragnet：`0ccedca14f77ce628c95b2c57de3037f9c69e35cf9a1cb696fd45d4673d66274`。

修复前报告尚未输出输入指纹，因此不能反向证明旧报告与新报告字节级相同；可确认的是两次使用
相同固定 seed、站点、样本数配置，且本地数据目录未更换。v5 的 page/split/input 指纹作为后续
重跑的比较锚点。

| 验收项 | 修复前 | v5 exact repeat |
| --- | ---: | ---: |
| 完成 SWDE 组 | 3/4 | 4/4 |
| 可编译候选 | 5/6 | 27/27 |
| induction self-consistency | 0% | 100% |
| codec text / semantic fixed point | 0% | 100% / 100% |
| governance | 80% | 100% |
| heldout natural `ok` | 0/6 | 8/8 |
| masked round-trip | 0/6 | 8/8 |
| profile skipped | 100% | 0% |
| singleton candidate | 有 | 0% |

### 9.1 字段提取与确定性 Selector

当时的部署侧选中策略为 `supervised`：只用 development 页面学习 provisional field 到 SWDE 属性的
映射和候选排序，不读取 test 标签。`oracle_test_upper_bound` 单独保留用于计算上界；本轮
supervised 的 oracle regret 为 0，但这不代表调用了实际 LLM。

| 站点 | selected | holes | heldout | field micro-F1 | TP/FP/FN |
| --- | ---: | ---: | ---: | ---: | ---: |
| camera/beachaudio | 2 | 13 | 2/2 `ok` | 0.6154 | 4/0/5 |
| camera/newegg | 5 | 8 | 2/2 `ok` | 0.2222 | 1/1/6 |
| nbaplayer/espn | 3 | 6 | 2/2 `ok` | 0.4000 | 2/0/6 |
| nbaplayer/wiki | 1 | 4 | 2/2 `ok` | 0 | 0/0/8 |

四站 field micro-F1 的站点均值为 0.3094，pooled F1 为 0.35，合计 TP/FP/FN 为
7/1/25。四站 record exact 均为 0；mapped attribute rate 依次为
66.7%、33.3%、25%、0%，extra-value rate 依次为 84.6%、87.5%、83.3%、100%。

Wiki 暴露了当前最明确的边界问题：44-hole 细粒度候选在 extractable 口径上能命中字段，但
heldout 2/2 drift；4-hole 保守候选 heldout 2/2 `ok`，却把 infobox 包在 coarse rich region 中，
字段 F1 为 0。当前实现尚未同时满足 Wiki 的结构泛化和 infobox 原子边界。
曾评估按共同 `<th>` 标签逐行细化的 bounded candidate；它没有改变 Wiki 的 dev/test 状态或
F1，且会扩大候选预算，因此未保留为无效兼容分支。

| 策略 | heldout `ok` | pooled field F1 | pooled extractable F1 | 说明 |
| --- | ---: | ---: | ---: | --- |
| default | 2/8 | 0 | 0.5455 | generation order，过拟合候选较多 |
| balanced | 8/8 | 0 | 0 | 只看状态、路由、残差和复杂度 |
| supervised | 8/8 | 0.35 | 0.35 | development 字段证据 |
| oracle upper bound | 8/8 | 0.35 | 0.35 | test label，仅评估上界 |

### 9.2 Mutation、Routing 与 Dragnet

Mutation 先要求自然 heldout 为 `ok`；本轮 baseline coverage 为 8/8。所有实际 applicable 的
mutation 严格条件均为 100%，但必须连同分母解释：

| Mutation | applicable | 结果 |
| --- | ---: | --- |
| whitespace | 8/8 | status + semantic record + round-trip 全通过 |
| attribute order / quote / unquoted | 各 8/8 | exact record + round-trip 全通过 |
| stable attribute / stable structure | 各 8/8 | 全部检出 |
| foreign site | 4/4 | 全部 `route_mismatch` |
| data change | 5/8 | 5 个适用样本保持 `ok` 且 round-trip 通过 |
| required value empty | 5/8 | 5 个适用样本为 `extract_incomplete` |

data-change 与 required-empty 的 62.5% coverage 是样本适用性不足，不是 3/8 失败。改动前
的 1/8 主要由整页重复值导致的错误定位造成；现在 mutation 使用 render span 与 residual
坐标定位对应 atomic hole，但仍要求 gold 与 baseline record 对齐。负向 mutation 的
round-trip 不应解释为保真目标；stable/foreign 的目标是拒绝变化。

URL-aware 与 structure-only 使用相同 12 个 heldout 页面。两轨 Top-1、Top-3、MRR、
acceptable-set accuracy 均为 100%，unrouted 和 wrong-route 均为 0；同 vertical hard negative
为 0/56 false accept，跨 vertical easy negative 为 0/112。每页均有多个同标签 hybrid candidate
命中，因此 `candidate_overlap=12/12`；跨 deterministic route label 的
`route_ambiguity=0/12`。v3 把前者写成 100% ambiguity 是指标命名错误，v5 已纠正。

Dragnet evidence 策略保留正文 90/90、泄漏噪声 0、volatile F1 100%、
content-complete-without-noise 8/8、round-trip 8/8，oracle regret 为 0。identity 同样保留
正文 90/90，但泄漏 24 个噪声值，pooled leakage 为 21.05%；aggressive 删除正文 90/90，
volatile F1 仅 34.87%，证明指标能识别过度 volatile。

### 9.3 回归与性能边界

最终代码完成以下验证：

- 非 integration 全量测试：1,681 passed；另有 15 个 integration 测试按默认 marker 排除；
- benchmark 聚焦测试：33 passed；template-tree 定向测试：102 passed；
- `py_compile` 通过；
- `git diff --check` 通过。

开发期 profile 曾用于定位 iterator 扫描与 Myers trace 的时间/内存热点，但旧实现的原始 profile
输出未作为 artifact 保存，因此本报告不把开发期估算值写成可复算的正式性能结论。v5 记录的
四站 induction wall time 分别为 8.25、30.08、9.26、45.99 秒，benchmark group peak 分别约
8.6、34.7、6.6、69.9 MB；这些数字只用于以后在同一 instrumentation 下回归。

## 10. 历史 Local Depth 复核与停止决定

最终代码已按同一配置正式重跑 k=5，报告为
`.artifacts/codec-benchmark/report-expanded-k5-dev8-test12-v1.json`：
`k=5/dev=8/test=12`、4 个 SWDE 站点、`dragnet-cases=0`。报告本身
`status=ok`，但这只表示执行完成，不代表第 7 节验收门通过。

| 指标 | 旧代码诊断 | 最终代码 k=5 |
| --- | ---: | ---: |
| heldout `ok` | 14/48 (29.17%) | 15/48 (31.25%) |
| heldout status | 14 ok / 20 drift / 14 route | 15 ok / 23 drift / 10 route |
| induction self-consistency | 80% | 95% |
| atomic field pooled F1 | 0.0711 | 0.0711 |
| extractable pooled F1 | 0.4659 | 0.4981 |
| eligible round-trip | 14/14 | 15/15 |
| mutation baseline coverage | 29.17% | 31.25% |
| profile skipped | 25% | 0% |
| singleton candidate | 20% | 20% |
| mixed Top-1 / acceptable-set | 58.3% / 58.3% | 58.3% / 58.3% |

最终代码的站点结果为：BeachAudio 4/12 `ok`、Newegg 9/12、ESPN 1/12、Wiki 1/12；Wiki
仍有 8/12 route mismatch。URL-aware 与 structure-only 的 route ambiguity 都是 0，但两轨
unrouted rate 都是 41.67%，说明失败是候选覆盖不足而不是跨标签误路由。k=5 的 atomic field
F1 没有改善，且 baseline 只有 15 页，因此 data-change/required-empty 均无适用样本。

因此停止 k=10、更多站点和全量数据：结构泛化、字段边界和 mutation applicability 三个 P0
仍未关闭。下一次扩容必须先修复并用同一 k=2 exact repeat 证明回归，再重新进入 k=5。

## 11. 历史未关闭风险与下一步

v5 仍由报告自动列出三个 P0，不能以总体 `status=ok` 掩盖：

1. structured field extraction：field micro-F1 mean 仅 0.3094，尤其 Wiki 为 0；
2. data-change applicability：5/8；
3. required-empty applicability：5/8。

下一轮应先让候选暴露更多稳定的原子字段地址，并继续扩大 gold-aligned atomic hole 的覆盖；
mutation 已能精确定位已提取 hole 对应的页面 span，不再依赖值在整页唯一出现。修复后必须再次
运行同配置 exact repeat；只有这三个 P0 不回退、k=5 的 heldout 泛化和字段门通过第 7 节门槛，
才继续 k=10 或增加 vertical。

## 12. Maximal 语义正式复核

本节使用当前代码，取代第 9 至 11 节的 supervised 结论。所有报告均为
`uses_real_llm=false`，策略为纯确定性代码；没有调用、模拟调用或联网访问任何真实 LLM。

### 12.1 本轮新增量尺

- 主选固定为 `maximal`：sample count 最大，其次 frozen literal bytes 最大；heldout drift 不参与淘汰；
- mutation 分成 induction/test 两轨，induction baseline 必须全部 `ok`；
- natural 指标新增 repair-signal rate、drift items/page 和 round-trip eligible coverage；
- `drift_evidence` 新增最长 300 字符、稳定排序去重的 `drift_hint`，完整 drift 仍保存在 inline/sidecar；
- 新增无 tracemalloc 的 `scripts/benchmark_codec_induction.py`，专测多页归纳真实 wall time；
- 新增生成页零 drift、渲染等价 HTML round-trip、drift hint 和 induction scaling 单测。

### 12.2 k=2 Exact Repeat

报告：`.artifacts/codec-benchmark/report-maximal-k2-v3.json`。配置与历史 v5 相同：4 站、
`k=2/dev=2/test=2`、4 个 Dragnet case。总耗时 253.87 秒，输入 fingerprint 与历史 v5 相同。

| 站点 | maximal | literal bytes | holes | induction | heldout | extractable F1 | traced induction | peak |
| --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| BeachAudio | 0 | 45,386 | 212 | 2/2 `ok` | 2 drift | 0.6154 | 8.48s | 6.6MB |
| Newegg | 0 | 68,653 | 99 | 2/2 `ok` | 2/2 `ok` | 0 | 31.37s | 34.8MB |
| ESPN | 0 | 30,381 | 38 | 2/2 `ok` | 2 drift | 0.8571 | 9.75s | 6.6MB |
| Wiki | 0 | 16,861 | 44 | 2/2 `ok` | 2 drift | 0.4000 | 48.13s | 69.9MB |

硬门结果：8/8 生成页零 drift；candidate self-consistency、codec text/semantic fixed point、
governance 均为 100%；eligible masked round-trip 2/2。heldout 为 2 `ok` / 6 drift，明确解释为
75% repair load，不是 induction 失败。maximal extractable pooled F1 为 0.5455，站点均值为
0.4681，TP/FP/FN=`12/0/20`。

induction mutation 对 8/8 页面均可用：whitespace、属性顺序、单双引号/无引号全部保持
`ok`、语义记录和 round-trip；稳定属性/结构变化 8/8 检出；foreign 4/4 route mismatch。
data-change/required-empty 仅 2/8 可适用，但适用样本严格条件全通过；其余样本可能对应故意冻结的
literal 或不存在 required scalar，因此只作覆盖诊断，不要求放宽锚点。

URL-aware 与 structure-only 的 Top-1/Top-3/MRR 均为 100%，wrong-route、unrouted 和
route ambiguity 均为 0。Dragnet evidence 保留正文 90/90、噪声泄漏 0、round-trip 8/8；
identity 泄漏 24 个噪声值，aggressive 删除正文 90/90。

### 12.3 k=5 完整复核

报告：`.artifacts/codec-benchmark/report-maximal-k5-v2.json`。配置为 4 站、
`k=5/dev=8/test=12`、Dragnet 关闭。总耗时 1,081.32 秒；该时间包含 tracemalloc 开销。

| 站点 | literal bytes | holes | induction | heldout | extractable F1 | traced induction | peak |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| BeachAudio | 31,517 | 50 | 5/5 `ok` | 4 ok / 6 drift / 2 route | 0.5750 | 12.06s | 20.5MB |
| Newegg | 68,653 | 99 | 5/5 `ok` | 9 ok / 3 drift | 0 | 45.20s | 57.3MB |
| ESPN | 29,857 | 34 | 5/5 `ok` | 1 ok / 11 drift | 0.8333 | 6.25s | 14.0MB |
| Wiki | 14,657 | 35 | 5/5 `ok` | 4 ok / 7 drift / 1 incomplete | 0.5278 | 805.02s | 703.8MB |

20/20 生成页零 drift；全部候选 self-consistent、fixed-point、semantic fixed-point、governance
通过；eligible round-trip 18/18。heldout 为 18 ok / 27 drift / 1 extract-incomplete /
2 route-mismatch，repair load 为 62.5%。extractable pooled F1 为 0.5641，站点均值 0.4840；
status-gated pooled F1 为 0.1463，二者必须分开解释。

主要 drift 原因集中为 `anchor:anchor_missing` 和 `slot:slot_absent`：BeachAudio 32/25、
Newegg 3/3、ESPN 25/25、Wiki 14/16。induction mutation 的 whitespace/属性等价变化、
稳定结构/属性检出和 foreign route 全部在适用分母上通过。

### 12.4 k=2/5/10 真实速度与生成精度

报告：`.artifacts/codec-benchmark/report-induction-scaling-k2-k5-k10-v2.json`。该基准关闭
tracemalloc，12/12 站点/深度组合通过，68/68 生成页零 drift、68/68 round-trip；k=2 四站
codec SHA 与完整 benchmark 逐一一致。

| k | 四站总归纳时间 | 站点均值 | literal bytes 均值 | holes 均值 | in-sample field F1 均值 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 9.61s | 2.40s | 40,320 | 98.25 | 0.5018 |
| 5 | 36.30s | 9.08s | 36,171 | 54.50 | 0.5053 |
| 10 | 116.47s | 29.12s | 35,698 | 53.25 | 0.4506 |

k=10 各站真实归纳时间为 BeachAudio 2.48s、Newegg 7.79s、ESPN 1.82s、Wiki 104.40s；
Wiki 占四站 k=10 总时间约 90%。profile 显示 Wiki k=5 无 tracemalloc 为 39.0s，其中
`_lcs` 累计 28.3s；完整 benchmark 的 805s 主要由 tracemalloc 放大，不能当生产 wall time，
但 703.8MB peak 仍是真实内存风险。

随着样本增加，literal bytes 减少表示新页面把先前偶然常量暴露为变化，不是最大模板能力回退；
每一档仍选择该候选集内 sample coverage/literal 最大者。Newegg 的 in-sample field F1 在
k=2/5/10 均为 0，是稳定的字段边界缺陷，不是 heldout drift 造成。

### 12.5 Drift Hint

生产 drift evidence、sidecar、rewrite context 和 benchmark example 使用同一个确定性 helper。
提示只包含 `kind/reason/field/expected/observed`、重复计数、最小修复边界和历史重放要求；不推断
新模板、不自动放宽锚点，也不调用 LLM。真实 SWDE k=5 提示长度为 243--249 字符，例如：

```text
Template drift (2): anchor/anchor_missing field=* expected="<a href=...";
slot/slot_absent field=region_68 Repair only listed mismatches; preserve unrelated
fixed anchors; rerun assertion and historical round-trip.
```

### 12.6 当前改进项

1. **P0 字段边界**：maximal extractable pooled F1 为 k=2 0.5455、k=5 0.5641，Newegg
   在 k=2/5/10 均为 0；应定位真实属性值所在的 coarse/rich boundary，不能以 conservative 模板替代；
2. **Wiki LCS 性能已关闭**：默认 production k=10 从约 104s 降至约 11.5s，12/12 paired codec
   完全一致；小输入仍可能有约 1--4% 固定开销，只作后续 P2 fast-path 优化；
3. **P1 final 泛化**：确定性 repair 闭环已经实现并验证 7/7 repair 成功、历史页零回归；但 untouched
   final-test strict pass 仍只有 3/8，下一步应分析剩余 5 个 drift，而不是继续放宽 repair 成功定义；
4. **P1 structure-only routing**：k=5 acceptable-set Top-1 为 58.3%，unrouted 41.7%，
   wrong-route 与 route ambiguity 为 0；失败是覆盖不足，不是跨标签误路由；
5. 完整 k=10 dev/test benchmark 未继续，因为 k=5 tracemalloc 已暴露 703.8MB 单站 peak；
   k=10 模板生成硬门已由无 tracing scaling 基准完整通过。

### 12.7 最终验证

- 非 integration 全量：1,754/1,754 passed；
- integration：15/15 passed、0 skipped，包括本地/外部抓取 smoke、Playwright、PostgreSQL schema
  readiness 和 trial-role transaction；外部抓取使用本机 20171 代理，数据库使用迁移到
  `0099_final_schema` 的专用 `webarchiver_test`，未迁移主库；
- 聚焦 benchmark、归纳、round-trip、drift hint、codec extraction/governance 测试全部通过；
- `py_compile`、repository structure doc test、`git diff --check` 全部通过；
- production scaling v4、repair v3、k=2 v3 和 k=5 v2 均为 `status=ok`、`uses_real_llm=false`；
- k=5 v1→v2 四站 selected candidate、codec SHA、heldout status、extractable F1 完全一致，
  v2 仅增加 drift hint，并存在正常的运行时间噪声。

### 12.8 Legacy / 无聚类低层 matcher 实验（非生产替代）

2026-07-15 将 scaling profile 从单实现 `webarchiver-codec-induction-scaling-v1` 升级为成对的
`webarchiver-codec-induction-comparison-v2`。历史
`.artifacts/codec-benchmark/report-induction-scaling-k2-k5-k10-v2.json` 仍是 legacy 基线：四站
k=2/5/10 总归纳时间分别为 9.61s、36.30s、116.47s，全部生成页和 round-trip 通过；它不能单独
证明 incremental 加速，也不能证明新实现保持同一 codec。

本节 v1/v2 的右侧实现是无聚类低层 `induce_incremental`。它用于隔离 matcher 性能和顺序稳定性，
不能代表默认生产入口；生产对照必须使用同样保留 clustering 的 `induce_legacy` 与 `induce`，见
12.9 节。以下历史数据继续保留，避免把实验 matcher 的收益误写成生产 API 的收益。

按新口径重算该 legacy 报告，四站聚合相邻 k wall-time 增长为 `3.779x`（2→5）和 `3.208x`
（5→10），log-log 幂律斜率为 `1.545`，68 个累计输入页的归一化时间为 `2.388s/page`。
Wiki 单站斜率为 `2.085`、归一化时间 `8.169s/page`，相邻增长为 `8.282x/3.392x`；其余三站
斜率为 `0.195--0.542`。这进一步确认旧报告的总体超线性主要由 Wiki 驱动，因此新实现必须逐站
报告，不能只给四站总加速。

新报告的每一行是 `(site, k, input_fingerprint)` 的原子对照，包含 `legacy`、`incremental` 两个
implementation result 和一个 comparison：

- `incremental_speedup_x = legacy_seconds / incremental_seconds`，大于 1 才表示加速；
- `precision_delta` 必须为 0；
- `codec_stability.exact_match` 要求 candidate 数量和顺序、candidate 集合、maximal codec SHA/shape、
  maximal 字段指标、生成页 status 与 round-trip count 全部一致；
- 任一实现生成页非零 drift、fixed point/治理/round-trip 失败时为 `failed_hard_gate`；两实现各自通过
  但稳定摘要不同则为 `codec_changed`；两种情况都不能进入有效加速汇总；
- scaling 汇总分别给出逐站、逐 k、全局 seconds/page、相邻 k 增长倍率和幂律斜率，并另给 paired
  total speedup，避免用跨站均值掩盖 Wiki 等热点。

`incremental` 是已路由到同一 page type 后使用的低层归纳路径，不执行 single-link；生产入口
`induce()` 仍保留原有 page-type partition。它先按页面内容摘要建立 canonical 顺序，再从 canonical
第一页的全 literal slots 开始逐页合并，因此不同到达顺序不会改变参考页或 merge 顺序。稀疏匹配使用
精确 Hunt--Szymanski，复杂度接近 `O(N + M + R log L)`，其中 `R` 是相等 alignment-key 对数、`L`
是当前 LCS 长度；低 edit-distance 先走有界 Myers，病态 dense/high-D 输入超过索引预算后退回
历史精确 Myers oracle，再进入同一认证链。因此新路径不会因性能预算改用更粗模板；极端输入的
最坏复杂度仍与旧方法相同，但不会比旧方法少匹配能力。

这里的 incremental 指一次确定性 checkpoint 内的逐页归纳，不声称跨多次 API 调用保留在线状态；
每个 k 仍从同一原始前缀独立计时。顺序硬门使用 4 页、24 种全排列，覆盖 fixed literal、var、
`presence=0.5` optional 和 `count=(1,2,3)` iterator；24/24 最终 codec 文本和反序列化语义完全一致，
并与 legacy codec 相同，所有原始页均 `assert_extract=ok`。

低层 matcher 实验报告：`.artifacts/codec-benchmark/report-induction-comparison-k2-k5-k10-v2.json`。
`status=ok`，12/12 原子对照通过，benchmark 总墙钟 207.47s；`uses_real_llm=false`、
`tracemalloc_enabled=false`。

| k | legacy 总时间 | incremental 总时间 | speedup | legacy 相邻增长 | incremental 相邻增长 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 9.422s | 8.348s | 1.129x | n/a | n/a |
| 5 | 36.293s | 8.852s | 4.100x | 3.852x | 1.060x |
| 10 | 116.168s | 21.222s | 5.474x | 3.201x | 2.397x |

三档合计 legacy 161.882s、incremental 38.422s，总加速 `4.213x`；68 个累计输入页的归一化
时间从 `2.381s/page` 降至 `0.565s/page`。四站聚合幂律斜率从 `1.556` 降至 `0.553`。

| 站点 | k=2 speedup | k=5 speedup | k=10 speedup | legacy slope | incremental slope |
| --- | ---: | ---: | ---: | ---: | ---: |
| BeachAudio | 0.969x | 1.095x | 1.183x | 0.571 | 0.446 |
| Newegg | 1.028x | 1.356x | 1.355x | 0.467 | 0.289 |
| ESPN | 0.968x | 1.024x | 0.991x | 0.216 | 0.199 |
| Wiki | 1.392x | 7.048x | 9.018x | 2.080 | 0.887 |

收益主要来自原热点 Wiki：k=10 从 104.084s 降至 11.542s，归一化时间从 8.154 降至
1.094s/page。低-D 有界 Myers fast path 已把 ESPN k=5 从 v1 的 0.979x 改善到 1.024x；小输入
仍存在固定开销，ESPN k=2/k=10 分别为 0.968x/0.991x，BeachAudio k=2 为 0.969x。后续性能工作
应继续 profile 这些小输入路径，但不得为消除几个百分点的开销改变模板语义或放宽 exact codec 门。

语义与精度没有交换：legacy/incremental 各自都是 68/68 生成页 zero-drift、68/68 round-trip，
12/12 candidate sequence/set、maximal codec SHA/shape、字段指标和 status 完全相同，precision delta
全部为 0。新报告中的 legacy 还与历史 scaling v2 的 12 个 input fingerprint、maximal codec SHA、
candidate count、literal/hole 数、字段指标和 status 逐项相同。Newegg 的字段 F1 仍为 0，说明本轮
只解决 LCS scaling，没有掩盖字段边界问题。

v1→v2 的 12 行 input fingerprint、legacy/incremental candidate/maximal codec 与字段结果也逐项
相同。incremental 总时间从 38.691s 降至 38.422s（-0.69%），11/12 行更快；唯一变慢的是
Newegg k=10（+0.74%，正常运行噪声）。总 speedup 从 4.201x 微升到 4.213x；incremental 聚合
slope 从 0.552 变为 0.553，属于计时噪声，没有可见 scaling 回退。病态 dense budget 在本次四站
样本中未触发 legacy exact fallback；所有行仍完成精确对照。

该历史 profile 已不再是脚本默认语义；当前 production profile 在 `induce_legacy` 缺失时 fail-closed，
不会用 production 冒充历史对照组，也不会启动网络、provider 或 tracemalloc。

### 12.9 Legacy / Production 成对 scaling

> 历史记录：本节是 unified single-codec 切换前的 production 契约，当前结果见 13.4。

当前 profile 为 `webarchiver-codec-induction-production-comparison-v3`：左侧显式调用保留聚类的历史
Myers oracle `induce_legacy(samples)`，右侧调用默认生产 `induce(samples)`。两侧共享相同 clustering、
candidate/fallback、maximal selection 和验证链，只替换 exact matcher。报告字段使用 `legacy` 与
`production`，加速定义为 `production_speedup_x = legacy_seconds / production_seconds`；不再把
`induce_incremental` 称为生产实现。adaptive matcher 如超过 dense/high-D 预算，会在同一 cluster
上切回 legacy exact matcher 后重新归纳和认证；预算只限制快路径资源，不允许降级最大模板。

最终报告：`.artifacts/codec-benchmark/report-induction-comparison-k2-k5-k10-v4.json`。
`status=ok`，12/12 原子对照通过，benchmark 总墙钟 208.30s；`uses_real_llm=false`、
`tracemalloc_enabled=false`。

| k | legacy 总时间 | production 总时间 | speedup | legacy 相邻增长 | production 相邻增长 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 9.401s | 8.378s | 1.122x | n/a | n/a |
| 5 | 36.342s | 8.857s | 4.103x | 3.859x | 1.057x |
| 10 | 116.907s | 21.235s | 5.505x | 3.217x | 2.397x |

三档合计 legacy 162.651s、production 38.470s，总加速 `4.228x`；68 个累计输入页的归一化
时间从 `2.392s/page` 降至 `0.566s/page`。聚合幂律斜率从 `1.561` 降至 `0.551`。

| 站点 | k=2 speedup | k=5 speedup | k=10 speedup | legacy slope | production slope |
| --- | ---: | ---: | ---: | ---: | ---: |
| BeachAudio | 0.955x | 1.098x | 1.183x | 0.575 | 0.441 |
| Newegg | 1.022x | 1.361x | 1.363x | 0.468 | 0.282 |
| ESPN | 0.966x | 1.027x | 0.993x | 0.218 | 0.198 |
| Wiki | 1.385x | 7.045x | 9.036x | 2.085 | 0.888 |

生产语义没有交换：两侧各 68/68 生成页 zero-drift、68/68 round-trip；12/12 candidate
sequence/set、maximal codec SHA/shape、字段指标和 status 完全相同，precision delta 全部为 0。
production 的 12 个 codec summary/maximal 也与 v2 低层 matcher 实验逐项相同，说明本数据每站确实
形成一个 cluster；但 v4 仍必须保留 clustering，不能据此把低层 API 当作生产入口。本次四站未触发
dense-budget legacy fallback；专门的预算回归测试已验证触发时默认 `induce` 与 `induce_legacy`
输出相同。

production 相比 v2 低层路径总时间为 38.470s vs 38.422s（+0.13%），符合 clustering 与运行噪声
开销。v3→v4 的 12 行 codec/maximal/precision 仍逐项相同，production 时间下降 0.25%，总 speedup
从 4.216x 变为 4.228x。真正的生产加速结论是 v4 相对 `induce_legacy` 的 `4.228x`，而不是 v2
低层路径自身的 `4.213x`。小输入仍不一定获益：BeachAudio k=2 为 0.955x，ESPN k=2/5/10 为
0.966x/1.027x/0.993x；这属于后续 fast-path
优化范围，不能通过绕过聚类解决。

### 12.10 Deterministic drift repair benchmark

> 历史记录：本节仍使用 candidate-set/route-split 术语，当前 form-aware repair 契约见 13.5。

最终报告：`.artifacts/codec-benchmark/report-repair-k2-dev3-final2-v3.json`。配置为默认 production
`induce`、`initial=2`、顺序 dev 3 页、untouched final 2 页、每站固定 seed-stable 10 页池。initial/dev
取池头，final 固定取池尾，因此改变 initial k 不会移动 final；中间 3 页完全不参与。本 split 同时按
page ID、HTML content SHA-256 和 URL+content SHA-256 做跨集合去重，任一重叠均 fail-closed。

当前 maximal 模板在 dev 页不能同时满足 `status=ok` 和 masked byte round-trip 时触发 repair；repair
始终用全部历史页重新归纳。新 state 只有在以下硬门全部通过时才应用：触发页 strict pass、此前历史页
strict pass 零回归、candidate codec 文本 fixed point、hole-signature semantic fixed point。多候选只有在
候选集合覆盖全部历史、但没有单候选覆盖全部历史时才记录 `route_split`，不会用粗模板吞并不同路由。
整个 benchmark 不接受顶层自定义 inducer，依赖闭包 guard 同时检查 `Import` 和 `ImportFrom`，报告
`uses_real_llm=false`。

四站共顺序处理 12 个 dev 页，触发 7 次 repair，7/7 成功，历史回归 0，所有触发页修后均为
`status=ok + masked round-trip=true`；未出现 route split。repair 总墙钟 13.40s，均值 1.91s/次。

| 站点 | repair | 历史回归 | final before | final after strict pass | literal bytes |
| --- | ---: | ---: | --- | ---: | ---: |
| BeachAudio | 1/1 | 0 | 0/2 | 1/2 | 45,386 → 26,496 |
| Newegg | 0 | 0 | 2/2 | 2/2 | 68,653 → 68,653 |
| ESPN | 3/3 | 0 | 0/2 | 0/2 | 30,381 → 29,857 |
| Wiki | 3/3 | 0 | 0/2（route mismatch） | 0/2（drift） | 16,861 → 14,657 |

最终主指标是 strict final pass `3/8 = 37.5%`，即页面同时满足 `status=ok` 和 masked byte
round-trip；可检查的 round-trip 为 3/3。相对冻结 initial state，final 净改善 1 页、净回归 0。
报告的顶层 `status=ok` 只表示 repair 状态机、硬门和测量流程成功完成，不表示 final 泛化已经成功；
剩余 5/8 drift 是下一轮 repair/模板边界分析输入。

codec churn 仅报告 serialized edge churn：去掉公共序列化前缀和后缀后剩余的字节比例。它不是最小
编辑距离、真实语义相似度或推荐修复大小；literal bytes、hole count 和 codec SHA 另行独立报告。

## 13. 2026-07-15 至 2026-07-16 统一最大模板、separator iterator 与最终复测

本节取代 12.9/12.10 的生产契约描述，并保留为 pre-v24 历史对照；最新同代码复测见 §14。最终代码和报告
均未使用真实 LLM。

### 13.1 最终归纳契约

默认 `induce()` 不再把 page type 暴露为 `Template[]` 路由候选，而是始终返回一个统一模板：

- 从 canonical 第一页的全 literal slot stream 开始，后续页面逐页精确合并；
- 文本、字段值和属性值变化只变为 `var`，绝不作为 form 证据；
- present/absent 或 DOM 子序列关系优先保留为 `optional`，接受 singleton 偶然结构冻结为最大模板锚点；
- 至少两个互不兼容 DOM 形态、且每个形态至少有两页证据时，才自动生成局部或根部 `oneof`；
- DOM 结构互不兼容但重复证据不足时，使用一个 `rich_html var` 保证可逆，并输出最多只含
  `field/decision/fallback/reason/variants/prompt` 的 `structural_decisions`；
- form 名由 DOM 结构摘要生成，不依赖输入顺序、URL、字段值或 LLM；新增第三 form 不改变已有 form 名；
- shared prefix/suffix/backbone 提升到 `oneof` 外，arm 只保留真正不同的结构区域；
- tool 一次返回 `unified/form_count/form_names/structural_decisions/codec_html`，不再接受 `page_type`
  二次选择；多模板结果属于 induction contract violation；
- `merge_page_codecs` 只保留为 legacy simple codec 迁移工具，输入已含任意 oneof 时 fail-closed。

治理、runtime contract 和 migration 同步支持“顶层唯一 record oneof 前后存在 shared literal/field”；
多个顶层 oneof 或只有嵌套 oneof 不得冒充 record discriminator。`record_schema.oneof_forms` 每个 form
包含 shared 字段和该 arm 字段，repair 必须保留所有旧 form 名。

### 13.2 Separator iterator

iterator codec 新增显式语法：

```text
{{#each items}}ITEM{{#separator}}SEPARATOR{{/separator}}{{/each}}
```

语义固定为 `item (separator item)*`：separator 必须有 leading anchor，extract 时只断言、不写入
record，render 在第二个及后续 item 前插入 separator。固定 `A B A B A` 跨页归纳为 item=`A`、
separator=`B`；若 `B` 携带配对字段，则保持 item=`AB`；`ABAB`/`ABABA` 因前者有 trailing `B`，
不会误套 separator，而是 `iter(AB) + optional(A)`。旧无 separator codec 文本保持固定点。

### 13.3 新增能力硬门

聚焦测试覆盖：

- article/table 生成一个 unified template，共享 header/footer 只出现一次；
- video/image 只在 media 区域生成 local oneof，共享 title/summary/chrome 全部在 arm 外；
- 不同 arm 可拥有不同字段和 iterator；每个训练片段只能命中一个 arm；
- 4 页所有 24 种加入顺序得到完全相同 codec；新增第三 form 时旧 form 名不变；
- singleton 进入最大 arm 的 optional，不生成第三 form；
- 字段/属性值变化只产生 var，绝不产生 oneof；
- 不足两组重复 DOM 证据时回退 rich var，review hint 固定、精简、codec fixed point；
- separator 的 codec/raw Plan/render/extract/round-trip、缺失/尾随 drift、item 内 oneof；
- shared-chrome oneof 的治理、runtime schema、historical acceptance 和 package migration；
- unified mixed-form routing、unknown-form repair、旧 form 名保留和多 codec fail-closed。
- 20/30/40 页、2/3/4 form 的 optional/singleton/iterator 混合规模测试，四种固定乱序下 codec、
  字段签名和序列化固定点完全一致；
- 离线 Chromium 对属性顺序、单双引号、合法无引号和空白变化执行 canonical DOM、innerText、
  表单属性、computed style 与截图 SHA oracle；稳定 CSS literal 改动必须 fail-closed；
- repair 报告的 before/proposed/after 三阶段保留完整 drift，并生成与生产 evidence 同源、最长 300
  字符的确定性 hint；内部 coverage 热路径只生成轻量摘要。

最终回归：

- unified/browser/order/separator/drift/repair 聚焦：48 passed；
- 全量非 integration：1,826 passed、16 deselected、0 failed，31.79s；
- integration：4 passed、12 skipped、1,826 deselected、0 failed，2.90s；
- `py_compile` 和 `git diff --check` 通过。

### 13.4 最终 production scaling

本小节的 `5.850x` 是当时版本的 paired 结果，不是当前 checkpoint。Prompt v24 配套 reporting/validation 改动后
必须引用 §14.3 的 post-v24 v10；两份报告输入与代码 checkpoint 不同，不能拼接成单变量加速结论。

最终报告：
`.artifacts/codec-benchmark/report-induction-unified-k2-k5-k10-v10.json`。
profile 为 `webarchiver-codec-induction-production-comparison-v4`，12/12 paired runs 通过双方独立
hard gates；`uses_real_llm=false`、`algorithm_contract_changed=true`、codec digest 仅作诊断。

| k | legacy 总时间 | unified production 总时间 | speedup |
| ---: | ---: | ---: | ---: |
| 2 | 8.751s | 7.083s | 1.236x |
| 5 | 34.318s | 6.521s | 5.262x |
| 10 | 111.145s | 12.757s | 8.712x |

三档合计 legacy `154.213s`、production `26.361s`，正式总加速为 `5.850x`。该数字只表示同一次、
同输入 fingerprint、counterbalanced 执行中的当前 production 相对 `induce_legacy`；它不是把当前结果
直接除以第一次 unified 修改后的历史运行。68 个累计输入页归一化时间从 `2.268s/page` 降为
`0.388s/page`，吞吐从 `0.441` 升为 `2.580 pages/s`。按 k 总时间的 log-log slope 从 `1.575`
降为 `0.342`。

历史演进只能作为跨次参考：第一次 unified 因重复认证为 `234.929s`，相对当前 `26.361s` 约慢
`8.91x`；统一切换前的 production 历史值为 `38.470s`，相对当前约慢 `1.46x`。这些运行不在同一
paired report 中，不能替代 `5.850x` 正式口径。

| 站点 | legacy 合计 | production 合计 | speedup | production slope |
| --- | ---: | ---: | ---: | ---: |
| BeachAudio | 3.719s | 2.678s | 1.389x | 0.839 |
| Newegg | 12.208s | 9.004s | 1.356x | 0.132 |
| ESPN | 3.380s | 3.436s | 0.984x | 0.096 |
| Wiki | 134.906s | 11.243s | 11.999x | 0.519 |

因此新方法在总量和大页热点上显著更快，但并非每个站点都严格更快；ESPN 合计慢约 1.6%，属于应保留
的固定开销诊断，不能据此放宽最大模板或认证门。两侧各自都是 68/68 生成页 zero-drift、68/68
masked round-trip、100% strict page coverage；in-sample field micro-F1 均为 `0.470042`。
production 始终一个 codec，累计 literal/hole/codec bytes 为 `444,585 / 815 / 461,302`，legacy 为
`466,535 / 995 / 495,642`。速度提升没有交换同批生成精度，统一模板也减少了重复 literal、洞和体积。

### 13.5 最终 exact SWDE/Dragnet 与 repair

当前 exact 报告：`.artifacts/codec-benchmark/report-unified-k5-v9.json`，配置为四站
`k=5/dev=2/test=3` 加 4 个 Dragnet case，`status=ok`、`uses_real_llm=false`，总墙钟 `178.07s`。
20/20 induction 页均为 `ok`；candidate self-consistency、codec text/semantic fixed point 与治理均为
100%。

SWDE heldout strict pass 为 `6/12 = 50%`，高于 k=2 的 `2/8 = 25%`；可映射字段 mean micro-F1
为 `0.531`，pooled micro-F1 为 `0.618`，TP/FP/FN=`21/0/26`。mixed 三形态 holdout 从 k=2 的
`4/12` 提升到 `7/12 = 58.3%`，覆盖 2/3 form；wrong-route 和 ambiguity 均为 0。更多归纳页改善了
结构覆盖与字段边界，但仍未达到完整泛化。

Dragnet evidence 策略继续为 content recall 100%、noise leakage 0、volatile F1 100%、round-trip
8/8；identity 的 noise leakage 为 21.05%，aggressive content recall 为 0，负对照仍有效。

当前 repair 报告：
`.artifacts/codec-benchmark/report-repair-unified-k5-dev3-final2-v11.json`，profile 已升为
`webarchiver-codec-repair-v2`。12 个 dev 页触发 6 次 repair，6/6 成功，历史回归 0，旧 form 保留
失败 0；untouched final strict pass 为 `5/8 = 62.5%`，净改善 2、净回归 0，5/5 可检查页
round-trip 通过。剩余 3 页均为 `anchor_missing + slot_absent`。

repair-v2 在 before/proposed/after 三阶段内联完整 drift，并附确定性 compact hint；本次 trigger hint
count/p50/p95/max 为 `6/248/249/249` 字符，final drift hint 为 `3/249/249/249`。为了保证 exact
repeat，不在 benchmark 中生成随机 sidecar 路径；生产链路仍由 `drift_evidence` 在条目过多时写
`drift_ref`。本四站切分没有形成 oneof，真实 form routing 分母为空；多 form repair、unknown form
和旧 form 名保持由合成规模测试覆盖，不能把空分母写成真实路由成功率。

### 13.6 k=20/k=40 扩容与复杂度边界

历史 paired k=20 报告
`.artifacts/codec-benchmark/report-induction-unified-k20-v9.json` 不能用于最终加速结论。该次 legacy
总计 `603.575s`，production 前三站均通过，但 Wiki unified root oneof 虽 20/20 assert `ok`，却因
oneof 最后 anchor 后的 comment/closing HTML 未进入同轮 child residual，导致 0/20 round-trip，报告
正确标为 `partial`。修复后新增回归
`test_oneof_arm_unconsumed_tail_is_preserved_by_same_pass_residual`，Wiki 同一 20 页恢复为 20/20 strict
coverage、20/20 round-trip、2 forms。

修复后的 production-only 扩容测量如下；它们用于观察页数趋势，不与 legacy 构成正式 paired speedup：

| 页数 | BeachAudio | Newegg | ESPN | Wiki | 生成页硬门 |
| ---: | ---: | ---: | ---: | ---: | --- |
| 20 | 3.31s | 9.75s | 3.28s | 约 24.3--25.4s | 80/80 strict + round-trip |
| 40 | 7.08s | 17.76s | 6.94s | 66.80s | 160/160 strict + round-trip |

k=40 总 production 约 `98.58s`。前三站 20→40 接近线性；Wiki 仍增长约 `2.6--2.75x`，所以当前实现
只能说常见路径接近 `O(N)`，不能声称所有路径严格线性。profile 的剩余热点是递归 `_build_template`、
候选 self-consistency、`SequenceMatcher` envelope、anchor 查找和最终全页认证。envelope 只抽取最多
6 个均匀 canonical 证据页来发现锚点，最终仍在全部页面认证；这把 Wiki k=40 从约 `90.54s` 降到
`66.80s`，没有减少质量门。

曾实验用 adaptive LCS 替换 envelope `SequenceMatcher`，Wiki k=20 从约 32s 恶化到 134.56s 且模板
形态改变，已完整撤销。不能为了表面线性删除 self-consistency、round-trip 或全历史认证。合成规模测试
另覆盖 20/30/40 页、2/3/4 forms、optional/singleton/iterator 混合，并在四种固定乱序下得到完全相同
codec；它验证顺序确定性和 form 规则，但不能替代真实 SWDE 大页 profile。

### 13.7 浏览器 round-trip 与 drift 提示

离线 Chromium oracle 已覆盖属性顺序、单双引号、合法无引号和 whitespace 变化。每个变体都同时检查：

- codec assert zero drift、record 语义一致和 masked source round-trip；
- canonical DOM、innerText、关键属性、computed style 与截图 SHA 一致；
- CSS stable literal 改动必须 fail-closed，且 computed style 与截图确实变化；
- post-load JavaScript DOM mutation 明确不属于 source HTML round-trip 契约，但浏览器 oracle 能检测该差异。

因此“渲染不变的 HTML 拼写变化不敏感”已由 source 与浏览器两层 oracle 验证，而不是只比较字符串。

drift hint 专项 corpus 的字符分布为 p50 `247`、p95 `298`、max `300`；每个 mismatch clause 都能追溯
到输入 evidence，230 条完整 drift 可由生产 `drift_ref` sidecar 读取。24 种 evidence 排列得到相同
hint 和 SHA-256。repair-v2 的真实 SWDE hint 更短，trigger/final max 都为 `249`。hint 只陈述
`kind/reason/field/expected/observed`、重复数、最小修复边界和历史重放要求，不判断 arm/var，也不调用或
模拟真实 LLM。

### 13.8 仍需改进与最终验证

1. **P0 字段边界/语义命名**：k=5 extractable mean/pooled micro-F1 为 `0.531/0.618`，仍有 26 个
   FN。应继续细化 coarse/rich boundary 和稳定字段地址；字段值差异仍只能成为 var，不能制造 arm。
2. **P0 mixed holdout coverage**：k=5 为 `7/12`、form coverage `2/3`。wrong-route 和 ambiguity 为
   0，当前问题是未知结构覆盖不足，应通过 drift 后全历史重新归纳解决。
3. **P1 final 泛化**：repair 后 final 为 `5/8`，剩余 3 个 `anchor_missing + slot_absent` 是下一轮
   repair 输入；接受偶然结构冻结，不为了提高一次 heldout 数字预先放松稳定锚点。
4. **P1 Wiki 大页复杂路径**：20→40 仍约 `2.6--2.75x`。下一步应 profile 递归候选构建和认证复用，
   但任何优化必须保持最大模板、输入顺序一致、zero drift 与 round-trip 硬门。
5. **P1 真实多 form repair 样本**：当前四站 repair 切分没有 oneof，真实 routing 分母为空；合成测试
   已覆盖规则，仍需扩大站点或 vertical 获得真实重复 DOM form 证据。
6. **P2 小站固定开销**：ESPN paired 合计为 `0.984x`，说明生产路径不是全方位逐站更快；只允许不改变
   模板语义的 fast path/caching 优化。

最终工作树已完成专项、非 integration、integration、`py_compile` 与 `git diff --check` 验收，结果见
13.3。所有 dataset、scaling、repair 与 browser 测试均保持 `uses_real_llm=false`，没有 provider、
网络模型或伪 LLM 参与模板选择。

## 14. 2026-07-17 Prompt v24 checkpoint 的同代码复测

本节只测确定性 codec 代码，不调用 Codex CLI 或任何真实/伪造 LLM。它覆盖 Prompt v24 开发中改动到的 historical
round-trip reporting、validation evidence，以及未改变模板语义的 supervisor 配套路径。数据集报告仍固定
`uses_real_llm=false`；speed 报告固定 `llm_policy=deterministic-induction-only`。

### 14.1 Historical observation 与热路径边界

新增 `observe_codec_round_trip_samples()` 后，每个历史样本都返回 index、capture ID、URL、status、drift、
round-trip equality 和 compact hint，不再因首个失败丢掉后续 codec/sample 证据。旧 fail-fast API 的行为和错误
文案保持不变。

曾尝试直接在核心 `assert_extract` 中为缺失 anchor 搜索近似 `observed` 拼写。无界版本会对每个 drift item 再扫描
整页 HTML，在多页、多 drift codec 上把热路径放大为近似“drift 数 × 页面长度”的重复工作；四站任务满核运行
超过 19 分钟仍未完成，已中止并完整撤销。最终实现只在 reporting 层对 expected 中的引号/反斜杠生成单字符删除
变体，并在当前 HTML 中查找第一个精确命中；它不参与 match、status、residual 或 render。

BeachAudio k=2 单站 guard 在 reporting-layer observed 补全前后为 `17.2458s -> 17.2043s`，差 `-0.0415s`
（约 `-0.24%`，视为噪声内无回归）。因此“给 repair 更精确 observed”没有以破坏核心 extraction 复杂度为代价。
这组 17 秒数据只用于改动前后 guard，不能替代 §14.3 关闭 tracemalloc 的专用 scaling。

### 14.2 四站 SWDE + 4 Dragnet v12

报告：`.artifacts/codec-benchmark/report-maximal-k2-post-v24-v12.json`。

配置固定四个 SWDE sites、每站 induction/dev/test=`2/2/2`、每站最多 10 页，以及 Dragnet training 4 cases/8
test pages。报告 status=`ok`、elapsed=`601.331s`、`uses_real_llm=false`、
`llm_policy=deterministic-candidate-simulation-only`。该总时长含 dataset、字段、mutation、Dragnet 与 tracemalloc，
不能拿来估算 inducer wall scaling。

SWDE 生成硬门：

| 指标 | 结果 |
| --- | ---: |
| groups completed | 4/4 |
| candidate self-consistency | 1.0 |
| codec text fixed point | 1.0 |
| codec semantic fixed point | 1.0 |
| governance pass | 1.0 |
| raw / selected induction ok | 1.0 / 1.0 |
| mean literal / codec bytes | 46,654.75 / 50,592.75 |
| mean holes | 111.25 |

每站 maximal 结果：

| site | instrumented induction | literal / codec bytes | holes | heldout status | extractable micro-F1 |
| --- | ---: | ---: | ---: | --- | ---: |
| BeachAudio | 3.244s | 45,176 / 53,536 | 211 | 2 drift | 0.875 |
| Newegg | 300.604s | 82,747 / 85,740 | 66 | 2 drift | 0.000 |
| ESPN | 19.195s | 32,112 / 33,965 | 69 | 1 drift / 1 route mismatch | 0.667 |
| Wiki | 69.319s | 26,584 / 29,130 | 99 | 1 drift / 1 route mismatch | 0.000 |

heldout 合计 8 页为 6 drift、2 route mismatch，natural ok `0/8`、repair signal rate `1.0`、平均
`11.375` drift items/page。它符合最大模板契约：k=2 观测到的稳定锚点被冻结，未见页面的变化用于后续 repair，
不能为了提高一次 heldout pass 预先弱化。由于没有 status=ok 页面，本轨 legacy eligible round-trip 分母为 0，
不得把它写成 round-trip failure；all-status drift 可逆性由 §13 的专项报告覆盖。

SWDE 可映射字段 pooled micro-F1 为 `0.4889`，TP/FP/FN=`11/2/21`；严格业务字段当前为 0，说明 codec 的
结构保真硬门通过不等于 gold semantic projection 已好。mixed 三形态 capability 能编译一个含 3 forms 的 unified
codec，但 heldout form accuracy/coverage 都为 0，wrong-route 与 ambiguity 也为 0；当前是覆盖不足，不是错误抢路由。

Dragnet evidence 轨保持完整负对照：

| 指标 | evidence |
| --- | ---: |
| pages | 8 |
| content TP/FN | 90 / 0 |
| content recall | 1.0 |
| noise leaked / leakage rate | 0 / 0.0 |
| complete without noise | 8/8 |
| volatile F1 | 1.0 |
| byte-exact round-trip | 8/8 |

identity 仍保留正文但泄漏噪声，aggressive 仍把 content recall 降为 0；因此 evidence 的成功不是 metric 实现把所有
策略都判满分。

### 14.3 专用 induction speed v10

报告：`.artifacts/codec-benchmark/report-induction-post-v24-k2-k5-k10-v10.json`，profile
`webarchiver-codec-induction-production-comparison-v4`。计时只包围 inducer call，关闭 tracemalloc，semantic validation
移到 timing 外，并按 input fingerprint counterbalance legacy/production 执行顺序。production 是 unified single
codec contract；legacy 是 clustered multi-codec contract，所以 `algorithm_contract_changed=true`、codec digest
equality 不作为门，双方分别通过自己的全部 hard gates 后才进入速度比较。

| k | legacy total | production total | production speedup | production s/page | legacy s/page |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 2 | 18.555s | 43.254s | 0.429x | 5.407 | 2.319 |
| 5 | 67.822s | 68.825s | 0.985x | 3.441 | 3.391 |
| 10 | 192.718s | 144.952s | 1.330x | 3.624 | 4.818 |
| 合计 | 279.095s | 257.032s | 1.086x | 3.780 | 4.104 |

增长趋势比单个 k 的 speedup 更重要。按四站每档总时间拟合的 log-log slope 为 production `0.739`、legacy
`1.452`：production 在 k=2 有较高固定成本，k=5 接近持平，到 k=10 才总体反超。production k=2 -> k=10
总时间增长 `3.35x`，legacy 增长 `10.39x`；因此“页数增加时更接近 O(N)”得到支持，但当前样本不足以声称严格
O(N)，更不能声称 production 在每站、每个 k 都更快。

站点差异很大：

| site | production total | legacy total | speedup | production / legacy slope |
| --- | ---: | ---: | ---: | ---: |
| BeachAudio | 9.990s | 4.663s | 0.467x | 1.707 / 0.644 |
| Newegg | 214.632s | 83.338s | 0.388x | 0.798 / 1.012 |
| ESPN | 8.131s | 3.214s | 0.395x | 0.323 / 0.071 |
| Wiki | 24.279s | 187.880s | 7.738x | 0.266 / 1.889 |

总体反超主要来自 Wiki 的 clustered legacy 爆炸；BeachAudio、Newegg、ESPN 当前 production 合计仍更慢。尤其
Newegg 占 production 总时长 83.5%，是下一轮 profile/caching 的第一目标。不能用总体 `1.086x` 掩盖逐站固定
成本，也不能用旧 §13.4 的 `5.850x` 代替本 checkpoint。

12/12 paired runs 双方 hard gates 全通过。production 的 generated-page ok、zero-drift run、strict coverage、
round-trip、unified-single-codec rate 均为 1.0；legacy 前四项也为 1.0，但 unified-single-codec rate 为 0.667。
production in-sample field micro-F1 mean 为 `0.653`，高于 legacy `0.481`；literal bytes 总量为
`515,238`，也高于 legacy `472,176`。所以本轮速度趋势没有通过减少最大模板 literal、放松训练页 assert 或牺牲
round-trip 换取。

### 14.4 当前需要改进的地方

1. **P0 Newegg induction**：production 三档共 `214.63s`，需要 profile recursive template build、candidate
   certification、anchor/envelope search 和重复 full-history validation；优化必须保留 fixed point、全部训练页
   zero drift、round-trip 与顺序不变。
2. **P0 SWDE semantic projection**：k=2 extractable pooled F1 `0.489`，Newegg/Wiki 为 0；继续细化 coarse/rich
   boundary 与稳定字段映射，但字段值或字段集合变化仍只能是 var，不能制造 arm。
3. **P1 heldout route/structure coverage**：6 drift + 2 route mismatch、mixed coverage 0；按 drift 全历史重归纳，
   不预先放松偶然稳定锚点。
4. **P1 小站固定成本**：三个非 Wiki 站点 production 均慢于 legacy。优先复用 deterministic certification/cache，
   不删除 exact fallback、semantic fixed point 或 governance。
5. **P2 reporting evidence**：observed anchor 补全必须继续留在 reporting 层；任何更强近似搜索都要有严格字符/候选
   上限和独立 benchmark，禁止重新进入 extraction hot path。

### 14.5 Post-v24 顺序不变性

报告：`.artifacts/codec-benchmark/order-invariance-post-v24-k2-k5-k10.json`，SHA-256
`6911d205a554e48a62c2c3534f9f2bc9b5a193ab9a5ec023eb29e15751c80f90`。运行命令为：

```bash
rtk python3 scripts/benchmark_codec_order_invariance.py \
  --swde-root .artifacts/codec-benchmark/swde \
  --site camera/beachaudio --site camera/newegg \
  --site nbaplayer/espn --site nbaplayer/wiki \
  --count 2 --count 5 --count 10 \
  --output .artifacts/codec-benchmark/order-invariance-post-v24-k2-k5-k10.json
```

profile=`webarchiver-swde-codec-order-invariance-v1`、status=`ok`、`uses_real_llm=false`、`network_used=false`。
四站 × k=`2/5/10` 共 12 rows；每 row 跑 original/reverse/seeded_shuffle 三个 named orders，共 36/36 completed，
36/36 all hard gates passed。k=2 只有 `2!` 个不同排列，因此三次 named run 形成 2 个 distinct order；k=5/10
各为 3 个 distinct order，总计 32 个不同输入序列。

12/12 rows 的 codec sequence bytes 与 framed sequence SHA-256 完全相同，exact-equality gate 12/12。因为比较的是
完整 serialized codec sequence，而不是摘要字段，字段名/地址、hole、literal、oneof/form 名与顺序也随字节完全
一致；每 row 的 `structure_variants=1`，artifact stats 另外确认 hole/form count 只有一个 distinct 值。所有 order
都只生成一个 unified codec；BeachAudio k=5 稳定生成 2 forms/1 oneof，其余 row 为 0 form，没有
declared-but-unobserved form。

累计 204 次 page evaluation（68 个 page-in-k 输入 × 3 named orders）全部 `status=ok`、zero drift、masked
round-trip true，即 `204/204`。compile、text fixed point、semantic fixed point、governance、same input set、
sample count、unified single codec、exact codec sequence equality 和 no unexpected forms 均为 36/36。报告总墙钟
`1011.839s`，其中 production inducer calls 合计 `1003.692s`；这是顺序硬门成本，不与 §14.3 legacy speedup 混算。

| k | named runs | induction total | mean/run |
| ---: | ---: | ---: | ---: |
| 2 | 12 | 118.647s | 9.887s |
| 5 | 12 | 309.691s | 25.808s |
| 10 | 12 | 575.353s | 47.946s |

因此当前要求“页面按不同顺序加入，最终模板完全一致”在四个真实 SWDE 站点、k=2/5/10、32 个 distinct orders
上成立。旧 `order-invariance-swde-4sites-k2-k5-k10-identity-collapse.json` 仅保留为历史对照。

### 14.6 当前验证状态

当前共享工作树的 `site_ai_* + template_tree_* + codec_* + runtime_safety` 相关回归合计 992 passed，
`compileall` 与 `git diff --check` 通过。数据集 v12、speed v10 与 order-invariance 报告均 status=`ok`、
`uses_real_llm=false`。当前未关闭项是 Newegg/小站性能、SWDE semantic projection 和 heldout drift/route coverage，
不再包括输入顺序一致性；provider availability 属于真实 Codex 流程，r46--r64 记录在
`docs/site-ai-codex-prompt-evaluation.md`。

## 15. Prompt v29 / Guide v25 对确定性 benchmark 的影响

v25/v23 建立 compact author handoff、repair evidence 和 side-effect-free preflight；v27/v24 又修正 raw-text
maximality evidence、ordered `common_shape` 与 repair progress。它们没有替换 production inducer 的 N-way/顺序
契约，因此 §14 的 SWDE/Dragnet、speed 和 order-invariance 报告仍是最新已落盘确定性结果；但最新 raw-text audit
变化尚未重跑 dataset/scaling，不能声称 §14 已覆盖该新边界。v29/v25 再增加 target-local repair 与 prompt budget
fail-closed，同样不改变 induction 算法。当前冻结文本为：

| 内容 | chars | SHA-256 |
| --- | ---: | --- |
| static select | 1163 | `2996e4922b7f63b3c0f06350994286ca9ea2ae95058b95f028162cb7d2c66c66` |
| static write | 1388 | `a4563846d6afe9deed5eea34e573c779989d4ed21a61493a59fe9d02926b66be` |
| Guide v25 content | 按 topic 披露 | `16641380157e6a294721bd3458cce6a790d8da168a7f3da8f03a964026e00a54` |

### 15.1 Author brief 与预算

supervisor 仍把完整 bootstrap manifest 保存在 audit/run-dir，但只向 author 发送自洽的
`webarchiver-site-ai-author-brief-v1`：capture IDs/URLs、最多两个 generic rich semantic targets、markup-centered
samples、codec path/hash、exact codec spans、target counts 和 all-pass validation summary。target 为零时 brief 进入
`scaffold_only` 模式，不携带 targets。

r50 的 `author_prompt` audit：

| 指标 | 值 |
| --- | ---: |
| prompt bytes | 11,576 |
| base prompt bytes | 1,281 |
| guide bytes | 1,771 |
| brief bytes | 8,422 |
| repetition ratio | 0.001423 |
| amplification ratio | 0.992285 |
| hard budgets | 12,000 / 0.12 / 1.08 |

同一 r50 run 的四个 prompt 文件合计 18,793 chars；相较 r43 的 31,603 chars，减少约 40.5%。该成本下降没有
改变确定性 validation：fixed point、governance、全部 visible extraction 和 byte-exact round-trip 仍由程序执行。

预算是发送前 hard gate，不是观测指标。程序在 author prompt 构造后、Codex author turn 之前要求 UTF-8 bytes
不超过 12,000、16-token repetition ratio 不超过 0.12、amplification ratio 不超过 1.08；任一超限都会保存完整
audit 和 SHA 后 fail-closed，不静默截断 targets。r64 BeachAudio 的六个 author targets 形成 9,627-byte brief、
13,004-byte prompt，只触发 `bytes=13004>12000`，因此 0 author tools、0 validation revision。该结果暴露的是 author
evidence 需要确定性压缩/分页，不是字段提取失败，也不能通过放宽 cap 改写 §14 数据集质量。

### 15.2 MCP stdio surface 与 side-effect-free preflight

v25 将 author 和 repair MCP surface 设为空；write 仍保留 supervisor bootstrap 的 9 个直接/meta tools。新增
`mcp_stdio_probe.py` 在不调用 LLM、不调用 mutating tool 的前提下，对 select/write/author/repair 分别执行
JSON-RPC `initialize` 与 `tools/list`，并把 artifact root 放在临时目录。

r47/r48 因复用非空 evaluation workspace 在 provider 启动前 fail-closed；r49 修正后 preflight `ready`，四 phase
均 `exact_surface=true`：select 4 tools、write 9 tools、author 0、repair 0。这消除了原先无法区分“进程内 schema
正确”和“真实 stdio surface 正确”的测试缺口，但不保证 provider 一定会调用 author patch。

### 15.3 Repair page 与 router contract

repair report 现在显式记录 `repair_targets_total`、`repair_targets_omitted` 和
`repair_target_page={limit,returned,total,omitted,has_more,page_complete,evidence_truncated}`。长 expected/observed
保留 bounded excerpt，同时附原始长度、UTF-8 bytes、representation、SHA-256、`truncated` 与 first-difference
span；超过 128 targets 时由下一次 deterministic validation page 继续，不静默丢失。

新增 `router_contract` target：当历史样本无法加载或无法 route 时，向 fresh repair 提供完整 allowed script、sample
URL、expected route 和 `replace_entire_file=true`，明确禁止在坏 router 后追加 alias。单元测试已覆盖长值 metadata、
overflow page 和 replace-entire-file target；真实 LLM 首次使用该机制的是 r51，但在 select 阶段 900s/0 token 超时，
所以 router repair 仍未有真实成功证据。

### 15.4 v27/v24 raw-text 与 repair 边界

BeachAudio r58 的 `region_49.script` 包含 JavaScript 字符串形式的 `<span>`/`<img>`，旧 audit 将它们误判为实际
DOM shared markup。v27/v24 只排除 script/style/raw-text 与 embedded carrier 内的 tag-like data；真正 DOM hole
中的重复 markup 仍必须按有序 `common_shape` lift，所以这不会削弱“找最大模板”的目标。当前 deterministic
profiler 还把 attribute/comment field value 标为 non-DOM origin，并为截断的 `common_shape` 保留
`total/truncated`，避免 tag 集合或截断前缀被误读为完整 DOM 结构。repair 侧新增 checkpoint、
恰好一次成功 `file_change`、声明范围内真实变化、禁止其他 repair tool 和一次 fresh stall retry，防止无修改 turn
继续消耗 validation revision。这些是生成期 deterministic evidence/gate，不是新的 SWDE field 或 induction speed
结果。

v29/v25 又把 repair 范围绑定到 target 本身：codec target 必须匹配 checkpoint source SHA，变更只能落在 supplied
marker/literal span（block marker 扩展到平衡 block），相关 codec config 只能改动该 target field；router contract
才允许 whole-file replacement。越界 codec/config 或 source mismatch 会先恢复 checkpoint，再给同一模型一次 fresh
scope retry；同一 checkpoint 再犯则 `repair_scope_failure_count` fail-closed。额外 repair tool、无 accepted patch 等
progress violation 走独立的 stall retry。两组计数分开，确保“改错地方”和“没有有效 patch”不会混在一起。

v28 进一步让 author/repair handoff 明确其 webarchiver MCP surface 为 0，只能使用已给 brief/target 与 draft；r61
验证了该 zero-MCP synthetic success，r62 则在同一 v28 gate 下因 repair stall fail-closed。v29/v25 的 r63 synthetic
success 与 r64 prompt-budget fail-closed 均没有修改 §14 的 deterministic dataset/scaling/order 报告。

### 15.5 对数据集结论的限制

r46--r67 中 r55、r61、r63、r65 完成 synthetic staging；r56--r58、r62、r66、r67 BeachAudio repair 未 staging，r59
是 provider author stall，r60 只有 preflight，r64 在 author prompt budget 前 fail-closed。它们没有修改 SWDE/Dragnet 输入、
inducer 或 §14 报告，不能把 provider timeout、router/repair failure 或 prompt budget rejection 混入字段准确率或
速度分母。下一次真实验收必须在同一 BeachAudio split 完成全历史 validation、visible/holdout hard gates 和 staging；
随后仍需另行运行 `uses_real_llm=false` 的 dataset/scaling/order benchmark，不能用真实 Codex 成败替代模板质量结论。

### 15.6 r61--r67 生成期结果摘要

| run | fixture | Prompt / Guide | elapsed | tools / tokens | 生成期结论 |
| --- | --- | --- | ---: | ---: | --- |
| r61 | synthetic | v28 / v24 | 64.83s | 1 / 28,800 | staging 成功，visible/holdout 全部确定性 hard gates 为 1.0 |
| r62 | BeachAudio | v28 / v24 | 731.37s | 5 / 548,424 | 3 validation failures、2 revisions；一次 stall retry 后 fail-closed |
| r63 | synthetic | v29 / v25 | 54.57s | 1 / 28,592 | staging 成功，与 r61 相同的质量 hard gates 为 1.0 |
| r64 | BeachAudio | v29 / v25 | 16.79s | 0 / 8,505 | `13,004>12,000` author prompt budget fail-closed，未进入 author/validation |
| r65 | synthetic | v29 / v25 | 95.08s | 1 / 20,642 | staging 成功，visible/holdout 全部质量 hard gates 为 1.0 |
| r66 | BeachAudio | v29 / v25 | 679.40s | 3 / 434,796 | budget 11,356 bytes pass；EOF newline scope violation retry 后 fail-closed，repair 未被 validation 接受 |
| r67 | BeachAudio | v29 / v25 | 716.49s | 10 / 433,134 | EOF normalization verified；3 accepted revisions 后因非 EOF target-scope insert/delete fail-closed，未 staging |

这张表只描述真实 Codex 生成流程。r61/r63/r65 的成功证明正常 zero-target author fast path 可用；r62 证明 v28 stall
gate 会拒绝连续无 accepted patch，其旧 historical reporting 中 `slot_absent Description` 曾被两个级联 anchors
隐藏，当前 causal-first reporting 已修正；r64 证明 v29 budget 在发送 author prompt 前拒绝超限 evidence。它们既不是新的
SWDE/Dragnet field benchmark，也没有给 target-local gate 提供真实 BeachAudio repair 成功证据。

r66 是 r64 的发送预算后续：相同 6 targets 经确定性压缩后 brief 为 7,979 bytes，author prompt 为 11,356 bytes，
repetition 0.005622、amplification 0.992137，全部通过 hard budgets。首次 repair 随后删除 target span 外的 codec
EOF newline，精确 violation 为 `0.codec.html:delete@43641:43642`；checkpoint restore 后 fresh scope retry 仍重复该
删除，最终 scope retry/failure 各 1、validation revision 0。该结果只验证 fail-closed 范围门，不能据此评价修后
BeachAudio field、assert 或 round-trip 质量。

r67 保持相同 6-target、11,356-byte budget-pass author input。EOF normalization 后没有再出现
`delete@43641:43642`；前三个 repair cycles 最终通过 gate 并形成 3 个 accepted validation revisions。第四轮随后先越界删除
`delete@12484:12523`，scope retry 后最终越界插入 `insert@12527:12527`，因此 fail-closed、未 staging。该结果只
验证 EOF normalization 和后续非 EOF target-local gate，不提供可接受的最终 BeachAudio template/field/round-trip
质量结果。
