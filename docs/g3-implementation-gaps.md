# G3 站点爬虫系统：实现缺口核查与落实记录

最后更新：2026-06-03

## 结论

对照 [`g3-final-ai-site-crawler-design.md`](g3-final-ai-site-crawler-design.md) 后，`g3-implementation-gaps.md` 原先列出的 11 个缺口判断是真实的，改进方向也合理；其中缺口 10 原为生产强制 approved Git tag，现已被 `g3-render-unification-and-typed-routing.md` 的 Part B 替换为类型化 router + 编号脚本溯源模型；缺口 11（上线后里程碑 LLM 审查自动执行）已完成实现。

当前代码已按 G3 设计完成主线闭环：LLM 工具箱、LLM 自撰 `change_plan`、多脚本包、平台层 route/render/assert、staging/production 双 stage、refusal 审查展示、frontier 冻结测试、类型化 router 渲染、编号脚本溯源、上线后 LLM milestone review、notes 写入与 Git 审计、自治资源计划与受控 run-once 入口均已落地。原 approved Git tag 运行时校验已被 `g3-render-unification-and-typed-routing.md` 的 Part B 替换为 router + 编号脚本 + Git commit 审查模型。

## 落实状态

| # | 原缺口 | 状态 | 关键实现 |
|---|---|---|---|
| 1 | §4.1 交互式 LLM 工具箱 | 已实现 | `site_ai/tools.py` 定义 apex 受限工具；`ClaudeProvider.generate_spec()` 支持 Responses tool loop；service 注入 DB/storage/archive 上下文。 |
| 2 | §4.3 LLM 写本地/全局笔记 | 已实现 | 生成工具支持 `read_notes`、`write_local_note`、`write_global_note`；production review 的 `update_notes` 也会受控写 notes 并写审计。 |
| 3 | §10 `change_plan` 由 LLM 自撰 | 已实现 | `GeneratedSpecV1.change_plan` 必填；生成/拒绝/rewrite 均使用 LLM plan；包物化缺失 `generated_spec.change_plan` 时失败，不再伪造默认 plan。 |
| 4 | §6.1 平台层 Route assert | 已实现 | 平台按 contract 匹配 route，调用 `assert_known_route()`，并校验 router 返回的脚本必须等于 contract extractor。 |
| 5 | §6.5/§8.1 Trial 用包内 renderer | 已实现 | staging 存入 `record_view` 后经 `router.py` 路由到编号脚本的 `render_url()` 做 render assert，失败冻结并清空 staging。 |
| 6 | §3 多脚本包结构 | 已实现 | route 可声明独立 extractor；物化 `scripts/<route>.py` 并注册多个 `CrawlerScript`；router 按 contract route 返回脚本。 |
| 7 | §13 自治进程运行时 | 已实现到受控单步 | DDL 计划和审批门已落地；DDL 执行显式 env gate；`run_autonomous_once()` 检查 package/apex hold，避免绕过冻结语义。 |
| 8 | §15 refusal 审查展示 | 已实现 | `package_review` 返回一等 `refusal`；前端高亮 refused 状态、理由和建议。 |
| 9 | §12 frontier 冻结端到端测试 | 已实现 | `tests/unit/test_frontier_freeze_site_ai.py` 覆盖 paused apex 不进入 projection/run-next，恢复 active 后可继续。 |
| 10 | §3.2 生产强制 approved Git tag | 已替换 | 该治理点已被 Part B 删除：生产执行、生产 render、审查 preview 不再做 runtime hash/tag 校验；审批保留 DB 状态与 Git commit 审查记录。 |
| 11 | §11 上线后里程碑 LLM 审查 | 已实现 | 生产成功达到 milestone 后自动汇总压缩摘要调用 LLM；支持 `continue`、`freeze_and_rewrite`、`request_human_review`、`update_notes`；notes 更新会刷新 Git 运行 tag。 |

## 设计取舍

- 工具箱允许 LLM 决定生命周期策略，但写表、写 artifact、写脚本文件、写全局 URL 等高风险操作先记录为 `change_plan` intent，经审查后由平台执行，避免生成阶段绕过治理。
- production runtime 不再做 managed-path tree hash / approved tag 校验；运行内容由 `router.py` 指向的编号脚本决定，编号脚本与 router 一起进入 Git commit 审查记录。
- production review 会写 `review_history.jsonl` 和 notes；review 决策后记录 Git commit，不再创建 `approved-review` tag 或更新 `approved_git_tag`。
- 自治进程已实现受控 run-once 与资源隔离入口；长期常驻调度、容器级网络隔离、复杂自有队列策略仍可在成熟站点上继续加强，但不阻塞 G3 主线闭环。

## 验证点

核心验证应至少包含：

```bash
rtk python3 -m compileall -q src/webarchiver
rtk pytest -q tests/unit
rtk pytest -q tests/unit/test_application_import_boundary.py
```

此外，重点回归包括：`test_site_ai_production_review.py`、`test_site_ai_gitops.py`、`test_site_ai_g3_governance.py`、`test_site_ai_site_packages.py`、`test_generated_spec_v1.py`、`test_generated_workflow.py`、`test_claude_provider.py`、`test_frontier_freeze_site_ai.py`。
