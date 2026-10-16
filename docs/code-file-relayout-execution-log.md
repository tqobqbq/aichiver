# Code File Relayout Execution Log

> Status: Historical completed execution log; it does not define current runtime or pending work.
> Baseline date: 2026-08-18  
> Relayout documentation checkpoint: 2026-08-19  
> Baseline: dirty working tree, not `HEAD`  
> Baseline `HEAD`: `fb337ee9a5310d67ecb4abc0e64f3e04feb00676`  
> Branch: `main`

本文是 2026-08-18～19 代码重排的历史摘要，合并当轮方向方案、执行手册、过程偏差与结构证据。两份 plan
文件已删除，完整旧正文从 Git history 追溯。四平面 composition、worker 路径与 dormant learning 描述仅适用于当轮，
后续 Runtime 重构见[09-03 记录](2026-09-03-site-ai-runtime-refactor-decisions-and-execution-plan.md)，当前布局见[仓库结构](repository-structure.md)。下列最终测试数字只证明对应冻结树和环境；PostgreSQL、provider、
browser 或 live 环境缺失导致的 skip 一律记为“未取得证据”，不能计入通过。

## Scope Decision

下列 dormant learning/no-fast 决定仅属于 08-18～19 当轮范围。2026-10-04 已确认 fast feedback 在所有模式统一使用，
不按 learning/training 开关禁用；Learning 开启时用快速取得的 Y 匹配内存 X、减少驻留。
当前实现差距见[第二轮精简审计](2026-09-24-second-simplification-audit-and-decisions.md)，不改写下列历史范围和测试结果。

- 强制主线为 WP-00～WP-05B、WP-08～WP-16A、WP-17、WP-18。
- WP-06、WP-07、WP-16B 未获独立批准，本轮不执行。learning 保持 dormant：默认 hook 不生成 X/Y，生产路径不
  predict/update，不创建 fast-feedback lane，也不加载或保存 checkpoint。
- fresh 项目不保留旧 import、re-export shim、双目录入口、schema upgrade/backfill 或兼容 alias。
- relayout 不改变 frontier ID 顺序、transaction/recovery、人工审核或 fully trusted package 信任模型。

## WP-00 Baseline

迁移前 dirty tree 已包含 trusted worker、typed SDK、ID sweep、periodic/frontend、source/workflow 和 fresh schema 改造。
旧 checkpoint 的测试计数不沿用为最终证据；WP-18B 只记录最终树上重新执行的完整命令结果。初始 AST import 图的五组
SCC 为 MCP broker/server、dispatch/production、paths/settings、global/local politeness 和 template-tree package-root cycle；
WP-01 将它们登记为只能缩小的债务。

过程偏差：开始重排时没有创建独立 checkpoint commit、tag 或 stash；当前仓库只保留原始 `HEAD`
`fb337ee9a5310d67ecb4abc0e64f3e04feb00676`，无法事后重建当时的 dirty baseline。因此 WP-00 不记为完成，
后续验证只能证明最终树，不能补造迁移前 checkpoint 证据。

## Work Package Status

| Work package | 状态 | 结构证据 |
|---|---|---|
| WP-00 | process deviation | 未创建 checkpoint commit/tag/stash；原 dirty baseline 无法事后恢复，偏差已如实记录 |
| WP-01 | complete | cross-plane debt 与 SCC debt allowlist 均为空；dynamic import target 精确约束到 worker constructor |
| WP-02 | complete | `composition/contracts.py`、`status.py`、`lifecycle.py` 定义四个独立 slot |
| WP-03 | complete | execution composition 只暴露 accepted execution facade；API 与 coordinator 分开，leadership 只在 coordinator |
| WP-04 | complete | governance、authoring、disabled learning 独立；readiness 与 Overview 分四平面 |
| WP-05A/05B | complete | hard URL policy、topic policy、learning model/topic/feedback 和低层 parsing/extract owner 已分离 |
| WP-06/07 | not activated | 无批准；不新增 X/Y contract 或生产 training flow |
| WP-08～WP-10 | complete | package/source/workflow/authoring/runtime owner 已建立；`site_ai` 根只有 package marker |
| WP-11A～11F | complete | 五组已知 SCC 清零；完整 AST graph 不允许多模块 SCC 或 package-root 反向 import |
| WP-12/13 | complete | protocol、settlement、context、source、workflow、authoring process/Codex/preflight/visibility/template-tree 已按职责拆分 |
| WP-14A | complete | application 按 execution/archive/learning/platform/review 等 owner 分组，依赖 operation/recovery protocol |
| WP-14B | complete | API 按 archive/site_ai/tables/learning/review feature 分组，pagination/inventory/background 使用职责名 |
| WP-14C | complete | ORM 位于 `db/models/`，schema checker/reset 位于 `db/schema_status/` |
| WP-15A | complete | capture persistence/request transport 与 replay lookup/rewriter 使用职责 package |
| WP-15B/15C | complete | admission/gates/PostgreSQL fence 统一位于 `execution_gates/`，无旧 gate package |
| WP-16A | complete | frontend 使用 `app/ + features/ + shared/`，feature tests co-locate |
| WP-16B | not activated | WP-07 未批准；UI 只显示 disabled learning runtime |
| WP-17 | complete | 测试已按 production owner 镜像；generation、workflow、Codex、tools、DB、execution-gates 聚合测试已拆，fixture 与 strict collection 规则唯一 |
| WP-18A | complete | active docs、旧路径、旧包名、旧环境变量和 dynamic target 已扫描；未保留内部 shim、alias 或双入口 |
| WP-18B | complete with evidence gaps | 最终静态、collect、contract、non-integration、frontend 和 integration sequence 已完成；PostgreSQL、provider 与 live-network 生产证据缺口单列 |

## Composition And Runtime Evidence

API lifecycle 由 execution、learning、governance、authoring 四个 slot 组成。底层 package inputs 和 frontend repository
在 local umbrella composition 中只实例化一次；execution 与 governance 分别持有指向其唯一 child 入口的 worker supervisor。
route facade 不暴露 repository、session scope、candidate store 或任意 write graph。

operation child 使用两个唯一入口：

- `src/aichiver/site_ai/runtime/execution_entrypoint.py` 是 `TrustedPackageWorker` 默认 target，只导入 accepted/current
  execution runtime；
- `src/aichiver/site_ai/runtime/governance_entrypoint.py` 由 governance composition 显式选择，是 child 中唯一组合
  candidate validation、activation publication 和 governance writer 的入口。

`dispatch.py` 只处理 codec 和显式 services factory。`protocol/operations.py`、`results.py`、`codec.py`、`contracts.py`、
`failure_kinds.py`、`services.py` 各自拥有唯一 symbol surface；package `__init__.py` 不做兼容 re-export。

accepted operation graph 位于 `runtime/production.py`，只取得 current snapshot reader；governance operation graph 位于
`runtime/governance.py` 与 `governance_snapshots.py`。两者共享 `operation_graph.py` 的 operation-local direct context/
settlement 构造，但 execution graph 不持 `CandidateStore`、publication settler 或 source write repository。

## Ownership Evidence

- application：显式 capture 使用 `ArchiveService`，replay worker 使用 `ArchiveReplayService`，fresh bootstrap 使用
  `DatabaseBootstrapService`；frontier、periodic 和 workflow 依赖窄 protocol，不构造 concrete worker。
- API：archive、Site-AI、tables 使用 feature package；topic review 与通用 human labels 分属 learning/review；旧扁平 route
  leaf 和 keyset/route-inventory/background-maintenance 名称不存在。
- DB：model 与 schema-status 大模块已拆；Alembic、bootstrap、readiness 和 tests 使用规范入口。
- capture/replay：persistence、request transport、politeness、capture lookup 与 rewriter 都有单一 owner；无同名旧 leaf。
- Site-AI：package primitives、source truth、workflow、authoring 和 runtime 分开；MCP broker、preflight、visibility、Codex、
  template induction 和 process runtime 都按职责拆分。
- frontend/tests：七个 operator feature 与 shared primitive 已分开；所有 PG fixture 消费者已归 integration，subprocess helper
  只有 `tests/helpers/process_targets.py`；CLI、runtime context/frontend/settlement、Site-AI resource、human-label 和混合 PG 测试
  均已按 production owner 拆分。

### 明确保留的单协议模块

`src/aichiver/site_ai/authoring/generation/reference.py` 超过名义 1000 行阈值，但它只拥有一个不可分割的快照协议：
positive-profile source collection、签名 manifest、fail-closed validation 与有界 list/read/search 共用同一组 digest 和
visibility invariant。继续拆分会复制 manifest contract 或引入跨模块状态耦合；该文件不混入独立 runtime/application 职责。

其余超过名义 1000 行的文件也都只保留一个可验证的状态机或信任边界，不是未完成的机械拆分：

- `authoring/agents/codex/turn.py`（1475 行）：单一 fresh/resume turn 状态机；deadline、session identity、attempt ledger、MCP retry、protocol recovery 和 terminal audit 共享同一可变上下文。
- `template_tree/extract.py`（1415 行）：单一 canonical-page 解释器；anchor、scope/iterator/oneof、embedded projection、drift 和 residual 共用同一 cursor/`_ResidualState` 递归扫描。
- `authoring/agents/codex/stream_budget.py`（1245 行）：单一并发持久化 watchdog；rollout offset、session 去重、usage、timeout、checkpoint 和 fail-closed enforcement 共用同一账本锁。
- `authoring/agents/codex/telemetry.py`（1243 行）：单一 value-free telemetry 边界；原始 stdout/stderr/session/command 只在这里投影为有界分类、计数和 usage。
- `authoring/tools/draft_files.py`（1190 行）：单一 dirfd + CAS filesystem 能力边界；list/read/write/patch/delete 共用 canonical path、`O_NOFOLLOW`、digest、配额和 atomic staging 规则。
- `authoring/agents/codex/provider.py`（1091 行）：单一 host-to-isolated Codex 投影边界；allowlist、TOML 复验、URL/header/env 净化和 credential/cache/proxy materialization 必须保持同一策略。原子文件写入已独立到 `private_storage.py`。
- `template_tree/plan.py`（1082 行）：单一模板编译器与 immutable IR；authoring validation、anchor/JSON/volatile/derive/render lowering 汇入同一 exact-source cache。

`generation/reference.py` 当轮最终为 1594 行；除它与上列七个模块外，其余 production Python 文件均不超过 1000 行。该清单不是当前行数或保留要求。

## WP-18B Final Verification

状态：**complete with disclosed environment gaps**。所有数字来自实现冻结后的最终树；skip 与未授权的 opt-in 不计为通过。

| Gate | Result | Notes |
|---|---|---|
| `compileall` and `git diff --check` | passed | `src` 与 `tests` 编译通过；最终 diff whitespace 检查通过 |
| strict non-integration collect | passed | `4038/4615` collected，`577` deselected；`--strict-markers --import-mode=importlib` |
| strict integration collect | passed | `577/4615` collected，`4038` deselected；无 unknown marker/import crash |
| all contract tests | passed | `91 passed` |
| all non-integration tests | passed | `4038 passed, 577 deselected` |
| frontend tests/build | passed | Vitest `40 passed`；TypeScript/Vite production build 成功 |
| integration | partial evidence | `2 passed, 575 skipped, 4038 deselected`；skip 不计为通过 |
| browser isolation | passed | Chromium 与 Firefox replay network-isolation `2 passed` |
| live network/provider | not evidenced | 4 个 `live_network` 用例仅收集；未执行未获授权的 `AICHIVER_LIVE_SMOKE=1`，未运行真实 provider flow |
| fresh DB migration/bootstrap/drift/owner | evidenced | 统一由`AICHIVER_TEST_POSTGRES_URL`创建隔离数据库；schema/readiness不再依赖第二个测试 DSN |
| old path and empty-shim scan | passed | production/tests/scripts/active docs 无旧 module/env path；完整历史清单已移出当前正文 |

WP-17、WP-18A 与 WP-18B 已收口；强制 relayout 主线完成。WP-00 的不可补造 checkpoint 仍保留为过程偏差；PostgreSQL、
真实 provider 与 live-network 是未取得的环境证据，不伪装成通过。learning activation 不在本轮完成定义内，WP-06、WP-07、
WP-16B 仍保持 not activated；当前机制与 activation gates 直接见
`learning-link-value-and-adaptive-frontier-design.md`，不从历史 work package 反推当前合同。
