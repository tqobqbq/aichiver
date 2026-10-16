# Site-AI Package Runtime 实现沿革

本文只解释历史变化，不定义现行接口或待办。当前执行边界见
[Runtime 合同](site-ai-package-runtime-contract.md)，实现差距与证据见
[当前状态](current-state-and-architecture-debt.md)。完整旧方案和测试快照保留在 Git history。

## 2026-08：Fresh Trusted Runtime

这一轮确定 package 是完全可信的应用代码，不为它建立低权限数据库角色、Python sandbox 或 capability allowlist。
同时确立 typed `CaptureRef(kind, id)`、package-owned periodic、Git exact source review，以及
validation 的 `prepare → trial → ROLLBACK` 和 activation 的 `prepare` 与发布事实同事务提交。

当时的运行入口是 `router.route(ctx, url)` 返回 handler，每次 operation 使用 disposable worker；
这些执行方式后来被驻留 Cell 和直接返回结果的 Router 取代。旧 `composition/`、`site_ai/` 和独立 SDK
实现层的目录表同样只属于当时的布局，现行目录见 [仓库结构](repository-structure.md)。

旧实施记录还曾记载：selected canonical GET 的 fetch 失败可通过 fetch-baseline CAS 保存 attempted/error，
并与 processing failure 原子结算；caught failure 后 deferred 只写 fetch fact。后续 Cell 重构曾将失败写入
package 根事务，导致未捕获异常时一起回滚。2026-10-04 用户确认保留独立保存与四字段 baseline CAS 的要求；
本轮已恢复为完整 Cell 响应携带确认失败、宿主独立结算，边界详见 [Runtime 合同](site-ai-package-runtime-contract.md)。

## 2026-09：驻留 Cell 与直接 Authoring

[重构决定与执行方案](2026-09-03-site-ai-runtime-refactor-decisions-and-execution-plan.md)
将普通执行统一为一个应用拥有的 `PackageRuntime`：每个 package 的 Router、Frontend、Periodic 共用
驻留 Cell，入口为 `router.select(url, function_name, kwargs, ctx)`。生命周期 validation/activation
继续使用一次性进程。package 数据与宿主 processing/schedule 分两次提交，恢复读取各调用处已有的业务事实。

正式 Authoring 已接入完整 SQL、原 packfile、普通 candidate 文件、终态 JSON 和宿主 validation/repair。
早期文档中的“尚待把实验数据面迁入正式 generation”已不再是当前缺口。
生产 notes 的 AUTO/MANUAL 与实验控制器管理的轮次 baseline 是两个不同流程，见
[Authoring 实验计划](site-ai-authoring-cli-progressive-disclosure-plan.md)。

## 2026-10-04：简化修订

[第二次精简审计](2026-09-24-second-simplification-audit-and-decisions.md)记录了新的决定和各阶段状态。
其中已完成的修订包括 Package 0 revision 固定为 `deployment`、Codex adapter 直接运行本机 CLI、
adapter/model/effort 启动时固定，以及 term 审核不确定 COMMIT 后的词表读回与发布。
随后实施的 frontend 改造删除 release manifest 与保留期，URL 直接使用 current source revision；导出、验证和 Runtime
统一使用 `RuntimeSnapshot`。其 current-only 发布与恢复合同见[发布流程](rollout.md)。

本次文档核对中，用户另行确认 fast feedback 在所有 Learning 模式统一使用，训练开启时才额外将快速抓取的 Y
与内存 X 匹配；本轮已分离 fast URL 与可选训练证据，移除 `policy.updates` 对 fast 调度的限制。
Runtime 同时收为一个 `DirectOperationContext`，每次 operation 缓存首次有效 lineage，并以固定方法表派发父进程 RPC。

## 2026-10-04 至 10-07：每 run 进程与常驻 Cell

[并行脚本与统一 RPC](2026-10-04-parallel-script-rpc-design.md)曾改为每 run 一个独立进程、同 package 可并行，
并以宿主 register、SDK expose 统一接口。2026-10-07 实测每 run 进程开销 129–153 ms 后，用户决定回到每个 package
一个常驻 Cell、FIFO 与 LRU 软目标，并去掉 ctx，见[常驻 Cell 运行时](2026-10-07-resident-cell-runtime-design.md)。
统一 RPC、宿主唯一持有资源与事务语义沿用。

历史测试数字只证明相应日期、命令和环境，不能视为当前 working tree 的验证结果。单元测试也不替代
真实数据库、进程崩溃、浏览器流程或模型实验。本文不重复维护测试计数、验收门或实施待办。
