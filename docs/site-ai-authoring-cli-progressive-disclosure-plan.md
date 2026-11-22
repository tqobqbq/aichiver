# 主线三：Site-AI Authoring 实验操作计划

本文记录实验方法和操作者命令。产品契约以
[重构决定与执行计划](2026-09-03-site-ai-runtime-refactor-decisions-and-execution-plan.md)、
[Runtime 合同](site-ai-package-runtime-contract.md)为准。

2026-09 的代码重构已接入通用 `AuthoringService`、Codex adapter、冻结输入和 Operator HTTP 驱动。
2026-10-12 开始以当前代码执行真实 CLI 实验，过程和逐轮结论见本机
`local_experiments/site_ai/pixiv/experiment-20261012.md`（Git 忽略）。
历史轮次和单元测试不能代替当前实现的真实站点、质量或成本验收。

## 目标与角色

实验检验模型能否从普通归档和现场证据推导实体、身份、关系、版本、分页与存储行为，生成可维护的完整 package。
Generator 负责 Discovery、candidate 和 validation repair；宿主负责 Git、真实 lifecycle validation、工作流和资源回收；
人工审核决定是否接受 exact candidate commit。单站 evaluator 提供实验质量信号，不能替代正式 validation。

实验控制器读取完整过程、候选、结果和当前代码，分别判断应修改 Prompt、工具、宿主代码还是共享 notes。
这项控制逻辑只在 `local_experiments/site_ai/`，不进入生产 AUTO/MANUAL notes 流程。

## 模型与配置

本轮实验只比较以下模型矩阵；这不是 provider 模型目录的通用限制：

| CLI | 原生 model ID | effort |
|---|---|---|
| Codex | `gpt-6-luna` | `xhigh`、`max` |
| Codex | `gpt-6.1-sol` | `xhigh`、`max` |
| `claude1` | `claude-haiku-5-5`（Haiku 5.5） | `xhigh`、`max` |
| `claude1` | `claude-sonnet-5-5`（Sonnet 5.5） | `xhigh`、`max` |

实验入口默认为 Haiku 5.5/max，从小而快的组合开始，依据真实质量选择后续组合。
这个起点不构成已验证的产品默认。Provider 故障不触发隐式模型降级。

生产启动配置仅用于初始化持久 LLM profiles 与场景策略，不覆盖已有保存值；之后的选择通过 Console/API 更新。
新的 attempt 使用所选配置，同一 attempt 的后续 turn 续接原 session，并保留 checkpoint 中冻结的实际配置。
每个 turn 使用本机 CLI、认证与所选 provider transport，时间预算 18000 秒（5 小时），不向模型披露截止时间；不设工具、token 或累计生成预算。
Codex 使用匿名隔离 CODEX_HOME；Claude 使用独立 CLAUDE_CONFIG_DIR 和 safe-mode，ultracode=false，
保留内置工具与网络搜索，排除额外项目指令、历史、hooks 和用户插件。不同轮次不继承 CLI 会话。

实验 round 在入口冻结配置、完整 Prompt、当前源码/SDK/工具/文档、初始数据和 GLOBAL_NOTES baseline。
Discovery、authoring 和 repair 使用同一轮冻结值。改变这些实验变量应准备新 round。

## 输入与比较边界

Generator 使用正式应用 DSN 和完整 SQL、原始 packfile、普通 candidate、shell/Python、网络及显式 proxy route。
初始数据库行和 packfile 会保存为只读实验基线；运行期间正式数据库、新 capture 和 artifact 仍是可变业务数据。
它们不被替换为 disposable database。包内 SQL、网络或文件副作用可能在 package review 前发生。

冻结源码是真正的模型只读输入，不只是报告副本。Generator 不读取前轮 candidate、输出、evaluator 答案、失败分析或本实验目录。
初始 URL/Capture 只是已有观察，不代表网站覆盖清单。模型先读
[quickstart](site-ai-authoring-quickstart.md)，再按问题读取作者指南、SDK、Package 0 和窄源码。
这两份模型可读指南保持站点中立；模型矩阵、轮次和下面的站点操作命令留在本操作者文档。

## 准备与运行一轮

下列命令从仓库根目录执行，路径占位符应替换为实际绝对路径，round ID 必须尚未使用。
先独立完成选定实验部署的 fresh schema、bootstrap 和初始 capture。Pixiv 输入配置位于
`local_experiments/site_ai/pixiv/topic-profile.json`；初始 capture 使用正式 `serve` 配合 `seed-topic` 或 `archive-url`。
准备快照前停止该 serve，并沿用相同数据库、package store 和 artifact 目录。
`--prepare` 本身不重置数据库、不迁移 schema、不抓取种子，也不调用模型。

```bash
rtk proxy env AICHIVER_APP_ORIGIN=http://localhost:8000 \
  python3 -m local_experiments.site_ai.pixiv.run_round \
  --prepare --round-id example-round \
  --external-root /absolute/experiment-root \
  --adapter claude --model claude-haiku-5-5 --effort max \
  --turn-timeout-seconds 18000 \
  --proxy-url http://127.0.0.1:20171
```

准备结果包含 `round_config` 的实际路径。该配置在仓库外保存本轮部署环境，权限为 `0600`；不要提交该文件。
操作者报告、冻结源码与 candidate 位于 `local_experiments/site_ai/pixiv/rounds/example-round/`，轮次产物继续由 Git 忽略。

在终端一启动本轮唯一应用 owner：

```bash
rtk proxy python3 -m local_experiments.site_ai.serve_round \
  /absolute/experiment-root/example-round/round-config.json \
  --host :: --port 8000
```

启动器使用冻结源码和 `[::]` 双栈监听；应用工厂复用正式 lifespan，在 resident coordinator 启动前绑定冻结输入。
它取得同一 deployment leadership，持有唯一 `AppResources` 和 `PackageRuntime`；不要同时启动另一个普通 serve。

在终端二通过 Operator HTTP 提交并查询本轮：

```bash
rtk proxy env AICHIVER_APP_ORIGIN=http://localhost:8000 \
  python3 -m local_experiments.site_ai.pixiv.run_round \
  --round-id example-round --external-root /absolute/experiment-root \
  --poll-seconds 3000
```

客户端认证使用部署的 `AICHIVER_OPERATOR_AUTHORIZATION`。准备时的环境决定本轮配置；运行驱动不会用新命令行模型值覆盖已冻结输入。
驱动只提交一次 job，随后查询状态并下载 exact candidate，不能在本地创建 Runtime。
等待超时保留服务端任务，可继续查询；写请求响应丢失时先检查服务端事实，不盲目重新提交。

普通 select/create/reuse/change 先运行真实 Discovery，catalog 为空也一样；显式 repair 已知目标，跳过 Discovery。
每次 authoring 调用只执行一个 turn，宿主验证其 Git commit，再把可操作反馈交给下一 turn。
最终状态使用正式九状态工作流：

```text
queued → generating ⇄ validating → awaiting_review → publishing → succeeded
终态还包括 failed、cancelled、rejected；modify 回到 generating。
```

`awaiting_review` 表示候选已提交审核，不表示已接受或上线。完成实验评价和人工决定后，才运行明确的接受命令：

```bash
rtk proxy env AICHIVER_APP_ORIGIN=http://localhost:8000 \
  python3 -m local_experiments.site_ai.pixiv.activate_round \
  --round-id example-round --external-root /absolute/experiment-root \
  --accept-candidate --max-publication-seconds 300 --poll-seconds 1
```

该工具通过 HTTP 审核并等待发布，随后可调用正式 capture/run-topic 做有界观察；它不绕过审核或建立第二个 Runtime。
其他 evaluator/激活选项以各命令的 `--help` 为准。

## Notes：生产与实验各自的规则

生产共享文件是 `scripts/site_packages/knowledge/global-notes.md`。每个正式 authoring turn 从最新共享文本创建可写
`GLOBAL_NOTES.md`，并在开始时读取模式：AUTO 在 turn 结束后直接原子覆盖有变化的全文，包含 provider 失败后的有效草稿；
MANUAL 只提供独立文本 diff 和人工 approve/reject。两者都不依赖 package review、validation 或 activation。
没有应用层文本上限、SHA、版本历史或 merge；并发按最后一次原子替换获胜。

实验开始时从源码共享文件的最新审核版初始化并冻结 notes baseline，不能机械清空，也不每轮恢复固定历史基线。
轮内草稿在各 turn 之间累积，失败和取消也留存。轮末以最终笔记为输入，对比本轮初始值，并依据全部证据审核整份内容。
不符合泛化要求的语句先在实验目录记录原文及理由再删除，保留合格的新增经验，按需合并、纠错；不要求为产生差异而重写正确内容。
审核后的完整笔记写回源码共享文件，作为下一轮 baseline；原始最终笔记、差异、删除记录与审核依据独立归档。原始草稿不能未经审核直接继承。

```bash
rtk proxy python3 -m local_experiments.site_ai.global_notes_controller \
  prepare local_experiments/site_ai/pixiv/rounds/example-round \
  --workspace /absolute/controller-workspace
```

把生成的 `prompt-controller.md` 交给独立控制器完成审阅。它输出完整 `global-notes.md`，并把应修改 Prompt/工具/代码的事项写入
`decisions.md`。确认结果后应用下一轮 baseline：

```bash
rtk proxy python3 -m local_experiments.site_ai.global_notes_controller \
  apply /absolute/controller-workspace/global-notes.md
```

笔记只保留跨站或同类站点可复用、尚未被正式文档表达的经验；不保存本站 URL、ID、字段答案、候选代码、结果排名或轮次叙事。
轮末对 notes 和 prompt 一起判断泛化性：不仅去掉站点名称，还必须能指导其他站点、其他同类错误的判断。
避免只围绕已出现的错误追加细枝末节的修补；提炼宽泛但可执行的原则，并把工具、流程和宿主缺陷交给对应层处理。
实验最终选定的 baseline 成为上线初版 notes，此后使用生产 AUTO/MANUAL。

## 证据与完成门

宿主每个执行保存 `events.jsonl`、`session.json`、完整 `prompt-*.md` 与请求引用；checkpoint 合并结构化结果和每 turn 的 `TurnMetrics`，详见 [调度与恢复](llm-job-scheduling.md)。
实验报告按 job 读取各会话最终的 `turns` 列表，不把反复轮询所得累计指标重复相加。
报告记录配置、时间、token、工具计数、候选/validation/evaluator 结果及未完成事项。
使用已有 Git commit 和数据库 ID，不新增装饰性 digest 或另一套持久 round 状态机。

评价至少区分：实体与身份建模、源原生版本与删除、正文/media、增量抓取、存储重复、实际消费者所需的 periodic/frontend，
以及可维护性和成本。Provider、网络、宿主或 evaluator 故障记为基础设施未完成，不能直接归为模型质量失败。

当前回归入口：

```bash
rtk proxy python3 -m pytest \
  tests/unit/authoring tests/unit/infra/process local_experiments/site_ai
```

这些测试覆盖持久配置选择与 checkpoint 会话续接、空 catalog Discovery、实验轮冻结输入、notes、HTTP 驱动、超时/取消与进程清理。
模型比较结论仍须由重构后的真实实验补齐。
