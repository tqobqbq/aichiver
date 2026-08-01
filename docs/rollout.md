# Package 晋升、冻结与重写

本文描述当前 route package 生命周期和事务边界。它不把尚未存在的“恢复上一稳定版本”称为 rollback，也不把 `blocked_trial_quota` 的历史名称解释为真实计数配额；trial URL 数量配额已明确推迟。

## 治理单位

最小治理单位是完整 route package，而不是单个 generated script。package 包含 manifest、router、编号 crawler/codec、可选 plans 和审查证据；编号工件 append-only，router/manifest 是可变指针层。

生成结果先进入 `staging`，在隔离 trial schema 中执行。trial 成功/失败只形成 review evidence，不更新正式 URL、capture 或 domain 成功统计。数据库与 Artifact 隔离细节见 `docs/security.md`。

## 当前状态

`SiteAiPackage.status` 使用：

- `staging`：正在 trial，尚未达到候选门。
- `candidate`：已达到连续成功门，等待人工审核。
- `approved`：人工审核并整体晋升，允许生产执行。
- `finalized`：production review 后人工确认终态。
- `frozen`：trial、断言或 production review 要求停止并检查/重写。
- `refused`：人工拒绝，或旧包已进入重写替代流程。

没有 `active`、`validated` 或 `rolled_back` 状态。`blocked_trial_quota` 也不是 package 或 URL 状态，只是当次 capture/frontier outcome。

```mermaid
stateDiagram-v2
    [*] --> staging
    staging --> staging: success below streak
    staging --> candidate: required success streak
    staging --> frozen: trial or assertion failure
    candidate --> approved: human approve and promote all
    candidate --> refused: human reject
    staging --> refused: human reject
    frozen --> refused: reject or rewrite starts
    approved --> finalized: reviewed human finalize
    approved --> frozen: review requests rewrite
    finalized --> frozen: later human rewrite instruction
```

## 关键转移

| 入口 | 前置 | 结果 | 失败时 |
|---|---|---|---|
| create staging package | materialized package、generation lease 仍有效 | package `staging`、trial `running` | 不发布 package |
| record trial success | codec/record/render 验证通过 | 累计 streak；达到门槛后转 `candidate` | 不直接写 production state |
| record trial failure | runtime/断言失败 | trial `failed`、package `frozen`、pause apex | 保留 compact evidence，事务 fail closed |
| approve candidate | accepted trial、历史覆盖、manifest/files/Git 证明、人工 note | 整体提升 records/files，package `approved`，更新 apex route，激活声明 plans | 任一证明缺失则不晋升 |
| reject | staging/candidate/frozen + human decision | package `refused`，清 staging，commit 后丢弃文件 | DB rollback 时保留文件 |
| production checkpoint | approved success count 达门 | package 仍 `approved`，写 review checkpoint | 不重复打开同一 checkpoint |
| finalize | LLM review 已完成 + human decision | `finalized` | 缺审查证据则拒绝 |
| freeze/rewrite | quality review 或 human instruction | 旧包 `frozen`/`refused`，新包从 `staging` 开始 | pause apex 和相关 plans，保留历史证据 |

## 整体晋升

当前只支持整包晋升：`site_ai/records.py` 的 staging record promotion 与 `site_ai/package_promotion.py` 的文件发布共同组成 promote-all 行为。没有 selected promotion；也不能只挑若干 trial row 后宣称整个 package 已审核。

晋升必须证明：

- trial `acceptance_status=accepted`。
- record identity、Artifact 引用、codec extraction 和 render 均通过。
- package manifest 与磁盘受管文件一致。
- 编号脚本/codec 已记录在 Git，审批基线可重现。
- 人工 `review_note`、review 时间和目标 package 精确匹配。
- 根数据库事务与文件/Git 发布 settlement 的结果可证明；结果未知时保持 gate 关闭并保留 recovery evidence。

artifact namespace 由 package id 和 trial run id 派生。它用于隔离物理 trial bytes，不作为重复数据库字段或 package 版本号。

## `blocked_trial_quota` 的当前含义

当前代码没有按 URL 数量计数的 trial quota。真实阻断原因是 candidate 等待人工审核，或 frozen package 使 apex paused；结果名仍为 `blocked_trial_quota` / `quota_exhausted`。

该 outcome 不落盘为 URL blocked/parking 状态，不创建 trial run，也不写正式 failure；下一次执行重新检查 package/apex 状态。真实 URL 数量配额不是当前实现要求；未来若重新提出，必须作为新需求评审，见 `docs/open-questions.md`。

## 当前不具备的能力

- 恢复上一稳定 package；当前“回滚”只有拒绝旧包并创建新 staging 包的 rewrite。
- rollout record、分范围灰度、自动质量熔断和可配置 failure threshold。
- selected promotion。

这些缺口不能通过新增状态名或文档措辞补齐；已接受或待决定的部分统一记录在 `docs/open-questions.md`。
