# 代码文件重新布局方案

> 状态：已修订的方向性方案；WP-00/WP-01 通过后可启动纯布局，learning activation 仍需独立批准  
> 基线日期：2026-08-18  
> 基线范围：当前 `/root/python_project/aichiver` dirty working tree，而不是仅以 `HEAD` 为准  
> 目标：在不改变现行产品合同和运行语义的前提下，使代码按职责、状态所有权和依赖方向组织，降低单文件规模、根目录拥挤、双向依赖和测试定位成本。  
> 逐工作包执行手册：`docs/code-file-relayout-execution-plan.md`

## 一、结论摘要

本方案建议采用**分层骨架 + 层内业务子域**的混合结构：

- 保留分层骨架，并明确最终顶层：`api / application / composition / db / capture / replay / execution_gates / learning / site_ai / storage`；
- 不把全仓改造成纵向 feature slice，也不把 HTTP、事务编排、ORM、worker 和 package authoring 混在同一 feature 目录；
- 优先清理 `src/aichiver/site_ai/` 扁平根目录。当前该目录仍有 45 个 Python 文件、约 3.4 万行，是全仓最明显的“剩余物目录”；
- 对 `site_ai` 内部按 `package / source / workflow / runtime / authoring / extensions / template_tree / console` 划分所有权；
- 对超过约 1000 行且包含多个可命名职责的模块，使用“**模块转同名 package**”方式拆分，例如 `workflow/runner.py -> workflow/runner/`。这样只保留一个规范 import 路径，不引入兼容双栈；
- `application/` 按 execution/archive/frontier/periodic、learning、storage、platform 用例子域组织；
- `api/` 仍是薄 HTTP adapter，路由统一进入 `api/routes/`，只有过大的路由再变成子 package；
- `db/models.py`、`db/schema_status.py` 等转换为同名 package，ORM 与 schema drift 检查分别聚合；
- frontend 改成 feature-first；tests 镜像生产代码目录，而不是继续将全部测试堆在 `tests/unit/` 根目录；
- 先完成当前 fresh runtime/SDK 功能重构的可复现 checkpoint，再按“机械移动 → 依赖收窄 → 明确功能接线”分提交实施。不能把当前约 6.6 万行删除的大重构、全仓搬迁和机器学习接线混成一个不可审查的 diff。

目前可以作为布局前提的决定：

1. 保留 `api / application / db / site_ai` 等顶层分层，不实施全仓纵向切片；
2. `route_packages` 内部职责拆分完成后，在独立纯机械提交中将其内容并入由 WP-05A 先建立的 `execution_gates` 目标 package；
3. production source 稳定后，在同一轮将 tests 改为镜像目录，并拆分超大测试文件；
4. 主线一运行主流程、主线二机器学习、主线三 LLM 生成与治理按“数据平面 / 学习平面 / authoring 控制平面”分开；
5. 不保留旧内部 import alias、re-export shim 或新旧目录并存；这不等于限制 fully trusted package 的可见模块。

### 1.1 “文件重排”和“新 learning 功能”的边界

本文把两类变化明确分开：

- **文件重排（relayout）**：移动文件、把一个模块拆成同名 package、提取 protocol/value object、收窄依赖、更新 import/path 和 composition wiring；在这一阶段，现有 hook 行为、模型是否被调用、事务/recovery 和 frontier 选择语义都保持不变。
- **learning activation（新功能）**：让 `discover-links` 从当前页面为每个链接生成 `FeatureVector(X)`，在 source operation
  known commit 后按概率把本次新 URL + X 前插到进程内 fast-feedback lane，让目标 URL 的 `process_url` 返回最终
  `page_reward(Y)`，再由 learning service 训练和保存 checkpoint。这会恢复旧版已有但从未完整接上生产 push/update 的
  fast-feedback 思路，并改变生产调度行为，必须作为独立的 `contract/wire` 里程碑记录，不能被“纯机械移动”掩盖。

因此，完成目录重排不再以“生产链已经训练”为必要条件；learning activation 有自己的数据契约、降级策略和测试门。

## 二、当前结构诊断

### 2.1 当前重构状态

当前工作树已处于一次大规模 fresh 重构中，主要事实包括：

- 旧 `site_ai` 大型单文件实现已大量删除；
- 已建立 `site_ai/authoring/`、`runtime/`、`source/`、`workflow/`、`extensions/`；
- 已建立 `aichiver_site_package_sdk` 实现包和永久 public facade `site_package_sdk`；
- 已接入 trusted worker、direct context、typed operation、settlement/recovery、package source/release、workflow、periodic/frontend 等新结构；
- 本次复核时 tracked diff 为 237 个文件、10631 行新增、66641 行删除；`git diff` 不统计大量未跟踪的新 runtime/SDK/tests 文件，因此该数字只表示 2026-08-18 的一个时点，不能作为完整工作树规模。阶段 0 必须同时记录 tracked diff 与 untracked 清单。

因此，布局方案必须基于当前 dirty tree，而不能回到 `HEAD` 中已经被替换的旧 runtime 设计。

### 2.2 主要结构问题

#### A. `site_ai` 根目录仍是无明确所有权的混合区

当前 `src/aichiver/site_ai/` 根目录同时包含：

- Codex/Claude agent transport；
- agent supervisor、run、lease、workflow adapter；
- authoring tool broker、MCP server/runtime/probe；
- tool catalog、SQL/apex/live-fetch/draft-file 工具；
- model-visible 数据审计；
- knowledge review；
- package tree/layout/lock/durability/contract；
- workflow state/feedback/delete intent；
- console service；
- 各类通用 error 和 path helper。

这些模块被 `authoring`、`workflow`、`source`、`runtime` 双向引用，使根目录成为事实上的共享依赖池。新增代码很难判断应放在哪里，也容易继续形成循环依赖。

#### B. 多个文件同时承载多个职责

当前主要热点包括：

| 文件 | 当前约行数 | 混合职责 |
|---|---:|---|
| `site_ai/agent_codex.py` | 5730 | 模型策略、provider 配置、credential 隔离、Codex home、native runtime、permission profile、turn 执行、resume、stream budget、telemetry |
| `site_ai/template_tree/induce.py` | 3566 | repeat 检测、LCS、结构归纳、候选构造、认证、shared-markup、anchor、hybrid refinement |
| `site_ai/workflow/runner.py` | 3362 | workflow 类型、生成、验证、发布、恢复、清理、claim heartbeat、reconciler |
| `site_ai/authoring_tool_broker.py` | 2608 | stage gate、预算、audit、capability lifecycle、socket transport、broker orchestration |
| `site_ai/source/repository.py` | 2607 | Git 仓库初始化、锁、ref、tree、publication、maintenance、bounded subprocess |
| `site_ai/preflight.py` | 2266 | provider、cgroup、filesystem/process canary、Codex permission、MCP、DB、Git、summary |
| `site_ai/model_visibility.py` | 2046 | 通用值扫描、Python AST、credential redaction、Codex rollout/MCP projection、统计聚合 |
| `db/schema_status.py` | 1934 | schema status、reset、owner、table/column、sequence、index、FK/check、fingerprint |
| `ai/cli_runtime.py` | 1786 | process tree、Codex/Claude argv、env、telemetry、guardian、settlement cleanup |
| `site_ai/workflow/store.py` | 1723 | state transition、claim CAS、readback、locking、activation、cleanup settlement |

行数本身不是唯一问题。真正的问题是这些文件存在多个可以独立命名、独立测试、依赖方向不同的职责。

#### C. 测试目录无法反映生产结构

`tests/unit/` 当前包含约 200 个扁平文件，许多文件超过 1000 行，最大文件超过 7000 行。文件名依赖长前缀表达归属，例如：

- `test_site_ai_agent_codex.py`
- `test_site_ai_authoring_tool_broker.py`
- `test_site_ai_workflow_runner.py`

当生产模块拆分后，继续保留扁平测试会使定位、选择运行、ownership 和 review 都变差。

#### D. 已存在可消除的 import cycle

当前静态 import 图至少存在以下强连通分量：

1. `authoring_tool_broker <-> mcp_server`；
2. `runtime.dispatch <-> runtime.production`；
3. `paths <-> settings`；
4. `capture.global_politeness <-> capture.politeness`；
5. `template_tree` 多模块通过 package root re-export 形成环。

布局重构应同时建立明确的 contract/model 层来消除这些环，而不是只移动路径。

## 三、布局原则

### 3.1 以状态所有权而不是调用顺序划分文件

一个目录或模块应回答：“谁拥有这份状态和不变量？”而不是“主流程下一步会调用谁？”

示例：

- frontier selection/cursor/recovery 属于 frontier 状态机；
- periodic reservation/schedule token/settlement 属于 periodic 状态机；
- workflow claim/review/publication/activation 属于 workflow 状态机；
- Git accepted ref、candidate seal、runtime release pointer 属于 source 状态；
- operation envelope/codec/worker process 属于 runtime protocol；
- prompt、agent transport、MCP/tool、model-visible audit 属于 authoring。

### 3.2 保持平台主流程薄

- `api` 只做 HTTP 参数、依赖、调用、错误映射和响应编码；
- `application` 只做跨基础设施/领域的用例编排；
- `runtime` 只做 trusted operation 生命周期、context、dispatch、settlement/recovery；
- package 站点业务继续通过 public `site_package_sdk` 获得最大自由度；
- 不将 package 业务重新收回平台主流程。

### 3.3 一个规范入口，不做兼容双栈

本项目是 fresh baseline。文件迁移时：

- 原路径和新路径不同时存在；
- 不建立旧路径 re-export；
- 同一提交中更新全部生产 import、测试、文档和命令入口；
- 可以把 `foo.py` 转成 `foo/` package，因为规范 import `...foo` 仍只有一个，不属于双入口；
- package `__init__.py` 只定义该 package 的公开入口，内部模块必须直接 import 叶子模块，不能通过 `__init__` 绕回去。

### 3.4 禁止无所有权命名

原则上不新增：

- `utils.py`
- `helpers.py`
- `common.py`
- `misc.py`
- `manager.py`（除非管理对象非常明确）

文件名应表达业务职责，例如 `pointers.py`、`claims.py`、`settlement.py`、`credentials.py`、`visibility.py`。

### 3.5 文件规模是告警，不是硬切割线

建议目标：

- 普通叶子模块：约 150–500 行；
- 凝聚的协议、算法或状态机模块：可为 500–1000 行；
- 超过 1000 行：需要拆分或在 code review 中说明为何仍是单一职责；
- 不按固定行数把一个事务状态机平均切成若干文件；
- private helper 只有在形成独立概念和测试面时才迁出。

## 四、目标顶层结构

```text
src/
├── aichiver/
│   ├── api/                     # HTTP adapter 与 Web lifecycle
│   ├── application/             # 平台用例和跨域编排
│   ├── composition/             # execution / learning / authoring 独立组合根
│   ├── db/                      # ORM、session、bootstrap、schema verification
│   ├── capture/                 # 网络抓取与 capture persistence
│   ├── replay/                  # capture graph lookup 与 replay
│   ├── execution_gates/         # 最终名称：global/package gate 与 route admission
│   ├── learning/                # 机器学习、主题评分、反馈、checkpoint
│   ├── site_ai/                 # package contract、source/workflow/runtime/authoring
│   ├── storage/                 # Artifact backend
│   ├── search/                  # metadata search
│   ├── parsing/                 # 通用 HTML/link parsing
│   ├── scheduler/               # 通用 URL/domain identity primitives
│   └── ...                      # 少量真正跨域的 identity/time/config 入口
├── aichiver_site_package_sdk/ # SDK 实现
└── site_package_sdk/             # package-facing 永久 public facade
```

顶层不新增笼统的 `core/`、`common/` 或 `domain/`。当前 `request_identity.py`、`url_identity.py`、`capture_identity.py`、`artifact_identity.py` 等被多域直接使用，第一轮保持稳定，避免为目录整齐制造无价值搬迁。`route_packages` 在内部职责拆分完成前仍可作为过渡路径，WP-05A 先创建 `execution_gates/` 并建立 hard URL policy，最终树只保留一个合并后的 `execution_gates` owner。现有 `ai/`、`scoring/` 和 `candidate_discovery/` 不继续作为并列共享池：模型专属能力归入 `learning/`，hard URL policy 归 `execution_gates`，通用 parsing/extract primitive 归低层 owner，LLM process/agent 能力归入 `site_ai/authoring/`。

### 4.1 三条主线当前是否已经拆开

结论是：**主线一已基本形成独立运行链；主线二只有算法、字段和审核骨架，尚未真正接回生产执行；主线三已开始分目录，但 authoring 控制面仍与在线 runtime 组合在一起。**

| 主线 | 当前主要代码 | 当前拆分程度 | 主要问题 |
|---|---|---|---|
| 主线一：URL 主流程与默认 hooks | `application/frontier.py`、`crawl_pool.py`、`crawl_plans.py`、`site_ai/runtime/`、`aichiver_site_package_sdk/`、`capture/` | 较高 | `application` 直接引用 Site-AI extension/operation 细节；在线 runtime composition 同时构造 authoring generator/workflow；默认 hook 中 learning 仍是假入口 |
| 主线二：机器学习 | `ai/online_model.py`、`ai/calibration.py`、`candidate_discovery/`、`scoring/`、`application/topic_*` | 较低 | `learning_or_metrics_hook` 是 no-op；生产代码没有调用 `predict_reward` 或 `MODEL.update`；CLI 只调用 `save_model()`；特征、模型、topic use case 和 URL admission policy 分散在四个目录 |
| 主线三：LLM 生成脚本 | `site_ai/authoring/`、根目录 `agent_*`/`tool_*`/`mcp_*`、`workflow/`、`source/` | 中等 | `site_ai` 根目录仍是共享池；`runtime/composition.py` 同时创建 agent generator、workflow runner/reconciler、source store 和 execution runtime；API readiness 因 authoring/reconciler 故障影响在线执行可用性 |

当前主线二最需要注意：它不是“已经拆开但入口不明显”，而是**当前功能链没有闭合**。`UrlCandidate` 和 `get_url_states` 已有 `score/topic_score/uncertainty`，`DirectUrls` 也能保存和 CAS 更新这些字段，但默认 discovery 只提交 `0/0/100`，在线 FTRL 模型没有生产预测或训练调用。因此文件布局不能把“存在模型文件”误写成“机器学习已经工作”。

### 4.2 目标是三个平面，而不是三套重复系统

```text
                         composition roots
             ┌────────────────┼─────────────────┐
             v                v                 v
      execution/data      learning          authoring/governance
          plane             plane                 plane
             │                │                     │
 coordinator/select          model              LLM agents/tools
 package worker/hooks  <-> typed learning port   candidate/review
 capture/replay/store         │               source/release/activate
             │                │                     │
             └──── immutable facts/contracts ──────┘
```

三条主线各有独立生命周期和 readiness：

- **执行数据平面**负责“选择一个 URL、运行当前 accepted package、提交或恢复事务结果”；它必须能在没有 LLM provider、没有 authoring worker、模型 checkpoint 丢失时继续工作。
- **学习平面**负责“特征、预测、候选评估、反馈、校准、模型 checkpoint、人工标签与 term mining”；它可以降级为确定性/中性策略，但不能接管 frontier 选择顺序。
- **Authoring/Governance 控制平面**负责“LLM 生成、candidate、validation、人工审核、accepted source、release 和 activation”；它不可用时，只阻止新生成/修改，已经 accepted 的 package 仍可 process/render/periodic/frontend。

### 4.3 主线一：最薄、最稳定的数据平面

主线一最终由以下所有权组成：

```text
application/execution/          # frontier、periodic、coordination 用例编排
application/archive/            # archive/capture/replay interpretation 用例
site_ai/runtime/                # worker、operation protocol、context、settlement/recovery
aichiver_site_package_sdk/   # package-facing typed contract、默认 pipeline/hooks
capture/ replay/ storage/       # 抓取、显式保存和读取
execution_gates/                # global/package gate、route admission
```

主流程固定保持：

```text
coordinator 按 get_urls.id 选择
→ trusted worker pin accepted release
→ route(ctx, url).process_url(ctx, request)
→ 默认 pipeline 或 package 自定义实现
→ ProcessUrlResult(outcome, page_reward=Y?)
→ operation-specific commit/rollback/readback
→ coordinator 推进安全前缀
```

`ProcessUrlResult` 仍然只有三个控制状态：`completed`、`skipped`、`deferred`。learning activation 只在这个固定结果上增加一个
可选的 `page_reward`（Y，有限 `float`，范围 `0..1`）；不增加自由形状 dict，也不把 DOM、capture、发现列表或 hook state
塞进返回值。主流程用 `outcome` 做提交/回滚，用 `page_reward` 给训练使用。

默认 hooks 仍归 public SDK/default pipeline 所有，保持外部可替换的稳定 ID：

```text
build-request
fetch-url
response-postprocess
decode-parse
discover-links
archive-response
learning-metrics
```

其中 `discover-links` 继续是用户已经确认的公开 hook：它接收 `ctx`，以 response final URL 和有效 `<base>` 解析相对 URL，并负责调用 `ctx.urls.submit_many`。为了让内部职责可读，它的实现内部可组合：

```text
extract + resolve + canonicalize
→ FeatureVector(X)
→ ctx.urls.submit_many(UrlCandidate(url=..., feature_vector=X))
```

这些内部步骤不必全部变成公开 hook，避免让普通 package 为了替换 discovery 被迫理解过细阶段。高级 package 仍可直接 replace `discover-links` 或整个 `process_url`。

### 4.4 主线二：独立 `learning/`，只通过窄接口接入主流程

目标结构：

```text
src/aichiver/learning/
├── discovery/
│   ├── features.py            # 从当前页面构造有界 FeatureVector(X)
│   ├── policy.py
│   └── admission.py
├── topic/
│   ├── profile.py
│   ├── lexical_features.py        # 只组合低层 extract lexical primitives
│   ├── page_scorer.py
│   ├── term_mining.py
│   └── active_learning.py
├── model/
│   ├── ftrl.py
│   ├── calibration.py
│   ├── checkpoint.py
│   └── repository.py
├── feedback/
│   └── rewards.py
└── service.py                  # predict/sample 与 committed record(X, Y)

src/aichiver/application/learning/
├── review.py
├── term_mining.py
└── labels.py
```

迁移原则：

- `ai/online_model.py`、`ai/calibration.py` 移入 `learning/model/`；
- `candidate_discovery/features.py` 移入 `learning/discovery/`；
- 模型专属的 `scoring/scale.py`、`topic_profile.py`、`topic_page_scorer.py`、`term_mining.py` 移入 `learning/topic/` 或 `learning/feedback/`；
- 被 parsing/extract 复用的通用 `scoring/link_context.py`、`scoring/lexical.py` 与 `scoring/unicode_scripts.py` 不移入 learning，分别归入低层 `parsing/primitives/` 与 `extract/primitives/`，避免形成 `parsing/extract -> learning` 的反向依赖；
- `application/topic_active_learning.py`、`topic_review.py`、`topic_term_mining.py` 归入 `application/learning/`；
- 确定性的 URL 安全校验仍属主线一；主题阈值、概率准入、ML scale 和 fast-feedback 抽样概率属学习策略。当前混合两类字段的 `url-filter-policy.json` 必须先拆成 `execution_gates/url_policy.py` + `config/url-safety-policy.json` 与 `learning/discovery/policy.py` + `config/topic-learning-policy.json`，再分别移动；不能把整体搬迁伪装成纯文件搬迁。前者拥有 scheme/token/length/trap/repeated-path/page safety limit，后者拥有 admit threshold/floor、probabilistic quota、asset penalty、ML scale 和 `fast_feedback_probability`。

learning activation 的公开 SDK 只增加两个值；fast-feedback queue item 属 runtime 私有实现：

```python
@dataclass(frozen=True, slots=True)
class FeatureVector:
    indices: tuple[int, ...]        # 严格递增、去重的 FTRL 哈希索引

@dataclass(frozen=True, slots=True)
class ProcessUrlResult:
    outcome: Literal["completed", "skipped", "deferred"]
    page_reward: float | None = None  # Y，finite 0.0..1.0，仅 completed 可返回
    reason_code: str | None = None
    retry_after_seconds: int | None = None
```

`FeatureVector.indices` 必须是 exact `int`，拒绝 `bool`，满足 `0 <= index < HASH_DIM`，并限制单 URL 索引数和单 worker
结果总字节数。feature schema 已由同一部署的 SDK/model checkpoint 全局固定，不在每个易失 X 中重复。发现链接时从当前 DOM
立即构造 X，作为每个 `UrlCandidate` 的可选字段
调用现有 `submit_many(candidates)`。原始 DOM 不进入 URL 数据库、调度队列或 worker 返回值。

权威的 `inserted/existing/duplicate/rejected` 结果由 host `DirectUrls` 产生，不能让 package 填写。因此公开
`ProcessUrlResult` **不含** discovered/submitted URLs。`DirectUrls` 私下收集本次 `inserted` 的 `(url_id, X)`，dispatcher
在 COMMIT 前完成有界编码校验，只有 COMMIT 已知成功才通过 runtime-private worker result 返回 parent。existing/duplicate
不覆盖 X；rollback、deferred、commit unknown 或 result 丢失都不发布 fast-feedback item。

parent learning service 对这些新项目做预测和概率抽样；抽中的项目以“URL + X”作为一个有界 fast-feedback queue item，
前插到普通 ID FIFO 之前。X 就在队列项内，不再另建 pending feature store。fast lane 仍须经过
相同 hard gate，并注册到同一 coordinator 的 queued/in-flight/settlement barrier，防止与普通扫描重复执行；普通 lane 和
durable cursor 仍按 `get_urls.id ASC`。`url_id + X` 从 fast queue 一起转入 selection，并保留到 settlement。为避免持续发现
使普通 backlog 饥饿，默认每连续 8 个 fast selection 后，只要普通 queue 非空就先选择一个普通 item；burst counter 只在
内存，不增加持久事实。队列满、进程重启或项目未抽中只会丢失 X/快速训练机会，URL 仍留在数据库并由普通 sweep 执行。

目标 URL 被 fast lane 调度后，`process_url` 返回最终训练分数 `page_reward=Y`。默认页面 pipeline 可先用现有
`score_topic_page` 与 `shaped_training_reward` 把 `0..100` topic score 转成 `0..1` reward；parent 不把 `0..100` 分数直接
喂给会 clamp 的 FTRL。X 和 Y 来自两个不同步骤，不要求同一个模型。只有 `outcome == "completed"`、目标事务已知 COMMIT、
X/Y 都有效时，execution 才调用 composition 注入的 `learning.record(X, Y)`；模型加载、`MODEL.update`、calibration 和保存
节奏全部由 learning service 内部负责。其他 outcome、异常、rollback、commit unknown 或缺 X/Y 都不训练。learning 或
checkpoint 故障只标记 degraded，不回滚成功的 URL execution。

checkpoint 沿用现有真实语义：模型文件先通过临时文件 + replace 原子保存，calibration 文件随后独立原子保存并以 model
digest/update count 绑定；若进程在两次替换之间退出，加载时保留有效模型并重置不匹配的 calibration。它不是 bundle-level
原子事务，也不是训练事件日志。

### 4.5 主线三：LLM authoring 与在线 execution 分离

主线三内部再分两层：

```text
site_ai/authoring/              # provider、agent、prompt、MCP/tools、visibility、preflight
site_ai/workflow/               # job/review/validation/publication/activation/delete 状态机
site_ai/source/                 # candidate、accepted Git、immutable runtime release
```

`workflow` 只依赖一个 `PackageGenerator` protocol；`AgentWorkflowGenerator` 是 authoring-enabled composition 注入的实现。在线 execution runtime 不 import agent、prompt、MCP、Codex/Claude、model visibility 或 authoring tool broker。

当前单一 `ProductionSiteAiRuntime` 应拆成四个可独立启动和报告状态的 runtime slot：

```text
ExecutionRuntime
  worker / operation services / package registry / render / frontend

LearningRuntime
  默认 DisabledLearningRuntime；获批后替换为 model / sampling / feedback / checkpoint

GovernanceRuntime
  source / candidate / workflow store / validation / activation / delete

AuthoringRuntime
  provider / agents / tool broker / MCP / generation adapter / preflight
```

推荐组合根：

```text
composition/execution.py
composition/learning.py
composition/governance.py
composition/authoring.py
composition/api.py
composition/coordinator.py
```

本机开发可以在同一进程组合四个 runtime slot，但 lifecycle、错误状态和依赖必须独立。强制主线使用不 import 模型、
不 predict/update 的 `DisabledLearningRuntime`；WP-07 获批后只替换这一 slot。生产 API 启动不应因为 Codex 配置、authoring
cgroup、MCP probe 或一次 workflow reconciliation 失败而使 package render/frontier 查询全部 unavailable。更长期可把
authoring reconciler 运行在独立服务进程；目录和 protocol 先支持这一点，不要求本轮立即改变部署拓扑。

主线三可以共用主线一的能力，但只能走明确接口：

- 从 capture/replay 读取样本和证据；
- 使用 public SDK、authoring guide/reference/templates 理解 package contract；
- 通过 validation operation 执行 `prepare -> trial -> rollback`；
- 通过 source/release 接受并激活 immutable tree；
- 通过 authoring tools 查询 URL、capture、Artifact 和 topic metadata。

它不能依赖 coordinator 的进程内 frontier queue、learning model object、FastAPI request 或在线 worker 的 private context 实现。生成出来的 package 默认从 `site_package_sdk` facade 使用稳定 contract；由于 package 是 fully trusted application，产品合同仍允许它 import 内部 `aichiver`、`aichiver_site_package_sdk` 和第三方库，本方案不把 import allowlist 当作安全边界。需要学习数据时只构造 `FeatureVector(X)` 或返回 `ProcessUrlResult.page_reward(Y)`，不直接持有平台模型对象。

### 4.6 三条主线允许共用的耦合

| 边界 | 允许共用 | 禁止耦合 |
|---|---|---|
| 主线一 ↔ 主线二 | `FeatureVector`、runtime-private fast-feedback item、`ProcessUrlResult.page_reward`、现有 URL score 字段和 capture/label facts | execution import FTRL 实现；模型重排普通 ID lane；worker 直接更新全局模型 |
| 主线一 ↔ 主线三 | public SDK、package tree contract、immutable release snapshot、typed operation/validation interface、capture/replay read service | execution runtime import agent/provider/MCP；authoring 故障阻断 accepted package 执行 |
| 主线二 ↔ 主线三 | authoring tools 只读查询 topic score/uncertainty/label evidence；生成代码可使用 SDK 的 X/Y 类型 | LLM generator 直接持有或修改模型对象；learning 模块 import workflow/agent；模型输出自动绕过人工审核激活代码 |
| 三者共同 | canonical URL、ProjectSecond、CaptureRef、integer limits、DB schema facts、settings 的窄 typed view | 新建 `common.py`/`utils.py` 共享池；跨域直接访问对方 private module |

“共用”不等于把类型都搬进 `common/`。类型继续放在其事实所有者附近，由上层通过窄 facade/protocol 引用。

### 4.7 可用性和后续维护原则

- execution 是核心可用性边界：数据库/gate/release 不确定时 fail closed。
- learning 是可降级能力：checkpoint 缺失或不兼容时按现有设计重置为零模型，使用确定性/中性候选策略并暴露 degraded 状态，不停止 accepted package。
- authoring 是可选控制面：provider 不可用时返回明确的 generation unavailable，读取 package、render、frontier、archive 等仍可用。
- 四个 runtime slot 分别有 `status_snapshot()`，API `/health` 只报告，不把可选平面故障误当成进程 liveness 失败。
- settings 应提供 `ExecutionSettings`、`LearningSettings`、`AuthoringSettings` typed view；不要让任一模块读取整个 Settings 后逐渐依赖所有配置。
- 每条主线分别有 unit/integration test 目录，另设少量 cross-plane contract tests；跨平面测试验证接口和降级，不复制各自内部测试。
- 新功能先选择 owner，再决定接口；只有两个 owner 都需要且语义稳定的类型才进入共享 contract。

## 五、`site_ai` 目标结构

```text
src/aichiver/site_ai/
├── package/                     # package 文件树、布局、contract、资产锁和耐久原语
│   ├── tree.py
│   ├── layout.py
│   ├── contract.py
│   ├── asset_lock.py
│   ├── durability.py
│   ├── path_safety.py
│   └── errors.py
├── source/                      # package source truth 与物化
│   ├── repository/
│   │   ├── models.py
│   │   ├── lock.py
│   │   ├── refs.py
│   │   ├── trees.py
│   │   ├── publication.py
│   │   ├── maintenance.py
│   │   ├── process.py
│   │   └── store.py
│   ├── candidates/
│   │   ├── models.py
│   │   ├── locking.py
│   │   ├── files.py
│   │   └── store.py
│   └── releases/
│       ├── models.py
│       ├── materialize.py
│       ├── pointers.py
│       ├── files.py
│       └── store.py
├── workflow/                    # job/review/publication/activation/delete 状态机
│   ├── state.py
│   ├── feedback.py
│   ├── review.py
│   ├── store/
│   │   ├── models.py
│   │   ├── claims.py
│   │   ├── transitions.py
│   │   ├── observations.py
│   │   └── store.py
│   ├── runner/
│   │   ├── models.py
│   │   ├── generation.py
│   │   ├── validation.py
│   │   ├── publication.py
│   │   ├── cleanup.py
│   │   ├── claims.py
│   │   ├── reconciler.py
│   │   └── runner.py
│   └── delete/
│       ├── models.py
│       ├── assets.py
│       ├── store.py
│       ├── coordinator.py
│       └── service.py
├── runtime/                     # trusted operation 执行；组合根位于 aichiver/composition/
│   ├── worker.py
│   ├── dispatch.py
│   ├── execution_entrypoint.py
│   ├── governance_entrypoint.py
│   ├── production.py            # accepted/current execution graph
│   ├── governance.py            # validation/activation publication graph
│   ├── operation_graph.py       # shared operation-local direct graph builder
│   ├── recovery.py
│   ├── package_registry.py
│   ├── render.py
│   ├── protocol/
│   │   ├── operations.py
│   │   ├── codec.py
│   │   ├── results.py
│   │   ├── contracts.py
│   │   ├── failure_kinds.py
│   │   └── services.py
│   ├── context/
│   │   ├── factory.py
│   │   ├── base.py
│   │   ├── http.py
│   │   ├── browser.py
│   │   ├── urls.py
│   │   ├── archive.py
│   │   ├── packages.py
│   │   └── controls.py
│   ├── settlement/
│   │   ├── models.py
│   │   ├── driver.py
│   │   ├── process_url.py
│   │   ├── periodic.py
│   │   ├── activation.py
│   │   ├── frontend.py
│   │   └── transactions.py
│   └── frontend/
│       ├── models.py
│       ├── repository.py
│       ├── resolver.py
│       ├── storage.py
│       └── service.py
├── extensions/                  # package 语义扩展，不属于 worker/codec 内核
│   ├── frontier.py
│   ├── periodic.py
│   ├── frontend.py
│   └── blacklist.py
├── authoring/                   # LLM 生成、agent、tools、MCP、审核材料
│   ├── generation/
│   │   ├── flow.py
│   │   ├── workflow_adapter.py
│   │   ├── prompts.py
│   │   ├── guide.py
│   │   ├── reference.py
│   │   ├── templates.py
│   │   └── validation.py
│   ├── agents/
│   │   ├── models.py
│   │   ├── run.py
│   │   ├── lease.py
│   │   ├── failures.py
│   │   ├── supervisor.py
│   │   ├── session_driver.py
│   │   ├── claude.py
│   │   └── codex/
│   │       ├── policy.py
│   │       ├── stream_budget.py
│   │       ├── native_runtime.py
│   │       ├── provider.py
│   │       ├── home.py
│   │       ├── permissions.py
│   │       ├── telemetry.py
│   │       └── turn.py
│   ├── process/
│   │   ├── resources.py
│   │   ├── tree.py
│   │   ├── environment.py
│   │   └── lock_guard.py
│   ├── tools/
│   │   ├── catalog.py
│   │   ├── contracts.py
│   │   ├── facade.py
│   │   ├── codec.py
│   │   ├── draft_files.py
│   │   ├── evidence.py
│   │   ├── live_fetch.py
│   │   ├── queries_apex.py
│   │   ├── queries_sql.py
│   │   └── broker/
│   │       ├── models.py
│   │       ├── stage_gate.py
│   │       ├── budget.py
│   │       ├── audit.py
│   │       ├── lifetime.py
│   │       ├── transport.py
│   │       └── broker.py
│   ├── mcp/
│   │   ├── protocol.py
│   │   ├── runtime.py
│   │   ├── meta.py
│   │   ├── server.py
│   │   └── probe.py
│   ├── visibility/
│   │   ├── models.py
│   │   ├── scan.py
│   │   ├── python_source.py
│   │   ├── credentials.py
│   │   ├── codex_rollout.py
│   │   ├── mcp.py
│   │   └── aggregate.py
│   ├── review/
│   │   ├── assets.py
│   │   ├── candidate_visibility.py
│   │   ├── knowledge.py
│   │   └── snapshots.py
│   ├── preflight/
│   │   ├── models.py
│   │   ├── host.py
│   │   ├── codex.py
│   │   ├── mcp.py
│   │   ├── database.py
│   │   ├── paths.py
│   │   └── report.py
│   └── audit.py
├── template_tree/               # 模板树算法；继续保持独立算法子域
│   ├── roundtrip.py             # extract/render/residual 的高层编排
│   ├── induce/
│   │   ├── models.py
│   │   ├── repeat.py
│   │   ├── alignment.py
│   │   ├── build.py
│   │   ├── structural.py
│   │   ├── certify.py
│   │   ├── shared_markup.py
│   │   ├── anchors.py
│   │   ├── hybrid.py
│   │   └── api.py
│   └── ...                      # codec/extract/plan/render 等现有模块
└── console/
    ├── service.py
    ├── queries.py
    └── payloads.py
```

这是一棵 ownership tree，不要求一次性创建所有文件。只有当现有代码确实存在对应职责时才建文件；不能先创建空目录和占位模块。

## 六、`site_ai` 根目录迁移映射

### 6.1 Package 基础原语

| 当前路径 | 目标路径 |
|---|---|
| `site_ai/package_tree.py` | `site_ai/package/tree.py` |
| `site_ai/package_layout.py` | `site_ai/package/layout.py` |
| `site_ai/lifecycle_contract.py` | `site_ai/package/contract.py` |
| `site_ai/package_asset_lock.py` | `site_ai/package/asset_lock.py` |
| `site_ai/package_durability.py` | `site_ai/package/durability.py` |
| `site_ai/path_safety.py` | `site_ai/package/path_safety.py` |
| `site_ai/errors.py` | 按所有权拆入 `package/errors.py`、`runtime/errors.py`、`source/errors.py`，不再保留总错误池 |

### 6.2 Authoring agent 与生成流程

| 当前路径 | 目标路径 |
|---|---|
| `site_ai/agent_run.py` | `site_ai/authoring/agents/run.py` |
| `site_ai/agent_lease.py` | `site_ai/authoring/agents/lease.py` |
| `site_ai/agent_supervisor.py` | `site_ai/authoring/agents/supervisor.py` |
| `site_ai/agent_claude.py` | `site_ai/authoring/agents/claude.py` |
| `site_ai/agent_codex.py` | `site_ai/authoring/agents/codex/`，按第七节拆分 |
| `site_ai/agent_run_config.py` | 配置项并入 `authoring/agents/run.py` 或 `authoring/process/resources.py`，不保留只有常量的模糊文件 |
| `site_ai/agent_workflow_adapter.py` | `site_ai/authoring/generation/workflow_adapter.py` |
| `site_ai/authoring/generation.py` | `site_ai/authoring/generation/flow.py` |
| `site_ai/authoring/prompts.py` | `site_ai/authoring/generation/prompts.py` |
| `site_ai/authoring/guide.py` | `site_ai/authoring/generation/guide.py` |
| `site_ai/authoring/reference.py` | `site_ai/authoring/generation/reference.py` |
| `site_ai/authoring/templates.py` | `site_ai/authoring/generation/templates.py` |
| `site_ai/authoring/validation.py` | `site_ai/authoring/generation/validation.py` |

### 6.3 Authoring tools、MCP 与 visibility

| 当前路径 | 目标路径 |
|---|---|
| `site_ai/authoring_tool_contract.py` | `site_ai/authoring/tools/contracts.py` |
| `site_ai/authoring_tool_broker.py` | `site_ai/authoring/tools/broker/` |
| `site_ai/authoring_audit_contract.py` | `site_ai/authoring/audit.py` |
| `site_ai/authoring_process_resources.py` | `site_ai/authoring/process/resources.py` |
| `site_ai/tool_catalog.py` | `site_ai/authoring/tools/catalog.py` |
| `site_ai/tools.py` | `site_ai/authoring/tools/facade.py` |
| `site_ai/tool_codec.py` | `site_ai/authoring/tools/codec.py` |
| `site_ai/tool_draft_files.py` | `site_ai/authoring/tools/draft_files.py` |
| `site_ai/tool_evidence.py` | `site_ai/authoring/tools/evidence.py` |
| `site_ai/tool_live_fetch.py` | `site_ai/authoring/tools/live_fetch.py` |
| `site_ai/tool_queries_apex.py` | `site_ai/authoring/tools/queries_apex.py` |
| `site_ai/tool_queries_sql.py` | `site_ai/authoring/tools/queries_sql.py` |
| `site_ai/tool_queries_support.py` | 将校验函数移入对应 query 模块或明确命名为 `query_validation.py` |
| `site_ai/codex_tool_guard.py` | `site_ai/authoring/agents/codex/permissions.py` |
| `site_ai/mcp_meta.py` | `site_ai/authoring/mcp/meta.py` |
| `site_ai/mcp_runtime.py` | `site_ai/authoring/mcp/runtime.py` |
| `site_ai/mcp_server.py` | `site_ai/authoring/mcp/server.py` |
| `site_ai/mcp_stdio_probe.py` | `site_ai/authoring/mcp/probe.py` |
| `site_ai/model_visibility.py` | `site_ai/authoring/visibility/` |
| `site_ai/candidate_visibility.py` | `site_ai/authoring/review/candidate_visibility.py` |
| `site_ai/review_assets.py` | `site_ai/authoring/review/assets.py` |
| `site_ai/knowledge_review.py` | `site_ai/authoring/review/knowledge.py` 与 `snapshots.py` |
| `site_ai/live_fetch_headers.py` | 与 live-fetch contract 同放 `authoring/tools/live_fetch_contract.py` |
| `site_ai/live_fetch_provenance.py` | `authoring/tools/live_fetch_provenance.py` |
| `site_ai/discovery.py` | 若仅服务 authoring live-fetch，移入 `authoring/tools/discovery.py`；若成为通用 runtime 能力，再移至通用 parsing 子域 |

### 6.4 Workflow 与 Console

| 当前路径 | 目标路径 |
|---|---|
| `site_ai/workflow_state.py` | `site_ai/workflow/state.py` |
| `site_ai/validation_feedback_codec.py` | `site_ai/workflow/feedback.py` |
| `site_ai/workflow/delete.py` | 原子转换为 `site_ai/workflow/delete/service.py`，同时建立 package facade |
| `site_ai/delete_intent.py` | `site_ai/workflow/delete/models.py` |
| `site_ai/console_service.py` | `site_ai/console/service.py`，查询和 payload 再按需要拆分 |

完成本阶段后，`site_ai/` 根目录原则上只保留 `__init__.py` 和各明确子 package，不再放业务实现文件。

## 七、大文件拆分方案

### 7.1 `agent_codex.py`

拆成 `site_ai/authoring/agents/codex/`：

| 子模块 | 所有职责 |
|---|---|
| `errors.py` | `CodexAgentTurnError` 与 transport-specific error |
| `policy.py` | model/effort capability matrix、timeout、resume policy、环境配置解析 |
| `stream_budget.py` | watchdog、usage accounting、progress timeout、budget snapshot |
| `native_runtime.py` | native helper 发现、ELF/hash 校验、匿名 runtime 物化与清理 |
| `provider.py` | provider config allowlist、URL/header/env sanitization、credential 复制和 redaction |
| `home.py` | isolated Codex home marker、ownership、stale scrub、session directory lifecycle |
| `permissions.py` | permission profile、tool guard、MCP/app/skill flags、argv capability descriptor |
| `telemetry.py` | session store/rollout 读取、attempt metrics、stderr diagnostics、usage aggregation |
| `turn.py` | `codex_agent_turn` 主流程、fresh/resume attempt、protocol recovery 和最终 result |

约束：

- `turn.py` 只组合上述组件，不再实现 provider/home/telemetry 的底层细节；
- `policy.py`、`provider.py`、`home.py` 不反向 import `turn.py`；
- 对外入口由 `codex/__init__.py` 暴露，但内部代码直接 import 叶子模块；
- 原测试按相同子域拆分，不再保留一个 7000 行的测试文件。

### 7.2 `authoring_tool_broker.py`

拆成 `authoring/tools/broker/`：

- `models.py`：capability、stage tool、closure tree 等数据类型；
- `stage_gate.py`：authoring stage admission、closure gate、transition invariant；
- `budget.py`：stage budget 和 metered admission；
- `audit.py`：usage ledger、event sampling、seal validation；
- `lifetime.py`：capability lifetime、deferred cleanup；
- `transport.py`：Unix socket、bounded JSON line、identity/path 验证；
- `broker.py`：`AuthoringToolBroker` 组合和 dispatch。

`mcp_server` 与 broker 的共享协议、request limit 和 `handle_request` contract 移到 `authoring/mcp/protocol.py`，从而消除二者循环。

### 7.3 `workflow/runner.py`

保持 `WorkflowRunner` 是唯一用例 facade，但把实现委托给按状态阶段命名的组件：

- `models.py`：error、enum、request/result、protocol；
- `generation.py`：target selection、generation conversation、candidate publication admission；
- `validation.py`：validation dispatch/readback/revision admission；
- `publication.py`：frozen publication、activation、pointer roll-forward/recovery；
- `cleanup.py`：terminal cleanup 和 asset reconciliation；
- `claims.py`：claim heartbeat；
- `reconciler.py`：`WorkflowReconciler`；
- `runner.py`：对外命令和阶段路由。

事务约束：一个数据库事务中的连续 CAS/lock/readback 不因文件拆分被拆成多个隐式 transaction。拆分的是代码所有权，不是事务原子性。
`workflow/runner` 与 `workflow/delete` 定义 `ReviewAssetCleanup`、`AuthoringCleanup` 等窄 protocol，由 composition 注入 concrete authoring implementation；workflow 不直接 import `authoring_process_resources` 或 authoring review implementation。

### 7.4 `workflow/store.py`

转换为 `workflow/store/`：

- `models.py`：observations、coordination value objects；
- `claims.py`：take/renew/release claim 和 claim CAS；
- `transitions.py`：review/validation/publication/cleanup 状态迁移；
- `observations.py`：activation/binding/readback；
- `store.py`：锁顺序、transaction-bound repository facade。

`WorkflowStore` 仍持有同一 session；子组件不能自行创建 session。

### 7.5 `source/repository.py`

转换为同名 package `source/repository/`，保留唯一规范 import `aichiver.site_ai.source.repository`：

- `models.py`：prepared commit、publishing refs、maintenance report；
- `lock.py`：repository operation lock、ready marker identity；
- `refs.py`：managed ref validation、read/update/delete transaction；
- `trees.py`：tree listing、budget、write/read tree；
- `publication.py`：accepted/publishing base/candidate 和线性历史约束；
- `maintenance.py`：fsck/gc、marker、transient cleanup；
- `process.py`：bounded Git subprocess、timeout、process-group cleanup；
- `store.py`：`PackageRepository` facade。

### 7.6 `source/candidates.py` 与 `source/releases.py`

同样转成同名 package：

- candidate：models、job lock、durable files、store；
- release：models、materialization、current pointer、durable files、store。

共享的普通文件系统耐久原语若确实相同，放入 `site_ai/package/durability.py`；不要复制，也不要建立笼统 `source/utils.py`。
`source/candidates` 当前仅为 digest 校验依赖 `workflow_state`；应先把该 invariant 移入 `source/contracts.py` 或 package identity primitive，使 source 不反向依赖 workflow。

### 7.7 `runtime/operations.py`

拆入 `runtime/protocol/`：

- `operations.py`：operation dataclass 和 union；
- `results.py`：operation result dataclass 和 union；
- `codec.py`：envelope/result encode/decode；
- `contracts.py`：exact JSON/type validators；
- `services.py`：`OperationServices` protocol/dataclass。

将 `OperationServices` 从 `dispatch.py` 移出后，dispatch 只接收显式 factory，production 不再 import dispatch。建立两个唯一
child 入口：`runtime/execution_entrypoint.py` 只组合 accepted/current execution graph，并作为 `TrustedPackageWorker` 默认
target；`runtime/governance_entrypoint.py` 只组合 candidate validation/activation publication graph，由 governance composition
显式选择。禁止恢复按 operation kind 聚合两种能力的 umbrella entrypoint，否则 execution child 会重新获得
`CandidateStore`/publication write graph。

### 7.8 `runtime/settlement.py`

拆入 `runtime/settlement/`：

- `models.py`：binding、error、outcome 类型；
- `driver.py`：`SettlementDriver` / PostgreSQL driver；
- `process_url.py`：processing、standard fetch observation；
- `periodic.py`：plan settlement 与 overlay；
- `activation.py`、`frontend.py`：各 operation-specific settlement；
- `transactions.py`：root commit/rollback/readback 和 independent failure record。

不得抽象成一个“通用 operation history/settlement framework”；现行合同要求 operation-specific durable facts 和 recovery。
`normalize_error_kind` 等 runtime 所需 primitive 从 `application.failure_payloads` 下沉到 `runtime/protocol/failure_kinds.py` 或更低层模块，消除 runtime → application 反向边。

### 7.9 `runtime/frontend.py`

拆入 `runtime/frontend/`：

- `models.py`：manifest、located manifest、package frontend state；
- `repository.py`：数据库当前事实和 retention；
- `resolver.py`：currentness/source resolver；
- `storage.py`：immutable browser release materialization；
- `service.py`：static/action runtime facade。

### 7.10 `preflight.py`

拆入 `authoring/preflight/`：

- `host.py`：filesystem、PID、fd、lock/cgroup canary；
- `codex.py`：permission profile、app/tool/exec config canary；
- `mcp.py`：MCP probe；
- `database.py`：数据库和 schema 准备度；
- `paths.py`：Git/repo/instruction ancestry；
- `models.py`：check/result 类型；
- `report.py`：`build_site_ai_agent_preflight` 聚合。

### 7.11 `model_visibility.py`

拆入 `authoring/visibility/`：

- `scan.py`：通用 text/value/tree audit；
- `python_source.py`：AST source unit、ContextVar、assignment 分析；
- `credentials.py`：credential assignment 判定和 redaction；
- `codex_rollout.py`：rollout/JSONL projection；
- `mcp.py`：MCP item provenance/projection；
- `aggregate.py`：merge/count/final audit；
- `models.py`：error/result/value objects。

### 7.12 `template_tree/induce.py`

转换为 `template_tree/induce/`：

- `models.py`：internal node/slot/pattern value objects；
- `repeat.py`：repeat-run、balance、pattern observation；
- `alignment.py`：Myers/linear-space/indexed LCS；
- `build.py`：slot merge、naming、parts emission；
- `structural.py`：shape/component/choice/forms；
- `certify.py`：round-trip、lossless、自一致认证和 candidate ranking；
- `shared_markup.py`：shared-markup refinement；
- `anchors.py`：anchor envelope；
- `hybrid.py`：hybrid gap/keyed row/island refinement；
- `api.py`：公开 `induce()` 编排。

同时将 `from ...template_tree import embedded` 改为直接 import `...template_tree.embedded`，避免 `__init__` 参与内部依赖图。

## 八、`application` 目标结构

```text
src/aichiver/application/
├── execution/
│   ├── frontier/
│   │   ├── runner.py
│   │   ├── pool.py
│   │   └── models.py
│   ├── periodic/
│   │   ├── runner.py
│   │   ├── scheduler.py
│   │   └── models.py
│   └── coordination/
│       └── leadership.py
├── archive/
│   ├── service.py
│   ├── capture.py
│   ├── queries.py
│   ├── manifest.py
│   └── replay_interpretation.py
├── domains/
│   ├── models.py
│   └── service.py
├── learning/
│   ├── review.py
│   ├── review_payloads.py
│   ├── active_learning.py
│   └── term_mining.py
├── review/
│   └── human_labels.py
├── artifact_storage/
│   ├── inventory.py
│   ├── health.py
│   └── cleanup.py
└── platform/
    ├── readiness.py
    ├── runtime_settings.py
    ├── config_validation.py
    ├── overview.py
    ├── table_browser.py
    ├── failures.py
    └── failure_payloads.py
```

映射建议：

- `archive_service.py`、`archive_capture.py`、`capture_manifest.py`、`capture_replay_interpretation.py` → `application/archive/`；
- 从 `api/routes_captures.py` 提取 capture 查询到 `application/archive/queries.py`，HTTP 层只做参数和响应映射；
- 从 `api/routes_domains.py` 提取 domain 查询/命令到 `application/domains/`，保持现有事务和 wire 语义；
- `frontier.py`、`crawl_pool.py` → `application/execution/frontier/`；
- `crawl_plans.py`、`plan_scheduler.py` → `application/execution/periodic/`；
- `coordinator.py` → `application/execution/coordination/leadership.py`；
- `frontier_feedback.py` 的 reward/quality 纯函数移入 `learning/feedback/rewards.py`，不再伪装成 frontier coordinator 职责；
- `topic_active_learning.py`、`topic_review.py`、`topic_review_payloads.py`、`topic_term_mining.py` → `application/learning/`；
- 通用 `human_labels.py` 保留独立 `application/review/` 所有权，避免把非 topic 标签强行归入 learning；
- artifact storage 三个运维模块进入 `application/artifact_storage/`；
- readiness/settings/config/failure 进入 `application/platform/`；`routes_overview.py` 与 `routes_tables.py` 中的 ORM 查询分别提取为 `platform/overview.py`、`platform/table_browser.py`。这些是已有 use case 的 owner 提取，不在布局提交中改变查询结果。

`application` 不得 import FastAPI route 或任何 composition root；API 可依赖 application facade。当前 application 与 `site_ai.runtime` 的双向引用应收敛为：

- execution runner 只依赖 runtime worker/protocol 的窄接口；
- `composition/execution.py` 负责组装 application runner 与 trusted runtime；
- application 不 import runtime implementation、authoring 或 learning model；
- learning use case 只依赖 `learning` public service 和 durable label/capture facts，不依赖 execution coordinator 内存状态。

## 九、`api` 目标结构

```text
src/aichiver/api/
├── app.py                       # FastAPI adapter root；接收已组合的 ApiRuntime
├── lifecycle.py                 # 只 start/stop 注入的独立 runtime managers
├── runtime.py                   # ApiRuntime 窄 facade 与 status views，不负责底层 build
├── deps.py
├── failures.py
├── pagination.py                # 当前 keyset.py
├── inventory.py                 # 当前 route_inventory.py
├── background.py
└── routes/
    ├── archive/
    │   ├── routes.py
    │   ├── identities.py
    │   ├── history.py
    │   └── schemas.py
    ├── site_ai/
    │   ├── packages.py
    │   ├── jobs.py
    │   ├── candidates.py
    │   ├── deletion.py
    │   └── schemas.py
    ├── learning/
    │   ├── topic_review.py
    │   └── schemas.py
    ├── review/
    │   ├── human_labels.py
    │   └── schemas.py
    ├── tables/
    │   ├── routes.py
    │   ├── filtering.py
    │   └── serialization.py
    ├── captures.py
    ├── crawl_plans.py
    ├── domains.py
    ├── executions.py
    ├── frontend.py
    ├── frontier.py
    ├── overview.py
    ├── package_render.py
    ├── readiness.py
    ├── replay.py
    ├── search.py
    └── settings.py
```

说明：

- 真正的跨平面 wiring 位于 `aichiver/composition/api.py`；`api/app.py` 只挂载 HTTP adapter、middleware、exception mapping 和注入后的 lifecycle；
- `ApiRuntime` 分别暴露 execution、learning、governance、authoring 的窄 facade/status，不向 route 暴露一个可任意穿透的巨型 service graph；
- `routes_archive.py`、`routes_site_ai.py`、`routes_tables.py` 已经包含多个独立 HTTP resource，优先转成子 package；
- topic-specific review HTTP 面归入 `routes/learning/`，跨 topic 的通用 human-label HTTP 面归入 `routes/review/`；这里只移动 owner，现有公共 URL 保持不变；
- 小路由保持一个文件，不为统一外观制造只有几十行的目录；
- Pydantic request/response model 与对应 resource route 同放，不建立全局 `api/types.py`；
- 当前 `api/runtime.py` 的 monolithic `SiteAiRuntimeManager` 被独立 manager/facade 替代，`lifecycle.py` 只管理注入对象，不自行构建 Git、agent、model 或 worker；
- route handler 不直接构造 repository、worker、source store、model 或 agent，只从窄 dependency 获取所需 use case；
- `/health` 保持数据库无关的 liveness；readiness payload 分别报告 execution、learning、governance、authoring，不能因可选平面故障把整个进程报告为死亡。

## 十、`db` 目标结构

```text
src/aichiver/db/
├── models/                      # 由 models.py 转同名 package
│   ├── __init__.py
│   ├── base.py
│   ├── captures.py
│   ├── codes.py
│   ├── console.py
│   ├── frontier.py
│   └── site_ai.py
├── schema_status/               # 由 schema_status.py 转同名 package
│   ├── report.py
│   ├── reset.py
│   ├── ownership.py
│   ├── tables.py
│   ├── sequences.py
│   ├── indexes.py
│   ├── constraints.py
│   └── fingerprint.py
├── session.py
├── access.py
├── direct_execution.py
├── concurrency.py
├── postgres_target.py
├── roles.py
├── bootstrap.py
├── codebooks.py
├── enums.py
└── sequence_policy.py
```

规则：

- `aichiver.db.models` 仍是唯一 ORM import 面，但内部 ORM 模块不得经由聚合 `__init__` 相互 import；
- 删除 `model_` 文件名前缀，目录本身已经表达 model 语境；
- `schema_status` 的 report 只组合各类 drift checker；reset 与 status 逻辑分开；
- Alembic `env.py`、bootstrap、readiness、tests 与 metadata import 在同一提交更新；
- 不改变 fresh `0001_fresh_schema` 的语义，仅做 Python 文件布局。

## 十一、其他后端目录

### 11.1 `capture`

当前总体边界清楚，第一轮不大搬迁。只处理明显大文件：

- `capture/persistence.py -> capture/persistence/`：models、writer、readback、graph validation、serialization；
- `capture/requests_capture.py` 可按 direct transport、proxy transport、public request/fetch facade 拆分；
- `global_politeness <-> politeness` 循环通过提取 `politeness/contracts.py` 和显式 backend factory 消除。

### 11.2 `replay`

- `replay/capture_lookup.py -> replay/capture_lookup/`：models、queries、graph、selection、validation；
- `replay/rewriter.py` 可按 HTML、CSS、JavaScript、runtime injection 拆分；
- replay 不能依赖 API；API 调用 replay service/lookup。

### 11.3 `execution_gates`（由 `route_packages` 迁移）

WP-05A 先创建 `execution_gates/` 并建立 `execution_gates/url_policy.py` 承载 hard URL policy。原 `route_packages/` 仍在原路径完成内部职责拆分，随后以独立纯机械提交把内容并入该目标 package，最终目标：

```text
execution_gates/
├── context.py
├── models.py
├── url_policy.py
├── admission/
│   ├── scope.py
│   ├── selection.py
│   └── controller.py
└── gates/
    ├── contracts.py
    ├── quarantine.py
    ├── memory.py
    └── postgres.py
```

当前 `routing.py` 中 global scope、route admission、selection scope、controller 按上述职责拆分；`postgres_gates.py` 中 advisory lease、backend、latch、data transaction fence 也应拆分。内部结构和测试稳定后执行：

```text
route_packages/* -> existing execution_gates/
```

合并前验证无路径冲突；该提交只更新路径、imports、tests 和文档，不改变 gate key、advisory lock、quarantine 或 transaction fence 语义，不保留旧目录 re-export。

### 11.4 删除含混的顶层 `ai/`

当前 `ai/` 混合三类不同代码：

- 在线学习：`online_model.py`、`calibration.py`；
- Site-AI authoring CLI process：`cli_runtime.py`、`authoring_lock_guard.py`；
- LLM transport 辅助：`response_cache.py`。

最终不保留含混的 `aichiver/ai/`：

| 当前路径 | 目标所有权 |
|---|---|
| `ai/online_model.py` | `learning/model/ftrl.py` 与 `learning/service.py` |
| `ai/calibration.py` | `learning/model/calibration.py` |
| `ai/cli_runtime.py` | `site_ai/authoring/process/`，Codex/Claude-specific 部分下沉对应 agent |
| `ai/authoring_lock_guard.py` | `site_ai/authoring/process/lock_guard.py` |
| `ai/response_cache.py` | 若只服务 LLM transport，移入 `site_ai/authoring/agents/cache.py`；若确认有非 LLM 消费者，再按该消费者的 owner 放置 |

`application/readiness.py` 不再直接依赖具体 agent process 模块，而分别依赖 execution、learning、authoring 三个窄 status provider。这样“AI”不会继续成为无法判断归属的共享杂物目录。

### 11.5 Benchmark 和 experiment

`g2_benchmarks` 不是生产 runtime 依赖。建议后续移到：

```text
benchmarks/g2/
├── readable_text.py
└── url_wpt.py
```

`scripts/benchmark_g2_*.py` 作为 CLI 入口。`local_experiments/` 继续保持仓库顶层，不进入安装包。该项优先级低于 runtime/source/workflow 布局。

## 十二、Public SDK

当前 SDK 规模约 1500 行，结构已经相对清晰，第一轮避免过度拆分：

```text
src/aichiver_site_package_sdk/
├── context_types.py
├── features.py                 # public FeatureVector(X)
├── state.py
├── results.py
├── hooks.py
├── base.py
├── defaults/
└── pipelines/

src/site_package_sdk/
└── __init__.py
```

规则：

- `site_package_sdk` 是 package 使用稳定 public contract 的首选 facade；
- fully trusted package 可以按现行产品合同 import `aichiver`、`aichiver_site_package_sdk`、标准库和已安装第三方库；这不是权限边界，也不建立运行时 import allowlist；
- `src/site_package_sdk` facade 只暴露稳定 contract，不反向 import platform runtime；host-side `aichiver_site_package_sdk` 可以实现该 contract；
- `site_package_sdk` 是永久 facade，不是临时兼容层；
- SDK contract 调整与平台文件搬迁分开提交；
- `ProcessUrlResult` 固定表达 `completed/skipped/deferred`，并可带一个 `0..1` 的 `page_reward`（Y）；不增加自由形状 report；
- `UrlCandidate` 接受可选 `FeatureVector(X)`；host 仅把本次 `inserted` 项放进私有 worker result，known COMMIT 后由
  parent 按概率前插 fast-feedback lane，不把它伪装成 package 返回的 `ProcessUrlResult` 字段；
- 默认 `discover-links` 只负责从 DOM 提取 X 并提交 URL，不要求 package 了解模型、训练器或 checkpoint 实现；
- 默认 `learning-metrics` 不创建额外学习对象；Y 由 `process_url` 的页面处理流程产生；
- pipeline 中当前只有 re-export 的三行文件，若没有形成真实扩展点，应删除空壳并从 `pipelines/__init__.py` 直接导出真实实现，避免假层级。

## 十三、Frontend 目标结构

当前 frontend 总规模不大，但 `api/client.ts`、`api/types.ts` 和 `SiteAiWorkspace.tsx` 已出现集中化趋势。建议改为 feature-first：

```text
frontend/src/
├── app/
│   ├── App.tsx
│   ├── routing.tsx
│   └── providers.tsx
├── shared/
│   ├── api/
│   │   ├── client.ts
│   │   └── wire.ts
│   ├── ui/
│   │   ├── Console.tsx
│   │   └── Panel.tsx
│   └── lib/
│       ├── pagination.ts
│       ├── status.ts
│       ├── theme.tsx
│       └── toast.tsx
├── features/
│   ├── archive/
│   │   ├── api.ts
│   │   ├── types.ts
│   │   ├── ArchivePage.tsx
│   │   └── ArchivePage.test.tsx
│   ├── crawl/
│   ├── data/
│   ├── overview/
│   ├── review/
│   ├── settings/
│   └── site-ai/
│       ├── api.ts
│       ├── types.ts
│       ├── SiteAiPage.tsx
│       ├── PackageList.tsx
│       ├── PackageDetail.tsx
│       ├── JobList.tsx
│       ├── JobReview.tsx
│       ├── CandidateFiles.tsx
│       └── *.test.tsx
├── styles/
├── main.tsx
└── test/setup.ts
```

执行规则：

- 全局 `api/client.ts` 只保留 base URL、fetch/error/JSON wire 处理；
- endpoint、query key、mutation 和 feature payload 类型放回各 feature；
- `api/types.ts` 中真正跨 feature 的 capture ID/wire primitives 放 `shared/api/wire.ts`；
- `SiteAiWorkspace.tsx` 按 package/job/review/candidate 区块拆分，页面只组合；
- 测试与 feature co-locate，保留唯一 `test/setup.ts`；
- `src/aichiver/web/dist` 仍是构建产物位置，不与 package frontend browser release 混合。

## 十四、Tests 目标结构

```text
tests/
├── unit/
│   ├── api/
│   ├── application/
│   │   ├── archive/
│   │   ├── frontier/
│   │   ├── periodic/
│   │   └── learning/
│   ├── capture/
│   ├── db/
│   ├── execution_gates/
│   ├── learning/
│   ├── replay/
│   ├── site_ai/
│   │   ├── package/
│   │   ├── source/
│   │   ├── workflow/
│   │   ├── runtime/
│   │   ├── authoring/
│   │   └── template_tree/
│   └── sdk/
├── contract/
│   ├── test_import_boundaries.py
│   ├── test_import_graph.py
│   ├── test_repository_structure.py
│   ├── test_docs_paths.py
│   └── test_sdk_surface.py
├── integration/
│   ├── db/
│   ├── capture/
│   ├── execution_gates/
│   ├── learning/
│   ├── site_ai/
│   └── runtime/
└── helpers/
    └── process_targets.py
```

规则：

- 测试目录镜像 production ownership；进入子目录后去掉冗长前缀，例如 `site_ai/authoring/agents/codex/test_turn.py`；
- 当前 `spawn_test_targets.py` 移到 `tests/helpers/process_targets.py`；
- 一个生产模块拆成多个职责后，对应测试也按职责拆分；
- fixture 若只服务一个子域，放该子域 `conftest.py`；全局 `tests/conftest.py` 只保留真正共享 fixture；
- 文档/目录/import boundary 测试从普通 unit 移入 `tests/contract/`；
- 每个 production move 同一提交更新受影响测试路径/import/spawn target；最终测试阶段只做 ownership 镜像、去重和拆分，不积累一轮巨型路径修复；
- 镜像目录后的 collect 统一使用 `--import-mode=importlib --strict-markers`，或为每层建立明确 package `__init__.py`；只能选择一种规则，并增加重复 basename/漏收集门；
- 不在 source move 同一提交中顺便重写测试行为。先机械更新 import 和位置，再做测试去重/重构。

## 十五、依赖方向

目标依赖方向如下：

```text
api
  -> application use-case facades
  -> execution / learning / authoring status facades
  -X-> stores, agents, model implementation, worker internals

composition
  -> execution runtime builder
  -> learning service builder
  -> governance runtime builder
  -> authoring runtime builder
  # 这是跨平面 wiring 的唯一正常位置

application.execution
  -> db / capture / replay / storage / execution_gates
  -> site_ai.runtime public operation interfaces
  -X-> learning model / site_ai.authoring

application.learning
  -> learning public services
  -> db / replay / human-label facts
  -X-> site_ai.runtime worker / site_ai.authoring

site_ai.runtime
  -> site_ai.package
  -> site_ai.source runtime-snapshot read interface
  -> site_ai.extensions
  -> site_package_sdk contracts
  -> learning.contracts pure transport values only
  -> db / capture / storage / execution_gates
  -X-> site_ai.authoring / learning implementation

site_ai.workflow
  -> site_ai.source
  -> site_ai.package
  -> site_ai.runtime operation protocols
  -> db
  -X-> concrete Codex/Claude/tool broker

site_ai.authoring
  -> site_ai.package
  -> site_ai.source interfaces
  -> site_ai.workflow models/protocols
  -> capture/replay/db only through explicit authoring tools
  -> concrete provider/agent adapters
  -X-> online execution coordinator state / learning model object

learning
  -> public SDK learning contracts
  -> parsing / extract / identity primitives
  -> its own typed settings view and checkpoint storage
  -X-> site_ai source/workflow/runtime/authoring

site_ai.source
  -> site_ai.package
  -> filesystem/Git primitives
  -X-> workflow runner / authoring agent

site_ai.package
  -> cross-cutting identity/path/integer primitives
  -X-> source/workflow/runtime/authoring/api/learning
```

禁止方向：

- `db` 不依赖 `api`、application service、learning service 或 Site-AI workflow；
- `source` 不依赖 workflow runner，`package` 不依赖 source/workflow/runtime；
- execution 主线不 import FTRL、topic trainer、agent、prompt、MCP 或 tool broker；
- learning 不 import package workflow、source、agent 或 FastAPI；
- authoring 不持有 coordinator 的进程内 frontier state，也不 import API route；
- `application` 不 import任何 runtime composition root；所有 wiring 只在 `composition/`；
- API startup 不以 authoring provider、MCP、LLM preflight 的成功作为 execution readiness 前提；
- 内部模块不通过本 package 的 `__init__.py` 互相调用；
- public facade `site_package_sdk` 只 re-export `aichiver_site_package_sdk` 的稳定 surface，不直接依赖 `aichiver.*` db/application/source/workflow/runtime/authoring/learning 实现；需要的稳定值类型应留在 SDK 或更低层 primitive。host-side `aichiver_site_package_sdk` 是 adapter，可依赖平台实现。

## 十六、需要消除的循环

| 当前循环 | 处理方式 |
|---|---|
| `authoring_tool_broker <-> mcp_server` | 提取 `authoring/mcp/protocol.py`；server entrypoint 依赖 broker，broker 只依赖 protocol/dispatcher interface |
| `runtime.dispatch <-> runtime.production` | 把 `OperationServices` 移到 `runtime/protocol/services.py`；composition 注入 services factory |
| `paths <-> settings` | `paths.py` 变为纯路径函数，调用者显式传 project root；settings 可以依赖 paths，paths 不再回读 settings |
| `global_politeness <-> politeness` | 提取 throttle protocol/config/factory；generic politeness 不动态 import PostgreSQL backend |
| `template_tree` package-root cycle | 内部直接 import 叶子模块；`__init__.py` 只服务外部 public API；把 `residual_for_page` 这类高层编排移出 `residual.py`，使 `extract -> residual` 单向 |

新增一个 AST-based import boundary contract test，至少检查：

- 禁止的层级反向 import；
- execution 不 import `learning` 实现或 `site_ai.authoring`；
- learning 不 import `site_ai`，authoring 不 import learning model；
- 除 `composition/` 外，不允许模块同时依赖 execution、learning 和 authoring 三个平面；
- 同 package 内部 import package root；
- 已知 SCC 不再出现；
- public facade 不依赖 platform runtime/application/db/source/workflow/authoring/learning internals；trusted package 的内部 import 不作为安全护栏扫描项。

不必为此引入大型架构框架，使用 Python `ast` 和路径规则即可。

## 十七、实施阶段

以下“阶段”只按主题归类，**不是全序执行清单**；真实启动条件、可并行项和可选分支以执行方案的硬依赖 DAG 为准。
尤其 cycle 修复可在各自前置工作包完成后提前开始，learning activation 必须等 WP-12/WP-14A 稳定后再进入可选分支。

### 阶段 0：冻结当前 fresh 重构 checkpoint

在开始布局前完成：

1. 记录当前 dirty tree 的功能目标和剩余失败；
2. 确认当前 Python collect、聚焦 unit、frontend test/build 的已知状态；
3. 将现有 fresh runtime/SDK 行为变更形成可回溯 checkpoint；
4. 明确记录主线二当前没有 production predict/update、默认 learning hook 为 no-op，避免搬迁后误判为回归；
5. 不要求所有生产证明完成，但必须能区分“原有功能失败”和“文件搬迁导致失败”。

完成门：可以从 checkpoint 重现当前行为，后续 relayout diff 能区分机械移动、边界修复和功能接线。

### 阶段 1：先加三平面结构护栏

1. 增加 import graph/boundary contract test；
2. 固化 execution / learning / authoring/governance 三平面的允许方向；
3. 记录当前允许边界和待消除 SCC；
4. 为新目标目录定义 ownership 文档；
5. 不在本阶段移动大量文件。

完成门：新增 execution→authoring、execution→learning implementation、learning→site_ai 等反向 import 会立即失败。

### 阶段 2：先拆 composition 与可用性生命周期

1. 从 `site_ai/runtime/composition.py` 提取 `composition/execution.py`、`learning.py`、`governance.py`、`authoring.py`；
2. 将当前单一 `ProductionSiteAiRuntime` 拆成 `ExecutionRuntime`、`LearningRuntime`、`GovernanceRuntime`、`AuthoringRuntime`；
   强制主线的 learning concrete implementation 是不加载模型的 `DisabledLearningRuntime`；
3. 建立共享 operation-local graph builder，以及互斥的 `runtime/execution_entrypoint.py` 与
   `runtime/governance_entrypoint.py`；前者是默认 target 且不持有 `CandidateStore`、activation settler 等 governance
   implementation，后者只由 governance composition 显式选择；
4. API、coordinator、authoring worker 分别使用自己的组合根，API 只在四类 runtime slot 就绪后原子切换，过渡期不重复构造 store/worker；
5. 将 runtime manager/status/readiness 拆开，authoring/provider/MCP 故障不再使 execution unavailable；
6. `WorkflowRunner` 依赖 `PackageGenerator` protocol，concrete agent generator 只在 authoring composition 注入；
7. 本阶段不改变 accepted release、transaction 或 recovery 语义。

完成门：不构造 authoring runtime 也能启动 accepted package 的 render/frontend/runtime 查询；authoring unavailable 只影响生成/修改入口。

### 阶段 3：建立独立 learning 平面（先结构，后功能）

先做纯机械迁移：

1. `ai/online_model.py`、`calibration.py` → `learning/model/`；
2. 先拆 `candidate_discovery/config.py` 和配置文件：hard URL policy → `execution_gates/url_policy.py`，topic policy → `learning/discovery/policy.py`；
3. 模型专属 `scoring/scale.py`、`topic_profile.py`、`topic_page_scorer.py`、`term_mining.py` → `learning/topic/` 或 `learning/feedback/`；
4. 通用 `scoring/link_context.py`、`scoring/lexical.py`、`scoring/unicode_scripts.py` → `parsing/primitives/`、`extract/primitives/`；
5. `application/topic_*` → `application/learning/`；
6. 更新 tests/docs/imports，不改变默认 pipeline、模型调用次数或结果。

目录结构完成且 WP-12/WP-14A 稳定后，learning activation 才走可选分支增加最小 X/Y 接线：

1. SDK 增加有界不可变 `FeatureVector(indices=...)`，`UrlCandidate` 接受可选 X；
2. host 在私有 worker result 中返回本次 `inserted` 的 URL + X；known commit 后 parent 预测并按概率前插
   fast-feedback lane，原始 DOM 永不进入队列；
3. `process_url` 返回 `ProcessUrlResult(outcome, page_reward=Y)`，Y 是 `0..1` 的最终 shaped reward；
4. 目标 URL known commit 且 X/Y 都存在时调用 `learning.record(X, Y)`，否则不训练；
5. learning service 内部处理模型、calibration 和现有双文件 checkpoint；学习故障不影响成功的 URL execution。

结构完成门：纯移动测试等价，默认 learning 仍为 no-op；learning activation 的 predict/update、X/Y 关联、known-commit 和 checkpoint 证据不作为本阶段门，而由单独 RFC/工作包负责。

### 阶段 4：清空 `site_ai` 根目录

按以下批次机械移动并更新 import：

1. package primitives；
2. authoring agents/generation；
3. tools/MCP/visibility/review；
4. workflow state/feedback/delete intent；
5. console。

每个批次同时更新 production imports、tests、docs；不重写算法，不保留旧模块 shim，并运行该子域测试和 import smoke。

完成门：`site_ai/` 根目录无业务实现文件，execution runtime 不再 import authoring 叶子模块。

### 阶段 5：消除已知 import cycle

以下是 cycle 的主题清单，不要求等阶段 4 全部完成后再串行施工；每项达到执行 DAG 的前置条件即可启动：

1. MCP broker/server；
2. 验证阶段 2/WP-03 已消除 runtime dispatch/production cycle，不在这里重复施工；
3. paths/settings；
4. politeness backend；
5. template_tree package-root imports，并把 `residual_for_page` 移到高层 `roundtrip.py`，消除 `extract <-> residual`。

完成门：完整静态 AST import 图中没有未经批准的多模块 SCC，template-tree 内部没有 package-root 或函数内 lazy import，且真实 production worker entrypoint 可 spawn；字符串形式的 `importlib.import_module`/`__import__` 另做显式扫描，不能只匹配五个旧循环名称。

### 阶段 6：拆分 `site_ai` 大模块

建议顺序：

1. `runtime/protocol` 与 `settlement`；
2. `source/repository`、`candidates`、`releases`；
3. `workflow/store`、`runner`、`delete`；
4. authoring broker/MCP；
5. Codex agent；
6. visibility/preflight；
7. template-tree induce。

先拆协议和底层 source，再拆 workflow/authoring，减少反复改 import。事务内连续 CAS/lock/readback 仍保持同一 session/transaction。

完成门：热点文件不再混合多个状态所有者；对外 public contract 未改变。

### 阶段 7：整理 application、api、db

1. application 按 execution/archive/frontier/periodic、learning、platform 分组；
2. API routers 进入 `api/routes/`，拆分大路由；
3. `db.models` 和 `db.schema_status` 转同名 package；
4. API dependency 只拿窄 use-case/status facade，不直接拿底层 runtime 聚合对象；
5. 更新 Alembic、CLI、FastAPI composition、docs 和 tests。

完成门：HTTP、用例、持久化三层路径清晰，API 不承担跨平面 composition。

### 阶段 8：整理 capture/replay/execution gate 热点并最终合并

1. 只拆分已确认的大模块，不对凝聚的小模块做全面搬迁；
2. 完成 `routing.py`、`postgres_gates.py` 内部职责拆分；
3. 独立机械提交将 `route_packages/` 内容并入 WP-05A 已建立的 `execution_gates/`；
4. 同提交更新全部 imports/tests/docs，不保留旧路径 alias。

完成门：capture/replay/gate 的 public facade 明确，已知循环消失，仓库不再出现生产 `aichiver.route_packages` import。

### 阶段 9：Frontend feature-first

1. 提取 shared API transport/wire；
2. endpoint/types 移入 features；
3. 拆 `SiteAiWorkspace`；
4. execution、learning、authoring 状态在 UI 中分别显示，不合并成含混的“Site AI unavailable”；
5. tests co-locate；
6. build 产物路径不变。

### 阶段 10：Tests 镜像生产树

1. 先纯移动测试文件；
2. 再按生产模块职责拆分超大测试；
3. fixture 下沉；
4. structural/docs tests 进入 contract；
5. 增加 cross-plane degradation 与 import-boundary tests；
6. 更新文档中出现的具体测试文件路径。

### 阶段 11：最终清理

1. 全仓搜索旧 import/path 和含混 `ai/scoring/candidate_discovery/route_packages` 生产路径；
2. 删除空目录、空壳 re-export、过时 `__all__`；
3. 更新 `repository-structure.md`、`architecture.md`、README 和 authoring/learning docs；
4. 生成最终目录树、ownership 表和三平面依赖图；
5. 完整验证。

## 十八、提交边界

建议每个提交只做一种变化：

1. `docs/contract: define three-plane ownership and import rules`
2. `refactor(composition): separate execution governance and authoring lifecycles`
3. `refactor(policy): split hard URL and topic-learning policy owners`
4. `refactor(learning): move model scoring and discovery ownership`
5. `refactor(learning): add FeatureVector and ProcessUrlResult page reward contract`
6. `refactor(site-ai): move package primitives`
7. `refactor(authoring): move agents tools and mcp`
8. `refactor(runtime): extract operation protocol`
9. `refactor(source): split repository package`
10. `refactor(workflow): split store and runner`
11. `refactor(api): group routes and narrow dependencies`
12. `refactor(db): split models and schema status`
13. `refactor(execution-gates): merge route_packages mechanically`
14. `refactor(frontend): group feature modules`
15. `test: mirror source ownership`
16. `feat(learning): activate X/Y training and checkpoint`（仅在独立 RFC 获批后）

机械移动与语义优化分开：

- 提交 A：`git mv` 等价移动 + import/path 更新；
- 提交 B：类/函数拆分；
- 提交 C：去重、命名和 API 收窄；
- 提交 D：需要改变运行接线的功能提交，例如 X/Y training、独立 runtime lifecycle 和降级策略。

这样 review 可以区分“文件去了哪里”和“行为发生了什么变化”。

## 十九、验证矩阵

每个阶段至少执行：

```bash
python3 -m compileall -q src tests
python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib <受影响子域>
git diff --check
```

关键阶段执行：

```bash
python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib -m 'not integration'
python3 -m pytest -o addopts='' -q -p no:nengo --strict-markers --import-mode=importlib -m integration
npm --prefix frontend run test
npm --prefix frontend run build
```

数据库布局变更额外检查：

- Alembic `env.py` 能加载完整 metadata；
- fresh migration/bootstrap 流程不因 model import 改变；
- schema drift tests 通过；
- PostgreSQL integration tests 必须用显式 `-m integration` 运行；环境不可用的 skip 记录为“未取得证据”，不能记为通过。

Runtime/source/workflow 拆分额外检查：

- worker child target 可通过 `python -m` 启动；
- multiprocessing/spawn target 的 import path 已更新；
- public `ProcessUrlResult` 的控制字段和 `page_reward` codec round-trip 正确；私有 worker result 与 fast lane 中的 X 只允许
  有界 `FeatureVector(indices=...)`；
- Git ref、candidate seal、release pointer、workflow CAS 的测试不变；
- execution、governance、authoring 各 composition root 只构造自己的一套 service graph；local umbrella composition 只显式组合，不重复实例化底层 store/worker；
- authoring runtime 构造失败时，execution runtime 的 process/render/frontend 服务仍通过测试；
- learning runtime degraded 时，deterministic/no-op fallback 可执行；fast lane 可直接停用，普通 frontier 仍保持 ID 顺序。

仅在 learning activation 获批并执行后增加：

- 默认 discovery 的候选顺序和私有 URL/X worker result 一一对应，只有 `inserted` 可参加 fast-feedback 抽样；
- fast lane 真正前插普通 FIFO，并与普通扫描共享去重、in-flight 和结算屏障；有界 burst 保证普通 backlog 不饥饿，
  普通 lane/durable cursor 仍按
  `get_urls.id ASC`；
- known commit 且 X/Y 都存在才调用 `learning.record`；rollback、deferred 和 commit unknown 不训练；
- 模型 checkpoint 与 calibration 文件的 digest/update-count mismatch 进入明确 degraded/reset 路径；
- 没有模型时默认 pipeline 仍可完成抓取、发现、显式归档和 settlement。

文档额外检查：

- active docs 不引用已删除路径；
- `test_repository_structure` 一类测试同步更新；
- README 只提供导航，不复制完整目录注册表；
- architecture/readiness 文档分别描述 execution、learning、authoring 状态，不再用一个含混的 Site-AI ready 覆盖全部能力。

## 二十、完成定义

布局与边界改造完成需要同时满足：

1. `site_ai/` 根目录没有业务实现文件；
2. 顶层不再存在含混的生产 `ai/`、`scoring/`、`candidate_discovery/`；模型专属代码归入 `learning/`，通用 parsing/extract 原语归入低层 owner，hard URL policy 归入 `execution_gates/`；
3. `route_packages/` 已在独立机械提交中并入 `execution_gates/`，无旧 import/re-export；
4. 一个文件只有一个可清楚命名的主要职责；
5. execution、learning、authoring/governance 有独立 composition、lifecycle、readiness 和 status；
6. execution 不 import learning implementation 或 authoring，learning 不 import Site-AI，authoring 不持有 learning model/coordinator state；
7. source、workflow、runtime、authoring、package 和 learning 的依赖方向可由 contract test 自动验证；
8. 已列出的五类 import cycle 消失，完整静态 AST import 图没有未经批准的多模块 SCC，字符串 dynamic import target 也经过显式扫描；
9. 默认 hook pipeline 仍保持稳定 hook ID，`discover-links` 负责相对 URL 解析和提交；仅在获批的 learning activation 中生成 X，`ProcessUrlResult` 返回控制三态与可选 Y；
10. relayout 完成时默认 learning 可以关闭；若另行批准 learning activation，则其 X/Y、known-commit 更新和 checkpoint 必须有独立测试证据；
11. authoring/provider/MCP 不可用时，已 accepted package 的 process/render/periodic/frontend 仍可用；
12. `api` handler 保持薄，不直接创建底层 store/worker/model/agent；
13. application 不依赖 FastAPI，db 不依赖 application/API/learning/workflow；
14. package 代码优先面向 `site_package_sdk`，生成代码不直接持有平台 learning model；fully trusted package 的内部 import 不作为安全边界；
15. tests 能从路径直接看出被测 ownership，且有少量明确的 cross-plane contract/degradation tests；
16. 无旧 import alias、双目录入口和空壳 compatibility module；
17. Python tests、frontend tests/build、doc path tests、PostgreSQL 可用环境中的相关 integration tests和 `git diff --check` 通过；
18. 目录文档描述 ownership，而不是维护容易过时的逐文件注册表；
19. 机械移动、接口收窄和功能接线分提交完成，不静默改变 fresh transaction/recovery、frontier ID 顺序、人工审核或 package 权限模型。

## 二十一、已确认决定与剩余确认

已经确认：

1. 采用“顶层分层、层内按业务子域”的布局；
2. `route_packages` 最终并入 `execution_gates`，但在内部拆分稳定后以独立机械提交执行；
3. tests 在同一轮镜像生产 ownership 并拆分超大文件；
4. 主线一、主线二、主线三按 execution data plane、learning plane、authoring/governance control plane 分离；
5. `process_url` 的公开结果保留 completed/skipped/deferred 控制状态，并增加固定的可选 `page_reward(Y)`；新 URL + X
   只走 runtime-private worker result，不返回自由形状 dict。

以下决定足以开始纯布局工作；learning activation 仍是独立产品确认项，不能由文件重排方案默认批准：

- 当前仍只启用一个 active topic/profile；learning repository 和接口携带 profile identity，为以后多 topic 留出自然扩展点，但本轮不新增多模型调度语义；
- fast-feedback queue、模型/checkpoint 是 lossable、可重建能力，学习样本在 outcome 不确定时宁可丢失，不影响 URL
  transaction 正确性；普通 lane 的持久身份和 ID sweep 不依赖 fast lane；
- execution、learning、authoring 先做逻辑 lifecycle 分离；本机开发可同进程组合，不要求本轮立即拆成三个部署服务；
- authoring 继续保留人工审核，learning 输出不能自动接受或激活生成代码；
- 当前 reward、topic score、uncertainty 的产品语义在纯布局提交中保持不变，若后续调整训练标签权重或同时运行多个 topic，再单独更新最高权威需求。
- 是否启用真实 X/Y update/checkpoint，以及重启后是否接受丢失内存 X，必须在 learning activation 记录中确认；第一版不承诺 durable sample ledger 或 exactly-once 训练。

阶段 0 所需的可回溯 checkpoint 是实施安全步骤，不是新的产品设计选择。
