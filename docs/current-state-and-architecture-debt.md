# 当前状态与架构债务

本文以当前 dirty working tree 为基线，区分已经落地的 as-built 结构与仍未取得的运行证据。目标合同以
`docs/requirements-and-framework.md` 与 `docs/site-ai-package-sdk-design-and-execution-plan.md` 为准；目录 owner 以
`docs/repository-structure.md` 为准。

## 已建立的运行边界

- `0001_fresh_schema` 是唯一 PostgreSQL 18 baseline；ProjectSecond、typed capture/Artifact identity、URL cold/hot split、
  package-owned `crawl_plans`、frontend manifest/retention 和 blacklist facts 已进入 fresh model/migration。
- public `site_package_sdk` 与 host adapter `aichiver_site_package_sdk` 定义 typed request/result、`CaptureRef`、URL state CAS、
  default hooks 和 context protocol；public facade 不依赖平台 runtime/application/db internals。
- `router.route(ctx, url) -> handler`、`lifecycle.prepare/trial`、`periodic.py:TASKS` 和 `frontend.py:handle` 是唯一固定
  package contract。旧 dispatcher、manifest、编号 crawler、兼容 adapter 和双入口不存在。
- `src/aichiver/site_ai/runtime/` 已拆为 protocol、dispatch/worker、execution/governance operation graph、context、settlement、
  recovery、render 和 frontend owner。dispatch 必须取得显式 services factory；默认 execution target 与显式 governance target
  是两个入口，execution child 不导入 candidate/publication graph。
- execution graph 只能读取 accepted/current snapshot；candidate resolver、validation、activation settlement 和 publication
  只存在于 governance graph。application frontier/periodic/workflow 依赖窄 operation/recovery protocol，不构造 concrete worker。
- API lifespan 由 execution、learning、governance、authoring 四个独立 runtime slot 组成。authoring preflight/provider 不可用
  不会拖垮 accepted-package execution；governance 仍可提供事实查询、审核、删除和恢复，并让 generation 明确 unavailable。
- learning slot 当前固定为 `DisabledLearningRuntime`：不加载 model/checkpoint，不调用 production predict/update，不创建
  fast-feedback lane。WP-06、WP-07、WP-16B 未获批准；普通 frontier 继续按 `get_urls.id ASC`。

## 已建立的 ownership

- `composition/` 是唯一 concrete wiring 层；`application/` 已按 archive、artifact storage、domains、execution、learning、
  platform 和 review 分组。显式 archive、replay worker 编排和 database bootstrap 是三个窄 service。
- API 使用 feature routes：archive、Site-AI、tables、learning topic review、通用 human labels 各有明确 owner；pagination、
  route inventory 和 background maintenance 使用职责名，不保留扁平旧模块。
- DB ORM 位于 `db/models/`，schema drift/reset 位于 `db/schema_status/`；migration、bootstrap 和 metadata 使用同一规范入口。
- capture persistence、requests transport、politeness contract/backend/factory，以及 replay lookup/rewriter 都已拆为职责 package；
  execution gate、admission 和 PostgreSQL fence 统一位于 `execution_gates/`。
- `site_ai/package/`、`source/`、`workflow/`、`authoring/`、`runtime/` 各自拥有 primitives、source truth、治理状态机、
  LLM transport 和 accepted execution；`site_ai` 根目录没有业务实现池。
- operator console 采用 `app/ + features/ + shared/`，feature API/types/tests co-locate；后端已建立 owner 目录和独立
  `tests/contract/`，所有 PostgreSQL fixture 消费者已归入 integration，WP-17 的大测试拆分和路径审计已完成。
- 旧 module path、re-export shim、兼容 alias 和 package-root 内部 import 由 contract test 拒绝；结构迁移不为 fresh 项目
  保留历史负担。

这些事实表示结构和聚焦合同已经存在，不等于 production readiness，也不替代 WP-18 最终验证记录。

## 仍需取得的证据

### PostgreSQL 与并发

- unknown-apex admission、same canonical URL insert、score CAS、processing/suppression terminal CAS；
- coordinator leadership、cursor flush/rollover、out-of-order completion 和 COMMIT acknowledgment loss readback；
- periodic version/token、delete/update fence、frontend manifest/readback/retention 和 activation frozen-source crash matrix；
- fresh migration、bootstrap、schema drift、owner/role 与 reset 后重新初始化。

PostgreSQL integration test 因环境未配置而 skip 时只能记为“未取得证据”，不能写成通过。

### Worker、provider 与 browser

- 真实 spawn 下的 partial frame、timeout、失联、process-group reap、callback/root cleanup 和 recovery；
- 真实 Codex/Claude provider 的 preflight、generation、validation feedback、人工审核、activation 与 accepted execution；
- revision placeholder/materialized digest、traversal/symlink、SPA fallback、Origin/CSRF、409/410/503 与 package render/replay
  的 desktop/mobile browser flow。Chromium 与 Firefox 的 replay network-isolation integration 已通过，但这不替代完整 browser flow。

provider、browser 或 live-network smoke 未配置产生的 skip 同样只是未取得证据。disposable process 是清理与结算边界，
不是 hostile-code protection。

### 最终验证

- WP-17/18 的结构门已完成：严格收集规则统一为 `--strict-markers --import-mode=importlib`，PG fixture 只由
  `tests/integration/conftest.py` 拥有，混合 PG/non-PG 测试文件为零；
- 最终执行证据记录在 `docs/code-file-relayout-execution-log.md`：strict collect 共 `4615` 项，其中 `4038` 个 non-integration；
  `4038` 个 non-integration 和 `91` 个 contract 全部通过，
  frontend 40 个测试和 production build 通过；
- integration 的 Chromium/Firefox replay network-isolation 2 个用例通过；其余 575 个因隔离 PostgreSQL test database
  不可用、fresh-schema URL 未配置、provider/cgroup 或 live opt-in 缺失而 skip，均只记为“未取得证据”；
- fresh PostgreSQL migration/bootstrap/drift/owner、真实 provider/browser/live flow 仍是环境证据缺口，不伪装成通过；
- learning activation 未获批准，因此最终门不要求 X/Y、training 或 checkpoint flow，也不得把 dormant code 描述为已启用。
