# Site-AI Package Runtime Implementation History

> 状态：**日期性历史摘要；不具有规范效力**  
> 当前合同：`site-ai-package-runtime-contract.md`  
> 当前实现差距：`current-state-and-architecture-debt.md`

本文压缩原 `site-ai-package-sdk-design-and-execution-plan.md` 中的实施基线、阶段清单和测试快照。完整旧正文保留在 Git history；
现行仓库不再维护一份会与需求、架构和代码同时漂移的 2700 行混合文档。

## 2026-08-18：Fresh Trusted Runtime 决策

该轮从尚未投产的 fresh baseline 出发，选择：

- package 是 fully trusted 应用代码，不再保留 host DB/HTTP capability broker 或 Python runtime sandbox；
- 一个 operation 一个 disposable worker，process boundary 只作状态清理与 result/reap 生命周期；
- 正常 URL 执行固定为 `router.route(ctx, url) -> handler.process_url(ctx, request)`；
- validation 固定为同一 worker/root transaction 中的 `prepare -> trial -> rollback`；
- activation 只执行 frozen reviewed release 的 `prepare`，并与 package/apex/job CAS 同一 COMMIT；
- GET frontier 只保留 pure-ID durable lane，不建 per-URL lease、generation 或通用 operation history；
- periodic 改为 package-owned，使用 plan version + settlement token；
- frontend 改为 source/registration identity 推导的 immutable revision + mutable retention；
- public SDK 使用永久 `site_package_sdk` facade，package 内部文件不进入平台逐文件 registry；
- capture identity统一为 typed `CaptureRef(kind, id)`，browser-facing ID使用 decimal string。

这一轮的详细 rationale、伪代码、旧方案对照和阶段 checklist 已从现行文档删除；需要时从该日期前后的 Git revision读取。

## 2026-08-19：目录与三平面收敛

代码重排将 production owner稳定到：

- `composition/`：execution、learning、governance、authoring四个组合根；
- `site_ai/runtime/`：protocol、worker/dispatch、context、settlement、recovery、render、frontend；
- `site_ai/source/`：accepted source truth和 release；
- `site_ai/workflow/`：generation/review/activation/delete协调；
- `site_ai/authoring/`：provider、agent、MCP、tool和preflight；
- `application/execution/`：frontier/periodic coordinator；
- `db/models/` 与 `db/schema_status/`：fresh ORM和drift owner；
- `aichiver_site_package_sdk/` 与 `site_package_sdk/`：实现和public facade。

强制 relayout主线完成，最终证据统一见 `code-file-relayout-execution-log.md`。WP-06/WP-07 learning activation没有批准，
没有随着机械重排进入production；其候选思路后来由
`learning-link-value-and-adaptive-frontier-design.md` 的正式主线二设计取代。

## Current Runtime Facts Added After the Original Plan

原混合文档冻结后，代码和现行合同继续演进：

- processing和standard-fetch facts拆分；
- CrawlPlan使用 `enabled BOOLEAN`，不再有coded status；
- browser执行面明确分为 `APP_ORIGIN`、`REPLAY_ORIGIN` 和 `PACKAGE_RENDER_ORIGIN`；
- authoring目标改为全库SQL、原packfile direct read、普通candidate文件和阶段终态JSON，但正式generation仍未迁移；
- standard fetch失败语义获得明确实现：selected canonical GET失败可通过fetch-baseline CAS持久化 attempted/error，并与
  processing failure原子结算；caught failure后deferred只写fetch fact。

因此旧阶段清单和旧测试数字不能作为当前实现真相。

## Historical Implementation Sequence

原计划曾按以下依赖顺序组织；这些只解释历史，不是待执行清单：

1. 同步 requirements、operation matrix和fresh schema；
2. 建 public SDK、direct context和disposable worker；
3. 接默认hook、cross-apex admission和Package 0；
4. 接 pure-ID frontier、settlement/recovery和package render；
5. 接 package-owned periodic；
6. 接 revision-addressed frontend/action；
7. 同步 authoring、templates、目录和文档；
8. 收集 PostgreSQL、worker、browser、provider和真实LLM证据。

阶段0～7的核心代码面已经落地，但“代码存在”不等于production proof。阶段8中的真实环境证据仍按
`current-state-and-architecture-debt.md`逐项记录。

## Historical Evidence Boundary

旧文档曾记录 `4430 passed`、`15 passed` 等日期性数字；代码重排日志随后记录另一组最终树检查点。它们只证明对应命令、
对应日期和对应环境，不会随dirty working tree自动更新，也不构成production guarantee。

现行证据规则：

- 当前命令实际运行后才能声称通过；
- PostgreSQL/provider/browser/live-network skip只表示未取得证据；
- unit/contract test不能替代真实transaction、process crash、COMMIT ACK loss或browser flow；
- 文档不再复制滚动test count；
- 备份、restore、benchmark和schema reset细节分别留在其日期性execution log。

## Superseded or Rejected Directions

以下历史方向不应从旧正文恢复：

- host代持DB/HTTP broker和package capability allowlist；
- package runtime独立低权限DB role、UID/GID、namespace、seccomp或egress sandbox；
- `router.run`、dict dispatcher、package `LIMITS`或编号crawler/codec；
- apex-owned periodic或从apex current binding反推task owner；
- per-URL durable lease、frontier generation、priority lane、通用operation history；
- current accepted revision数据库行；
-在线物理删除accepted source/browser tree；
- 无批准的X/Y、fast-feedback和production checkpoint接线；
- 把MCP/JSON/base64 Artifact搬运当作最终authoring数据面。

如果未来重新提出其中任何能力，必须作为新的产品需求重新论证，而不是以“历史方案已经写过”为实施依据。

## Remaining Evidence, Not Remaining Design

当前主要缺口是证据和已确认authoring迁移，而不是恢复旧方案：

- 真实PostgreSQL并发、baseline CAS、COMMIT unknown和role/DDL；
- worker partial frame、失联、process-group reap和root cleanup；
- activation ref/pointer/DB crash matrix；
- frontend真实build、stale revision、Origin/CSRF和desktop/mobile flow；
-真实Codex generation、validation feedback、人工review、activation和current revision execution；
- 将实验中的全库SQL/原packfile/普通文件CLI/阶段JSON合入正式authoring，并删除被取代的数据面。

这些缺口只在 `current-state-and-architecture-debt.md`维护；本文不再叠加新的执行进度。
