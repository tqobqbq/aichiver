# 代码文件重新布局详尽执行方案

> 状态：已修订的执行提案；WP-00/WP-01 通过后可启动纯布局，learning activation 需独立批准  
> 基线日期：2026-08-18  
> 适用仓库：`/root/python_project/aichiver` 当前 dirty working tree  
> 上位设计：`docs/code-file-relayout-plan.md`  
> 目标：在保持现行 fresh 产品合同、事务语义、frontier ID 顺序、人工审核和 fully trusted package 模型不变的前提下，完成三平面边界、目录重排、大模块拆分、测试镜像和最终证明；真实 learning activation（X/Y training/checkpoint）另作为独立语义工作包。

## 一、执行原则

### 1. 工作基线

1. 当前 dirty working tree 是唯一功能基线，不能从 `HEAD` 恢复已经被 fresh runtime 取代的旧实现。
2. 搬迁前先形成可回溯 checkpoint，记录 Python collect、核心 unit、frontend test/build 和可用 integration 的状态。
3. 每个工作包结束后仓库必须可导入、相关命令可执行；不保留长期破损的中间状态。
4. 机械移动、职责拆分、公开 contract、运行接线和清理必须分提交。
5. 不保留旧内部 import alias、re-export shim、双目录入口或 compatibility module。
6. 一个工作包未取得完成证据，不开始依赖它的下一个工作包。
7. 当前工作树已有大规模未提交修改，composition、learning 和 `site_ai` 根目录边界稳定前，不并行改动同一批核心文件。

### 2. 每个工作包的固定步骤

1. 确认入口条件和基线结果。
2. 列出生产文件、测试、文档、字符串型 module path、spawn target 的影响面。
3. 先增加或收窄 contract test。
4. 做机械移动并更新全部 import/path。
5. 运行机械移动测试门。
6. 在独立提交中进行语义拆分或接线。
7. 运行功能测试、降级测试和必要 integration。
8. 记录提交、命令、通过/失败/skip 和剩余风险。
9. 扫描并删除旧路径残留。

### 3. 提交类别

- `checkpoint`：只冻结现有行为。
- `contract`：只定义类型、协议、依赖方向和测试护栏。
- `move`：只移动文件并同步路径。
- `split`：只拆分职责，公开行为不变。
- `wire`：只改变 composition 或运行数据流。
- `cleanup`：只删除旧路径、空壳和过时文档。
- `verification`：只运行门并记录证据，不改实现。

一个工作包可以包含按顺序执行的多个提交，表中的复合类型表示该提交序列；单个提交若同时属于两个类别，应继续拆分，同一原子移动必须同步更新全部 import 是唯一例外。

### 4. relayout 与 learning activation 的边界

`move/split/contract` 工作包只改变路径、ownership、protocol 和 wiring，不新增 production `predict/update`，不改变默认
discovery、事务/recovery 或 frontier 顺序。真实 learning activation 才会新增 `FeatureVector(X)`、runtime-private
fast-feedback item、`ProcessUrlResult.page_reward(Y)`、概率前插、known-commit training 和 checkpoint；它必须作为独立、
可回退的 `wire` 提交。关闭或降级该分支后，普通 frontier 仍是纯 `get_urls.id ASC`。

## 二、全程不可破坏的不变量

| 编号 | 不变量 |
|---|---|
| I-01 | 普通 frontier 与 durable cursor 始终按 `get_urls.id ASC`；仅获批的 WP-07 fast-feedback lane 可概率前插，且必须共享 hard gate、去重、in-flight 与结算屏障，并以有界 burst 防止普通 lane 饥饿。 |
| I-02 | `ProcessUrlResult` 公开固定三态；仅在 WP-06 后增加 `0..1` 的可选 `page_reward`（Y），不公开 host 的 inserted URL 列表。 |
| I-03 | 默认 hook ID 和默认顺序保持稳定。 |
| I-04 | `discover-links` 继续负责 final URL、有效 `<base>`、相对 URL 解析和 `ctx.urls.submit_many`。 |
| I-05 | 普通 fetch 默认零内容持久化；archive、Artifact、URL 和业务表写入仍显式发生。 |
| I-06 | accepted package 仍为 fully trusted；process boundary 不是 hostile-code sandbox。 |
| I-07 | validation 仍为同一 worker/root transaction 中的 `prepare -> trial -> rollback`；activation 仍只执行 prepare。 |
| I-08 | capture identity 仍使用 `CaptureRef(kind, id)`；browser-facing 大整数仍是 canonical decimal string。 |
| I-09 | `site_package_sdk` 是 package 使用稳定 contract 的首选 facade；fully trusted package 仍可按产品合同 import 内部 `aichiver`、`aichiver_site_package_sdk`、标准库和第三方库，import 不是安全边界。 |
| I-10 | 只有 fast-feedback 目标 operation 已知 COMMIT 成功且队列项有 X、结果有 Y 时才调用注入的 `learning.record(X, Y)`。 |
| I-11 | learning 或 authoring 故障不能把成功的 execution transaction 改判为失败。 |
| I-12 | accepted package 的 process/render/periodic/frontend 不依赖 LLM provider、MCP 或 authoring preflight 可用。 |
| I-13 | Git ref、candidate seal、release pointer、workflow CAS 和 recovery 语义不因拆文件改变。 |
| I-14 | 不保留旧内部 import alias、双入口或兼容层。 |

## 三、交付物

- 上位布局设计：`docs/code-file-relayout-plan.md`。
- 本详尽执行方案。
- 建议新增 `docs/code-file-relayout-execution-log.md`，逐工作包记录提交、命令、通过/失败/skip、剩余风险。
- baseline 测试清单。
- import graph/SCC 证据。
- 旧路径到唯一新路径的迁移表。
- execution、learning、governance、authoring 独立 readiness 和 degradation 证据。
- 最终 `src/`、`tests/`、`frontend/src/` ownership tree。

`.artifacts/` 可以保存命令输出，但规范结论必须进入文档或自动化测试。

## 四、工作包总览

| 工作包 | 名称 | 依赖 | 类型 |
|---|---|---|---|
| WP-00 | 冻结 fresh checkpoint | 无 | checkpoint |
| WP-01 | 三平面 import/ownership 护栏 | WP-00 | contract |
| WP-02 | composition contract 与 lifecycle | WP-01 | contract/split |
| WP-03 | 独立 ExecutionRuntime、child factory 与 production entrypoint | WP-02 | split/wire |
| WP-04 | 独立 GovernanceRuntime、AuthoringRuntime 与禁用 learning 接线 | WP-03 | contract/split/wire |
| WP-05A | 拆 hard URL policy 与 topic-learning policy | WP-01 | contract/split |
| WP-05B | 机械建立 `learning/` 与低层 parsing/extract primitives | WP-05A | move |
| WP-06 | 最小 `FeatureVector(X)` 与 `ProcessUrlResult.page_reward(Y)` contract | WP-05B | optional contract |
| WP-07 | 概率 fast-feedback 前插、Y 返回、known-commit training（独立 learning activation） | WP-06、WP-12、WP-14A | optional wire |
| WP-08 | 移动并按 owner 拆分 Site-AI package primitives | WP-01 | move/split |
| WP-09 | 移动 authoring agents/tools/MCP/review | WP-04、WP-05B、WP-08 | move |
| WP-10 | 移动 workflow state/console，清空 `site_ai` 根目录 | WP-08、WP-09 | move |
| WP-11A | 消除 MCP broker/server cycle | WP-09 | split |
| WP-11B | 验证 WP-03 已消除 dispatch/production cycle | WP-03 | verification |
| WP-11C | 消除 paths/settings cycle | WP-01 | split |
| WP-11D | 消除 politeness backend cycle | WP-01 | split |
| WP-11E | 消除 template-tree SCC | WP-01 | split |
| WP-11F | 运行完整静态 AST import SCC gate | WP-10、WP-11A～WP-11E | verification |
| WP-12 | 拆分 runtime/source/workflow 大模块 | WP-10、WP-11F | split |
| WP-13 | 拆分 authoring/Codex/preflight/visibility/template-tree | WP-09、WP-11A、WP-11E | split |
| WP-14A | 重排 application | WP-03、WP-04、WP-12、WP-13 | move/split |
| WP-14B | 重排 API | WP-04、WP-14A | move/split |
| WP-14C | 重排 DB | WP-01 | move/split |
| WP-15A | 拆 capture/replay | WP-11D | split |
| WP-15B | 拆 execution gates 内部职责 | WP-05A | split |
| WP-15C | 把 `route_packages/*` 机械并入 `execution_gates/` | WP-14A～WP-14C、WP-15B | move |
| WP-16A | Frontend feature-first 结构移动 | WP-14B | move/split |
| WP-16B | Learning status | WP-07、WP-16A | optional wire |
| WP-17 | Tests 最终镜像 production ownership | WP-12、WP-13、WP-14A～WP-14C、WP-15A～WP-15C、WP-16A；若执行 WP-07/16B，也依赖它们 | move/split |
| WP-18 | 文档/旧路径清理与全量验证（分 18A/18B） | WP-17 和所有本次选择执行的可选分支 | cleanup/verification |

WP-06/WP-07 共用一次 learning activation 批准，都是可选分支，不应阻塞无 learning 的 relayout 主线。WP-06 只定义 dormant
contract；WP-07 排在 WP-12 和 WP-14A 之后，才开始生成、传输和消费 X/Y，并在稳定后的 coordinator 中恢复 fast-feedback
lane。WP-16B 仅在该分支完成后执行。

---

## 五、WP-00：冻结 fresh checkpoint

### 目标

把当前 fresh runtime/SDK 大重构固定为可复现基线，使后续能区分既有失败与布局回归。

### 步骤

1. 保存：
   - `git status --short`；
   - `git diff --stat`；
   - 已删除、修改、未跟踪文件清单；
   - 当前主要模块行数和 import SCC。
2. 记录当前功能目标：trusted worker、typed SDK、ID sweep、periodic/frontend、source/workflow、fresh schema。
3. 运行 collect：

   ```bash
   python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib --collect-only -m 'not integration'
   python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib --collect-only -m integration
   ```

4. 运行核心聚焦测试：

   ```bash
   python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib \
     tests/unit/site_package_sdk/test_contracts.py \
     tests/unit/site_ai/runtime/protocol/test_operations.py \
     tests/unit/site_ai/runtime/test_dispatch.py \
     tests/unit/site_ai/runtime/settlement \
     tests/unit/site_ai/runtime/test_recovery.py \
     tests/unit/site_ai/runtime/test_worker.py \
     tests/integration/application/execution/frontier/test_runner.py \
     tests/unit/application/execution/periodic/test_runner.py \
     tests/unit/site_ai/source \
     tests/unit/site_ai/workflow/runner
   ```

5. 运行 frontend：

   ```bash
   npm --prefix frontend run test
   npm --prefix frontend run build
   ```

6. 显式运行 integration：`python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib -m integration`；`-o addopts=''` 明确覆盖仓库默认的 `not integration` 过滤。PostgreSQL/provider 不可用时记录 skip/未取得证据，不能算通过；live smoke 另需 `AICHIVER_LIVE_SMOKE=1`。
7. 明确记录主线二现状：default learning hook 是 no-op；生产路径没有 predict/update；CLI save 不等于已训练。
8. 创建 checkpoint 提交；可增加仅本地、含日期的 checkpoint tag。

### 完成门

- collect 无未知 import crash；
- 核心结果和已知失败有记录；
- 有唯一 checkpoint；
- 本包未开始文件迁移。

### 失败处理

未解释的 collect/核心测试失败必须先修复或登记为基线债务，不能在未知失败上开始全仓搬迁。

---

## 六、WP-01：建立三平面 import 和 ownership 护栏

### 目标

在移动代码前，让错误依赖方向自动失败。

### 新增测试

```text
tests/contract/
├── test_import_boundaries.py
├── test_import_graph.py
├── test_repository_structure.py
├── test_docs_paths.py
└── test_sdk_surface.py
```

### 步骤

1. 复用当前 `test_application_import_boundary.py`、`test_repository_structure_doc.py` 的有效检查，但暂不移动原测试文件。
2. 用 `ast` 读取 `src/**/*.py` 的绝对和相对 import：解析 `ImportFrom.level`、函数/方法内 import、package `__init__.py` 边，不执行目标模块。
3. 分类路径：composition、application.execution、application.learning、site_ai.runtime、workflow、source、authoring、package、learning、api、db、sdk。
4. 禁止：
   - execution → authoring；
   - execution → learning implementation；
   - learning → `site_ai`；
   - source/package → workflow runner；
   - db → application/API/learning/workflow；
   - public facade `site_package_sdk` → `aichiver.*` runtime/application/db internals；facade 可且只可 re-export `aichiver_site_package_sdk` 的稳定 surface，host-side adapter 依赖单独记录，不把 trusted package import 当作安全违规；
   - 除 `composition/` 外，一个模块同时依赖 execution、learning、authoring。
5. 当前平台内部结构性违规可用有限 allowlist 作为消债台账；每项标注来源、目标和负责删除的工作包，allowlist 只能减少。它不扫描 trusted package 的可见 import，也不是 package 权限策略；不要为 fully trusted package 建立“只允许 SDK”的伪安全 allowlist。
6. 禁止内部模块通过自身 package `__init__.py` 反向 import。
7. 保存当前 SCC 快照，明确五组已知循环；同时记录当前未跟踪文件和 dirty-tree diff 口径。

### 完成门

- 新违规立即失败；
- 现有平台内部违规均有带工作包编号的显式 debt allowlist；
- `tests/contract/test_docs_paths.py` 与路径/ownership 规则一并纳入护栏；
- contract test 不依赖 DB、网络或 LLM。

---

## 七、WP-02：提取 composition contract 和 lifecycle

### 目标

先定义独立 runtime 形状，再迁移具体实现，避免拆 `ProductionSiteAiRuntime` 时把依赖扩散到 API/CLI。

### 目标文件

```text
src/aichiver/composition/
├── contracts.py
├── status.py
├── lifecycle.py
└── __init__.py
```

### 步骤

1. 从 `api/runtime.py` 提取通用 lifecycle：`new/building/ready/stopping/stopped/unavailable`。
2. 定义窄 protocols：`ExecutionRuntime`、`LearningRuntime`、`GovernanceRuntime`、`AuthoringRuntime`。
3. 每个 protocol 只暴露本平面的 use-case facade、status 和 `close()`，不暴露任意 repository/session/worker。
4. 定义独立 status：execution/governance/authoring 使用 available/ready；learning 允许 degraded/disabled。
5. 允许 local umbrella container 聚合四个 runtime，但禁止重复实例化底层 store/worker 或充当 service locator。
6. 为 cancellation、startup failure cleanup、double start/stop 写等价测试。
7. 本包不切换 `api.app` wiring，只建立 contract 与 primitive。

### 完成门

- lifecycle 不 import FastAPI、Site-AI authoring 或 learning model；
- 四类 protocol 可由独立 test double 实现；
- 现有 manager 仍可运行。

---

## 八、WP-03：独立 ExecutionRuntime

### 目标

accepted package 的 process/render/periodic/frontend 不构造 LLM generator、MCP、candidate review 或 preflight。

### ExecutionRuntime 所有组件

- `DirectExecutionController`；
- package repository/release 的只读 current snapshot 视图；
- `TrustedPackageWorker`；
- 按 operation kind 注入的 `ProcessUrlServices`、`RenderServices`、`PeriodicServices` 等 child service graph；
- `FrontierRunner`、`PeriodicTaskRunner`；
- `FrontendRuntime`、`PackageRenderService`；
- `ArchiveService`；
- coordinator builder 独占 leadership。

### 步骤

1. 从当前 composition 标出 execution-only 构造代码，并把 validation/activation 所需的 governance 能力改成窄 protocol，不把 `CandidateStore`/activation settler 塞进通用 execution runtime。
2. generator、workflow runner/reconciler、candidate mutation、delete coordinator 暂留旧 composition。
3. 建立 `composition/execution.py`、`composition/coordinator.py` 和 operation-specific services factory。
4. execution 只持有 current snapshot resolver；不能通过 facade 获得 candidate/write API。
5. CLI `frontier-loop`、`periodic-run`、`run-topic` 切到 coordinator composition。
6. render/frontend/action 查询切到 execution lifecycle；API 的原子 lifespan 切换留到 WP-04，避免过渡期构造两套 service graph。
7. 原子完成 runtime cycle 与 capability split：先把 `OperationServices`/`ServicesFactory` 移到
   `runtime/protocol/services.py`，dispatch 只接收显式 factory并删除 production lazy fallback；建立
   `runtime/execution_entrypoint.py:dispatch_execution_envelope` 作为 worker 默认 target，另建
   `runtime/governance_entrypoint.py:dispatch_governance_envelope` 作为 governance worker 的显式 target。禁止单一入口按
   operation kind 同时导入 execution 与 candidate/publication graph。
8. 不改变 operation envelope、settlement、recovery、leadership、source pin。

### 必测场景

- 无 Codex binary/config 时 execution 可构造；
- authoring cgroup 路径无效时 execution 可构造；
- package 0 deploy、render、frontend、frontier runner 可取得；
- coordinator leadership 只由 coordinator builder 获取；
- API runtime 不获取 leadership；
- 默认 worker target 可通过真实 spawn 启动 process_url/render；
- governance 显式 target 可通过真实 spawn 启动 validation/activation，默认 execution child 静态图不含 `CandidateStore`；
- shutdown 只关闭 owned resource 一次。

### 完成门

`composition.execution` 静态 import 图不包含 agent、MCP、tool broker、model visibility、preflight；`dispatch` 与
`production` 不再属于同一 SCC；execution/governance 双入口均可真实 spawn，且默认 execution child 不导入 candidate 或
publication write graph。

---

## 九、WP-04：独立 GovernanceRuntime、AuthoringRuntime 与禁用 learning 接线

### 目标

把 package 治理状态机与 LLM transport 分开。没有 provider 时仍能读取 package/job/review facts，并明确报告 generation unavailable。
同时给 API 固定一个不加载模型的 `DisabledLearningRuntime`，使四类 runtime contract 在强制主线上都有 concrete 实现；WP-07
获批后只替换 learning 实现，不再改 API lifecycle 形状。

### GovernanceRuntime

- source/candidate/release 治理视图；
- `WorkflowStore`、`WorkflowRunner`；
- review/accept/reject/cancel/delete；
- validation/activation operation interface；
- `WorkflowReconciler`；
- console read/query service。

### AuthoringRuntime

- concrete `AgentWorkflowGenerator`；
- Codex/Claude；
- agent supervisor/run/lease；
- MCP/broker/tools；
- prompt/guide/reference/templates；
- visibility/audit/preflight；
- process/cgroup resources。

### DisabledLearningRuntime

- 实现 WP-02 的 `LearningRuntime` 窄接口并报告 `disabled`；
- 不 import checkpoint/FTRL/calibration，不执行 predict/update，不创建 fast-feedback lane；
- 对可选预测调用返回明确 neutral/disabled 结果，`record(X, Y)` 为受监控的 no-op；
- WP-07 获批后由 active learning composition 原子替换，execution 不感知 concrete model。

### 步骤

1. 将 `PackageGenerator` protocol 归 workflow 所有。
2. Governance 构造时注入 generator：可用时为 concrete generator，不可用时为 `UnavailablePackageGenerator`。
3. workflow read/review/delete/cleanup 不因 generator unavailable 而无法构造。
4. preflight/provider status 从 execution readiness 移出。
5. 在 execution builder 已有真实 child entrypoint 后，API lifespan 一次性切换为 execution、disabled learning、governance、authoring 四个 runtime；不在 WP-03/WP-04 之间并行构造两套 store/worker graph。
6. storage cleanup/reconciliation 保持 governance 所有权。
7. 增加“authoring 构造失败但 accepted package execution 可用”测试，并证明 API 不因可选平面失败而把 execution 标为 unavailable。

### 完成门

- 四个 runtime slot 有独立 lifecycle/status，默认 learning 明确报告 disabled；
- package/job 读取在 authoring unavailable 时可用；
- generation 返回明确 unavailable，而不是令整个 API dependency 503；
- 人工审核和 activation 规则不变。

---

## 十、WP-05A/05B：先拆 policy，再机械建立 `learning/`

### WP-05A：拆分 mixed URL policy

`candidate_discovery/config.py` 和 `config/url-filter-policy.json` 当前混合 execution hard gate 与 learning policy，不能整体移动。先拆为：

```text
execution_gates/url_policy.py + config/url-safety-policy.json
  allowed_schemes, auth/utility/trap tokens, tracking/session keys,
  max_url/query length, query trap limits, repeated path limit,
  page_admit_safety_limit

learning/discovery/policy.py + config/topic-learning-policy.json
  admit_threshold, admit_floor, probabilistic_admit_per_page,
  asset_cost_penalty, ml_priority_scale, fast_feedback_probability
```

两个 loader 各自拒绝对方字段，config validation 同步更新。本包只拆 owner/schema 和保持现值语义，不接模型、不改变 admission 结果。`execution_gates/` 可先承载 hard policy；WP-15C 后续把 `route_packages` 的内容机械并入该目标 package。

### WP-05B：机械迁移

只改变机器学习、评分、候选发现代码的所有权和路径，不改变预测、评分或训练结果。

### 迁移表

```text
ai/online_model.py                 -> learning/model/ftrl.py
ai/calibration.py                  -> learning/model/calibration.py
candidate_discovery/features.py    -> learning/discovery/features.py
scoring/scale.py                   -> learning/topic/scale.py
scoring/topic_profile.py           -> learning/topic/profile.py
scoring/topic_page_scorer.py       -> learning/topic/page_scorer.py
scoring/term_mining.py             -> learning/topic/term_mining.py
scoring/unicode_scripts.py         -> extract/primitives/unicode_scripts.py
application/frontier_feedback.py   -> learning/feedback/rewards.py
scoring/link_context.py             -> parsing/primitives/link_context.py
scoring/lexical.py                  -> extract/primitives/lexical.py
application/topic_active_learning.py -> application/learning/active_learning.py
application/topic_review.py          -> application/learning/review.py
application/topic_term_mining.py     -> application/learning/term_mining.py
```

`ai/cli_runtime.py`、`ai/authoring_lock_guard.py` 不进入 learning，留到 WP-09。

### 步骤

1. 建立 `learning/model`、`discovery`、`topic`、`feedback`。
2. 在 WP-05A policy split 已通过后，移动纯算法和类型，更新 production/tests/docs import；通用 link/text primitive 留在 parsing/extract 下层。
3. 保留模型文件 magic、format version、feature schema 和 checkpoint 行为。
4. 不接通 X/Y training；只证明移动前后结果等价，默认 hook 保持 no-op。
5. 所有消费者迁移完成后才删除旧 `candidate_discovery`、`scoring`、`ai` 残余。

### 测试门

- online model persistence；
- candidate discovery；
- hard/topic policy schema、旧值等价和 cross-field rejection；
- topic page scorer/profile/term mining；
- readable-text benchmark unit；
- model blob round-trip 和 fixture digest 等价。

### 完成门

WP-05A 后两个 policy owner/schema 独立且行为等价；WP-05B 后模型和评分测试逐项等价，生产行为仍保持“learning 尚未真正接通”，hard policy 不通过 learning implementation 被 execution 引入。

---

## 十一、WP-06：最小 X/Y contract

### 目标

只定义 package 真正需要看见的两个值：链接侧的 `FeatureVector(X)` 和目标页处理返回的 `page_reward(Y)`。本包不生成 X、
不填充 Y、不传输 inserted URL、不创建 fast lane，也不训练；这些行为全部留给 WP-07。

### 固定类型

```python
@dataclass(frozen=True, slots=True)
class FeatureVector:
    indices: tuple[int, ...]  # 严格递增、去重的 FTRL 哈希索引

@dataclass(frozen=True, slots=True)
class ProcessUrlResult:
    outcome: Literal["completed", "skipped", "deferred"]
    page_reward: float | None = None  # Y，finite 0.0..1.0，仅 completed 可返回
    reason_code: str | None = None
    retry_after_seconds: int | None = None
```

`UrlCandidate` 增加 keyword-only `feature_vector: FeatureVector | None = None`，因此 batch 仍是现有
`ctx.urls.submit_many(candidates)`，每个 URL 与自己的 X 自然对应，不增加平行列表或单 URL 假接口。WP-06 只让 SDK、facade
和 exact codec 认识这些 dormant 字段；默认 discovery 继续不填充 X，默认 `process_url` 继续令 Y 为 `None`。

### 完成门

- `FeatureVector` 不可变、可编码；indices 只接受 exact `int`，拒绝 `bool`，满足
  `0 <= index < HASH_DIM`，严格递增且不重复，并有单 URL 数量/字节上限；
- `page_reward` 不是自由形状 report，只接受 finite `0..1`；`skipped/deferred` 必须为 `None`；
- contract 存在但默认 pipeline 不生成/消费 X/Y，源码仍没有 fast-feedback lane 或 production update；
- 现有三态 settlement、rollback、deferred 和 recovery 行为不变。

---

## 十二、WP-07：接通 X/Y training 和 checkpoint

> 这是独立 learning activation 工作包，不阻塞无 learning 的目录重排。

旧代码曾有 `FastFeedbackLane`、概率配置、fast-lane selection 和易失 X cache，但 production discovery 没有调用
`FAST_LANE.push`，也没有生产 `put/pop + MODEL.update` 闭环；fresh runtime 随后删除了这些入口。因此本包是恢复思路并重新
接通，不是机械复活旧文件。

### 数据流

```text
DOM
→ 提取 FeatureVector(X)
→ submit_many(UrlCandidate(url, feature_vector=X))
→ child DirectUrls 只收集本次 inserted 的 (url_id, X)
→ source operation known COMMIT
→ runtime-private worker result 返回 inserted URL + X
→ parent learning service predict + 概率抽样
→ 抽中的 URL + X 前插 bounded fast-feedback lane
→ coordinator 优先取 fast lane，但每个 bounded burst 后为非空普通 lane 让出一次
→ URL + X 一起转入同一 in-flight/settlement barrier
→ 目标页 process_url 返回 ProcessUrlResult(outcome, page_reward=Y)
→ known COMMIT
→ X 和 Y 都存在时 learning.record(X, Y)
→ learning service 内部更新模型、calibration，并按现有节奏保存 checkpoint
```

### 步骤

1. `discover-links` 从当前页面直接生成有界 `FeatureVector(indices=...)` 并放入对应 `UrlCandidate`；原始 DOM 不进入 URL
   行、worker result 或队列。
2. `DirectUrls` 根据自己产生的 typed submission outcome 私下收集 `inserted + X`。package 公开返回的
   `ProcessUrlResult` 不含 inserted 列表，不能伪造 host 事实。dispatcher 在 COMMIT 前验证私有 worker result 的项目数、
   单向量和总字节上限；只有 COMMIT 已知成功才返回 parent。existing/duplicate/rejected、deferred、rollback、commit unknown
   均不发布。
3. parent learning service 对每个新 X 调用现有模型预测，再按 `topic-learning-policy` 中的 `0..1` fast-feedback 概率抽样。
   抽中的一个队列项只携带 `url_id + X`，不再建立独立 pending feature store。served prediction/confidence 不属于 X，
   第一版不为 calibration 另加队列字段；队列满或 learning degraded 时只丢快速训练机会。
4. 在当前 coordinator 中新增 bounded fast-feedback lane。它通常先于普通 FIFO poll，但连续 fast selection 达到
   `max_fast_feedback_burst`（默认 8）且普通 queue 非空时，必须先选择一个普通 item；该计数器只在 coordinator 内存，
   不增加持久状态。lane 必须重读 URL/hard gate，拒绝重复 queued/in-flight ID，并把 `url_id + X` 一起转入同一
   selection，保留到 settlement 完成；普通 DB scan 和 durable cursor 仍按 `get_urls.id ASC`。sequence cache 造成的低 ID、
   当前 fixed tail 之外的新 ID、并发 normal scan 和失效 URL 都要有明确测试。fast-feedback probability 属
   `topic-learning-policy`；burst 上限是 execution scheduler 的 liveness 设置，不属于 hard URL safety policy。
5. 默认页面流程在 child 内把现有 `0..100` topic score、readability 和 hub evidence 经
   `shaped_training_reward` 转为最终 `page_reward: float 0..1`。公开 `ProcessUrlResult` 只增加该 Y，不增加 discovered URL
   或自由形状报告。
6. execution 先按原规则 settlement；只有 fast-feedback item 的结果为 `completed`、目标 root transaction 已知 COMMIT、
   X/Y 都有效时，才调用 composition 注入的 `learning.record(X, Y)`。execution 不 import FTRL 实现；
   learning service 负责 lazy load、schema 校验、update、calibration 和保存节奏。
7. `skipped`、`deferred`、异常、rollback、CAS 冲突、commit unknown、X/Y 缺失或 schema 不兼容都不训练。learning 更新或
   checkpoint 失败只标记 degraded，不回滚已经成功的 URL execution；URL 以后仍可由普通 sweep 执行。
8. checkpoint 使用现有真实协议：先原子 replace 模型文件，再原子 replace 以 model digest/update count 绑定的 calibration 文件；
   两次替换间崩溃时保留有效模型并重置不匹配 calibration。不引入训练事件表、bundle-level atomicity 或 exactly-once。

### 必测场景

- 生产 discovery 确实生成 X，private worker result 只含 `inserted`，且只有 source known COMMIT 后才可能进入 fast lane；
- 队列满、重启和 learning disabled 时 URL 仍由普通 ID lane 执行；
- fast lane 优先于普通 FIFO，但 `max_fast_feedback_burst` 后普通 item 可前进；不会与 normal scan 重复选择，也不会让
  cursor/rollover 越过未结算项目；
- X 和 Y 都存在、目标 known COMMIT 时调用一次 `learning.record(X, Y)`；
- 缺 X、缺 Y、`skipped`、`deferred`、rollback、异常和 commit unknown 均不训练；
- `page_reward` 拒绝 NaN/Inf/越界值，现有 `0..100` page score 不会被直接送入 FTRL；
- checkpoint 保存失败不改变成功的 URL execution；
- 抽样概率 `p=0` 从不前插、`p=1` 始终参加前插尝试；即使 `p=1` 且持续产生新 URL，普通 lane 也不饥饿；
- 普通 lane 顺序仍按 `get_urls.id ASC`，模型分数只决定 fast-feedback 抽样，不重排普通 backlog；
- 重启丢失 fast lane/X 后 URL 仍可执行，但该次不训练。

### 完成门

只有 learning activation RFC 已批准时，生产路径才要求真实 predict/update、known-commit 和 checkpoint 证据；目录重排本身的完成门不依赖本包。

---

## 十三、WP-08：移动 Site-AI package primitives

### 迁移

```text
package_tree.py       -> package/tree.py
package_layout.py     -> package/layout.py
lifecycle_contract.py -> package/contract.py
package_asset_lock.py -> package/asset_lock.py
package_durability.py -> package/durability.py
path_safety.py        -> package/path_safety.py
errors.py             -> 按 package/source/runtime owner 拆分
```

### 步骤

1. 先移动 value objects 和 path helpers。
2. source、workflow、runtime、authoring 直接 import 叶子模块。
3. `package/__init__.py` 仅为外部消费者提供少量稳定入口；内部禁止经 root 导入。
4. 将总错误池拆到 owner。
5. 更新 tree、asset lock、layout、contract tests 和 authoring reference。

### 完成门

`site_ai.package` 不 import source/workflow/runtime/authoring/API/learning。

---

## 十四、WP-09：移动 authoring agents、tools、MCP 和 review

### 批次 A：agent/process

```text
site_ai/agent_run.py                    -> authoring/agents/run.py
site_ai/agent_lease.py                  -> authoring/agents/lease.py
site_ai/agent_supervisor.py             -> authoring/agents/supervisor.py
site_ai/agent_claude.py                 -> authoring/agents/claude.py
site_ai/agent_codex.py                  -> authoring/agents/codex/turn.py（先整体移动）
ai/cli_runtime.py                       -> authoring/process/runtime.py
ai/authoring_lock_guard.py              -> authoring/process/lock_guard.py
site_ai/authoring_process_resources.py  -> authoring/process/resources.py
```

### 批次 B：generation

```text
agent_workflow_adapter.py -> authoring/generation/workflow_adapter.py
authoring/generation.py   -> authoring/generation/flow.py
authoring/prompts.py      -> authoring/generation/prompts.py
authoring/guide.py        -> authoring/generation/guide.py
authoring/reference.py    -> authoring/generation/reference.py
authoring/templates.py    -> authoring/generation/templates.py
authoring/validation.py   -> authoring/generation/validation.py
```

### 批次 C：tools/MCP/visibility/review

移动 `authoring_tool_*`、`tool_*`、`mcp_*`、`model_visibility`、`review_assets`、`candidate_visibility`、`knowledge_review` 到上位设计规定的目录。

### 规则

1. 每批只移动和更新 import，不同时拆 5000 行 Codex 模块。
2. spawn/`python -m` target、Codex argv、MCP module name、subprocess PYTHONPATH 同步更新。
3. 全仓搜索字符串保存的 module path、permission canary、reference path。
4. `ai/response_cache.py` 先确认消费者；若只服务 LLM，归 `authoring/agents/cache.py`。
5. readiness 只通过 authoring status facade。
6. 每批运行对应 agent/MCP/preflight/tool tests。

### 完成门

- `aichiver.ai` 不再作为生产共享目录；
- execution 不 import authoring；
- Codex/Claude/MCP entrypoint 在新路径可启动；
- visibility/credential redaction 测试未弱化。

---

## 十五、WP-10：移动 workflow state/console 并清空根目录

### 迁移

```text
workflow_state.py            -> workflow/state.py
validation_feedback_codec.py -> workflow/feedback.py
workflow/delete.py           -> workflow/delete/service.py (先完成 module-to-package 转换)
delete_intent.py             -> workflow/delete/models.py
console_service.py           -> console/service.py
```

### 步骤

1. 生成 `site_ai/*.py` 和消费者清单。
2. 先把现有 `workflow/delete.py` 整体转换为 `workflow/delete/` package（`service.py` + `__init__.py` facade），在同一原子提交中再放入 `models.py`；不能先创建与旧模块同名的目录。
3. 每个根模块必须归入 package/source/workflow/runtime/authoring/extensions/template_tree/console 或平台其他明确 owner。
4. state/feedback 移动后同步 DB model、API schema、workflow/source consumers。
5. console 先机械移动，职责拆分留独立提交。
6. 删除根目录空壳、旧 `__all__`、旧 import。
7. contract test 限制 `site_ai` 根目录只保留 `__init__.py`，并验证 `workflow.delete` 只有 package 入口。

### 完成门

`find src/aichiver/site_ai -maxdepth 1 -type f -name '*.py'` 只返回允许的 `__init__.py`。

---

## 十六、WP-11：消除已知 import cycle

### 11A：MCP broker/server

- 提取 `authoring/mcp/protocol.py`：protocol version、server info、request size、codec、dispatcher protocol。
- broker 依赖 protocol/dispatcher interface，不 import server entrypoint。
- server `main()` 可构造 broker；protocol 不 import broker。

### 11B：runtime dispatch/production

- 实现已经作为 WP-03 独立 ExecutionRuntime 的原子完成门落地，本子包不重复移动文件或再次改 worker target。
- 运行局部静态 AST gate，证明 `dispatch` 只依赖 `runtime/protocol/services.py`，不直接或函数内 import production；production 实现 protocol，不反向 import dispatch。
- 运行真实 spawn smoke：默认 `runtime/execution_entrypoint.py:dispatch_execution_envelope` 只组合 accepted execution
  factory；显式 `runtime/governance_entrypoint.py:dispatch_governance_envelope` 只组合 validation/activation factory；两个
  worker 字符串入口都没有残留旧路径。
- 若任一条件不成立，回到 WP-03 修复并重做其 completion evidence；不能恢复同时组合两个 graph 的 umbrella entrypoint。

### 11C：paths/settings

- `paths.py` 变为显式 root 的纯函数。
- settings 可以依赖 paths；paths 不回读 `get_settings()`。

### 11D：politeness

- 提取 transport-independent throttle protocol、decision、config。
- generic politeness 不动态 import PostgreSQL backend。
- composition/factory 选择实现。

### 11E：template-tree

- 按 L0 primitives（model/lex/canon/derive/embedded）→ L1 codec/plan → L2 render/residual → L3 extract/relations/induce → L4 roundtrip/tool/`__init__` facade 建立单向 DAG。
- codec/extract/induce 内部直接 import 叶子模块，禁止通过 `template_tree` root；`__init__.py` 只服务外部公开入口。
- 将 `residual_for_page` 移到高层 `template_tree/roundtrip.py`，删除 `residual.py -> extract.py` 的函数内 lazy import；induce 中剩余函数内 import 全部改为可验证的叶子/top-level import。
- 每个子步骤运行 template-tree codec、assert/extract/render/residual byte round-trip 和 induce determinism tests。

### 11F：完整 SCC gate

完整静态 AST import 图中不再有未经批准的多模块 SCC（目标为 0）；不使用新的函数内 lazy import 掩盖循环；内部 package-root import 数为 0。另行扫描字符串形式的 `importlib.import_module`/`__import__` target。11A–11E 各自有局部门，11F 最后验证全图，而不是只匹配五个旧循环名称。

### 完成门

11A–11E 的局部门和 11F 全图门全部通过，且没有用新的 lazy/dynamic import 隐藏依赖边。

---

## 十七、WP-12：拆分 runtime/source/workflow 大模块

### 12A：runtime protocol

```text
runtime/protocol/
├── operations.py
├── results.py
├── codec.py
├── contracts.py
├── failure_kinds.py
└── services.py
```

保持 envelope/result JSON 结构等价，round-trip fixtures 不变。
先把 `application.failure_payloads.normalize_error_kind` 提取到低层 `runtime/protocol/failure_kinds.py`，并在同一提交原子更新
application/runtime 消费者；不从 application 保留 re-export，消除 runtime → application 反向边。

### 12B：runtime settlement

```text
runtime/settlement/
├── errors.py
├── models.py
├── driver.py
├── process_url.py
├── periodic.py
├── activation.py
├── frontend.py
└── transactions.py
```

同一 operation 的 root session、CAS、commit/readback 顺序不能因拆文件改变。

### 12C：runtime context/frontend

- `direct_context.py` 按 factory/base/http/browser 拆；
- `direct_urls/archive/packages/controls` 进入 `runtime/context/`；
- `frontend.py` 按 models/repository/resolver/storage/service 拆。

### 12D：source

repository、candidates、releases 转同名 package。顺序：

1. models/value objects；
2. lock/files/process primitives；
3. refs/tree/pointers；
4. store facade；
5. publication/maintenance。

store 仍是唯一外部 facade；helper 不创建第二套锁或 session。把 `require_candidate_digest` 等 invariant 从 `workflow_state` 提取到 `source/contracts.py` 或 package identity primitive，先消除 source → workflow，再转同名 package。

### 12E：workflow

1. models/protocol；
2. claim/transition/observation；
3. validation/publication/cleanup；
4. 薄 `WorkflowRunner` facade 和 reconciler。

必须保持 lock 顺序、claim heartbeat、review proof、accepted ref/pointer recovery、activation failed/modify、delete fence 和 cleanup。`workflow/delete` 与 `workflow/runner` 只依赖 `AuthoringCleanup`/review-asset protocol；concrete authoring resource 和 cleanup sink 由 composition 注入，不保留 workflow → authoring/application implementation 的反向边。

### 完成门

超过 1000 行且多职责的 runtime/source/workflow 文件已拆或有书面单职责理由；全套聚焦测试通过。

---

## 十八、WP-13：拆分 authoring、Codex、preflight、visibility、template-tree

### 13A：AuthoringToolBroker

拆为 `models/stage_gate/budget/audit/lifetime/transport/broker`。`AuthoringToolBroker` 保留薄 facade，capability lifetime、audit seal、socket cleanup 异常优先级不变。

### 13B：Codex

拆为 `errors/policy/stream_budget/native_runtime/provider/home/permissions/telemetry/turn`。顺序：

1. policy/constants；
2. provider sanitization；
3. home/native runtime；
4. permissions/argv；
5. telemetry/stream budget；
6. turn orchestration。

同步把 7000 行测试按同样职责拆分。

### 13C：preflight

拆为 host/codex/mcp/database/paths/report。所有 canary 仍属于 host-owned preflight，不进入 execution startup。

### 13D：visibility

拆为 scan/python_source/credentials/codex_rollout/mcp/aggregate；保持模型可见信息和 credential scrub 边界。

### 13E：template-tree induce

拆为 repeat/alignment/build/structural/certify/shared_markup/anchors/hybrid/api。不得改变候选排序、lossless/round-trip certification 或 codec format；每步运行全部 template-tree tests。

### 完成门

大文件不再混合多个 owner；真实 provider 测试仍为 opt-in；authoring failure 不影响 execution。

---

## 十九、WP-14：重排 application、API、DB

14A、14B、14C 是三个原子工作包：application 先于 API；DB 可在 ownership contract 固定后独立推进，但必须在最终 gate 汇合。PostgreSQL 环境不可用不能迫使 application/API 回退，也不能被记作 DB 已验证。

### 14A：application

目标：

```text
application/archive/
application/execution/frontier/
application/execution/periodic/
application/execution/coordination/
application/domains/
application/learning/
application/review/
application/artifact_storage/
application/platform/
```

规则：

- application 依赖 protocol/facade，不依赖 composition；
- frontier 不 import learning model；
- learning use case 不 import worker/coordinator 内存状态；
- `ArchiveService` 不扩张为总 service；
- `application/archive/` 是独立 archive 用例域，不嵌入 `application/execution/`；learning use cases 的迁移不等于 learning activation。
- 把 `routes_captures.py`、`routes_domains.py`、`routes_overview.py`、`routes_tables.py` 中的 ORM 查询分别提取到 `application/archive/queries.py`、`application/domains/`、`application/platform/overview.py`、`application/platform/table_browser.py`；只移动已有查询/命令，保持 SQL、事务和 wire 结果等价。

### 14B：API

1. `api/runtime.py` 剩余 lifecycle 移到 `api/lifecycle.py` 或直接使用 composition lifecycle。
2. routes 进入 `api/routes/`。
3. archive/site-ai/tables 大路由变子 package。
4. dependency 只返回窄 use-case facade；capture/domain/overview/table routes 不再直接构造 ORM query。
5. readiness 分 execution、learning、governance、authoring。
6. 保持现有 URL path 和 wire；布局提交不改 API 语义。

### 14C：DB

1. `models.py` 转 `models/`；删除 `model_` 前缀。
2. `schema_status.py` 转 `schema_status/`，拆 ownership/tables/sequences/indexes/constraints/fingerprint/reset/report。
3. Alembic env、metadata、bootstrap、readiness 同一原子提交更新。
4. fresh migration 内容不因 Python 移动产生无关变化。

### 测试门

app route mounts、API deps/runtime/readiness、archive/frontier/table/site-ai routes、DB model/bootstrap/schema status、Alembic metadata、PostgreSQL schema readiness。

### 完成门

HTTP、use case、composition、persistence 四层可从路径识别；route 不创建 model/agent/worker/store。

---

## 二十、WP-15：拆 capture/replay/gates 并合并目标目录

WP-15 分为三个可独立回退的子包；capture/replay 和 gate 内部拆分不应被最后的目录合并绑定。

### 15A：Capture

- `capture/persistence.py` → models/writer/readback/graph/serialization；
- `requests_capture.py` → direct_transport/proxy_transport/response_stream/facade；
- politeness cycle 消除后再移动 backend。

### 15A（续）：Replay

- `capture_lookup.py` → models/queries/graph/selection/validation；
- `rewriter.py` → html/css/javascript/runtime；
- replay 不依赖 API。

### 15B：Execution gates 内部职责

1. 先在旧 `route_packages/` 下拆 context/models/admission/gates。
2. 运行 routing、PostgreSQL advisory gate、application import tests。
3. PostgreSQL 环境可用时，advisory gate integration 必须通过后才能把本项标为已验证；环境不可用时记录“未取得证据”，
   可以继续纯布局提交，但不能把 skip 写成通过。

### 15C：`route_packages/*` → WP-05A-created `execution_gates/` 机械合并

1. WP-05A 已创建 `execution_gates/` 与 `url_policy.py`；先验证 `route_packages` 目标文件与该 package 既有路径无冲突。
2. 等所有生产、测试、文档、Alembic、spawn target 的旧引用清单已准备后，再把内容机械并入目标 package。
3. 同一原子提交更新 imports/tests/docs/spawn targets，不保留旧路径。
4. 全仓扫描字符串引用并记录旧路径清零证据。

### 完成门

旧目录 absent；gate integration 通过或明确未取得环境证据；术语不再与 package source/router 混淆。

---

## 二十一、WP-16：Frontend feature-first

### 16A：Frontend 结构移动

### 步骤

1. 建立 `app/`、`shared/`，移动 routing/providers/theme/toast/base transport。
2. endpoint、query key、payload 类型归 archive/crawl/data/overview/review/settings/site-ai/learning feature。
3. `SiteAiWorkspace` 拆为 package list/detail、job list/review、candidate diff/files、delete action。
4. Crawl 页面分 execution/frontier/periodic 状态。
5. Overview/readiness 先按现有 API contract 保持可渲染；结构层为 execution、governance、authoring 预留独立状态区域。
6. authoring unavailable 不显示成整个 Site-AI execution unavailable。
7. 测试与 feature co-locate，保留唯一全局 setup。
8. 每批运行 Vitest；阶段结束运行 TypeScript/Vite build。

### 16B：Learning status（可选）

只有 WP-07 被批准并完成后，才接入 learning degraded/neutral/checkpoint status；该 UI 不阻塞 16A 的结构移动。

### 完成门

global API client 只保留 transport/wire；global types 不聚合所有 feature；大页面只组合；build 输出路径不变。

---

## 二十二、WP-17：Tests 镜像 production ownership

### 步骤

1. 每个 production `move/split` 提交同步更新受影响测试、字符串 module path、spawn target 和 import；WP-17 不负责修复早已失效的测试路径。
2. 先纯移动剩余测试，不改逻辑。
3. 更新 pytest 路径、文档测试名、spawn helper。
4. `spawn_test_targets.py` → `tests/helpers/process_targets.py`。
5. 超大测试按生产职责拆：
   - Codex：policy/provider/home/permissions/telemetry/turn；
   - broker：gate/budget/audit/transport/lifetime；
   - workflow：generation/validation/publication/recovery/cleanup；
   - source：refs/tree/publication/maintenance；
   - template-tree：算法阶段。
6. fixture 下沉到最近 owner 的 `conftest.py`。
7. contract tests 独立；integration 按 db/capture/runtime/site_ai 分类。
8. 增加 degradation tests：
   - authoring unavailable、execution available；
   - learning degraded、execution available；
   - governance failure 不使 health liveness 失败；
   - execution DB/gate 不确定仍 fail closed。
9. full collect 使用 `--strict-markers --import-mode=importlib`，检查重复、漏收集和 marker；若采用 package import mode，则每个测试子目录必须有明确的 `__init__.py` 规则，不能两套规则并存。

### 完成门

从测试路径即可判断 ownership，不再依赖超长 `test_site_ai_...` 前缀表达目录信息；non-integration/integration collect 无漏收集
或重复 basename，fixture ownership 与选定 import mode 唯一一致，四类 degradation tests 均通过。

---

## 二十三、WP-18：最终清理和全量验证

WP-18 必须拆成两个提交：18A 只做旧路径/文档 cleanup；18B 只运行验证并记录证据。验证阶段发现问题时回到所属工作包修复，不能在 verification 提交中混入实现改动。

### 18A：旧路径和文档清理

至少扫描：

```text
aichiver.ai
aichiver.scoring
aichiver.candidate_discovery
aichiver.route_packages
aichiver.site_ai.agent_
aichiver.site_ai.tool_
aichiver.site_ai.mcp_
aichiver.site_ai.package_tree
aichiver.site_ai.workflow_state
```

active production/test/doc 引用必须清除；历史材料必须明确标为历史。

### 18B：全量验证顺序

1. 静态：

   ```bash
   python3 -m compileall -q src tests
   git diff --check
   ```

2. collect/contract：

   ```bash
   python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib --collect-only -m 'not integration'
   python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib --collect-only -m integration
   python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib tests/contract
   ```

3. 全部非 integration：

   ```bash
   python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib -m 'not integration'
   ```

4. Frontend：

   ```bash
   npm --prefix frontend run test
   npm --prefix frontend run build
   ```

5. Integration（覆盖配置默认的 `not integration` 排除）：

   ```bash
   python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib --collect-only -m integration
   python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib -m integration
   AICHIVER_LIVE_SMOKE=1 python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib -m 'integration and live_network'
   ```

   分别记录 pass、skip（环境不可用）和 fail；没有 PostgreSQL/provider/live URL 时，skip 只能记为未取得证据，不能记为通过。
6. Fresh DB：migration、bootstrap、schema drift、readiness、owner/role。
7. Package 0 flow：route、default hooks、discovery、explicit archive、render、periodic、frontend action。
8. Learning flow：只有 WP-07 获批时才要求 neutral fallback、predict、known-commit update、checkpoint save/load、rollback/unknown 不训练。
9. Authoring flow：preflight、generation、validation rollback、human review、activation、accepted execution、provider unavailable degradation。

### 文档同步

更新 README、architecture、repository structure、current debt、script authoring/runtime、setup、security、route inventory、worker isolation/readiness/rollout。

### 最终完成证据

1. 所有强制工作包，以及本次明确获批并选择执行的可选工作包，其完成门均满足；
2. 结构性 import boundary、完整静态 AST SCC 检查和字符串 dynamic-import target 扫描通过；不建立 fully trusted package 的安全 import allowlist；
3. WP-01 为平台内部结构债务建立的临时 boundary allowlist 已清零；
4. 整个目标 import 图没有未经批准的多模块 SCC；
5. 三平面 degradation 测试通过；
6. 旧路径扫描无现行引用；
7. Python、frontend、fresh DB、可用 integration 结果已记录；
8. 未运行的生产级测试明确标为未取得证据；
9. execution log、目录文档、架构文档与最终树一致。

---

## 二十四、推荐 DAG 与提交序列

执行顺序使用硬依赖 DAG，而不是把所有工作强行串成一条链：

```text
G0 WP-00 baseline
└─ G1 WP-01 contract / canonical path map / test harness
   ├─ G2 WP-02 composition contracts
   │  └─ G3 WP-03 execution child factories + production entrypoint
   │     └─ G4 WP-04 governance/authoring lifecycle + API atomic switch
   ├─ L1 WP-05A hard-policy split -> WP-05B learning structural moves
   │  └─ L2 WP-06 minimal X/Y contract
   └─ P1 WP-08 package primitives
      └─ P2 WP-09 authoring moves (also requires G4 + L1)
         └─ P3 WP-10 workflow/delete package conversion + root cleanup

C-A WP-11A MCP cycle after P2; C-B WP-11B runtime evidence after G3.
C-C/WP-11C, C-D/WP-11D and C-E/WP-11E can start after G1.
C-F WP-11F full static AST SCC gate after C-A..E + P3.
S1 WP-12 runtime/source/workflow split after P3 + C-F; S2 WP-13 after P2 + C-A/C-E.
A1 WP-14A application after S1/S2 -> A2 WP-14B API; D1 WP-14C DB is independent after G1.
L3 WP-07 real learning activation is optional and starts only after L2 + S1 + A1.
X1 WP-15A capture/replay after C-D; X2 WP-15B gate split after L1.
X3 WP-15C mechanical merge waits for X2 + A1/A2/D1 and the old-reference barrier.
F1 WP-16A frontend structure after A2; F2 WP-16B learning status depends on optional L3.
T1 affected tests move with every production commit; WP-17 only final regroup/split.
Z1 old-path/docs cleanup -> Z2 read-only full verification.
```

推荐提交边界：

1. 冻结 baseline，随后建立 import/SCC/docs-path/test collection 护栏。
2. 提取 composition contract，再增加 operation-specific child factory 和 production entrypoint，最后原子切换 API lifecycle。
3. learning 先拆 hard/topic policy 并机械移动；FeatureVector/ProcessUrlResult contract 单独提交。真实 X/Y update/checkpoint 仅在 runtime/application owner 稳定后进入可选分支。
4. package primitives、authoring、workflow/delete module-to-package 按依赖移动；每个 move 同步受影响测试和字符串 target。
5. 五类 cycle 各自独立修复并局部验证，最后运行全图静态 AST SCC gate；runtime production entrypoint 已由 WP-03 实现，WP-11B 只验证，不重复施工；template-tree 的 roundtrip 提取仍是必要步骤。
6. runtime/source/workflow 与 authoring 大模块拆分后，application、API、DB 分三个原子包；DB 环境失败不阻塞无关文件布局，但最终证据必须单列。
7. capture/replay、gate 内部拆分、最终目录合并分开；frontend 结构与可选 learning status 分开。
8. tests 随生产路径逐包迁移，WP-17 只做最终 ownership 镜像、超大测试拆分和 fixture 下沉。
9. cleanup 只删除旧路径；verification 只收集证据，不在验证提交里顺便修实现。

## 二十五、中止、回退与恢复规则

1. **机械移动失败**：回退该 move 提交，不用 alias 临时维持两套路径。
2. **语义接线失败**：保留已通过的目录结构，回退对应 wire 提交；例如 learning 接线失败不需要移回旧目录。
3. **出现 baseline 外的新测试失败**：视为当前工作包回归，修复前不推进。
4. **DB integration 环境不可用**：可继续纯布局工作，但只标“代码/单元证据完成，生产 DB 证据待补”；最终不能把 skip 计为通过。
5. **authoring provider 不可用**：execution/governance 布局可继续；真实 LLM flow 标为未取得证据。
6. **发现产品合同冲突**：停止对应语义工作包，先更新最高权威需求；不改变合同的机械移动可继续。
7. **出现跨平面共享需求**：优先定义窄 protocol/value object，禁止直接互相 import 实现或创建新的 `common/utils` 目录。

## 二十六、优先级

1. WP-00～WP-04：先保证 execution 不被 authoring 拖累。
2. WP-05A～WP-06：完成 policy ownership、learning move 和最小 X/Y contract；WP-07 在 WP-12/14A 后作为独立可选产品分支，不阻塞 relayout。
3. WP-08～WP-11：清理 `site_ai` 根目录并消除循环。
4. WP-12～WP-15：拆分大模块和全仓 ownership。
5. WP-16～WP-18：frontend、tests、文档和最终证明。

真正降低后续维护成本的顺序是：**先定义边界，再拆生命周期和 worker entrypoint，随后做等价移动/拆分；新功能接线走独立分支。** 不应为了先获得“目录看起来整齐”的效果跳过 composition 生命周期和 import-boundary 护栏，也不应让 learning activation 阻塞纯布局。
