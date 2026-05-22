# WebArena

## 基本信息

- 类型：realistic web environment benchmark for autonomous web agents
- 主线归属：主线 3，兼顾主线 2 的 benchmark / evaluation
- 项目页：<https://webarena.dev/>
- 论文：<https://arxiv.org/abs/2307.13854>
- 代码：<https://github.com/web-arena-x/webarena>

## 为什么纳入

WebArena 的价值不在于网页抓取吞吐，而在于把 AI web agent 放进 realistic web environment，用明确的 benchmark tasks 和 evaluator 判断任务是否真的完成。WebArchiver 的 AI 生成站点爬虫同样不能只看脚本是否运行成功或 capture 是否返回成功；它需要回答“这个脚本是否保存了目标任务要求的有用信息，并避开模板噪声”。

这正好对应本仓库已经开始建立的 benchmark dataset、trial acceptance、`benchmark_score_summary.pass_rate` 和逐 URL quality expectations。WebArena 提醒本项目继续把 benchmark task 作为一等测试样本，而不是把 success 当成脚本没有抛异常。

## 公开资料里的实现框架细节

- WebArena 提供可部署的网站环境，并在这些环境上定义自然语言任务目标。
- agent 通过浏览器 observation / action 与页面交互，评估侧用任务完成条件判断 functional correctness。
- benchmark tasks 覆盖多类真实网站工作流，而不是单页面抽取样例。
- 结果比较关注 task success / completion rate，适合跨 agent、跨提示词、跨脚本版本比较。

## 与 WebArchiver 的相同点

- 都需要把浏览器动作、页面观察、任务目标和最终结果证据连起来。
- 都需要用 benchmark cases 比较不同生成策略，而不是只保存单次运行日志。
- 都需要把失败样本留下来，便于之后修正 action plan、selector、抽取 schema 或保存策略。

## 与 WebArchiver 的关键差异

- WebArena 是 agent benchmark；WebArchiver 是归档、搜索 frontier 和站点特化抓取系统。
- WebArena 的目标是评估通用 autonomous agent 完成 web tasks；WebArchiver 的目标是生成可审查、可复跑、能保存有用信息的爬虫脚本。
- WebArchiver 还需要 WARC/WACZ 归档证据、topic frontier、template noise 抑制和长期运行中的学习闭环。

## 对本项目的启发

- generated-script benchmark dataset 应继续从“URL 样本列表”升级为 task-level benchmark cases，记录目标、成功条件、期望字段和失败证据。
- 列表 API 需要直接暴露 functional correctness 摘要，让 reviewer 不必从低层 `benchmark_score` 反推任务通过率。
- `benchmark_score_summary.pass_rate` 适合保留为通用评分摘要；同时应增加任务语义更明确的 `functional_correctness_summary.task_pass_rate`。
- failed benchmark tasks 应与 browser action trace、observation、screenshot 或 extraction evidence 关联，帮助判断失败来自导航、登录、selector、正文抽取还是保存策略。
- 不同 generated script version 的晋升应比较 task pass rate、quality gate pass rate 和模板噪声指标，而不是只看成功 capture 数。

## 建议优先借鉴

1. realistic web environment 中的任务级 benchmark 思路。
2. benchmark tasks 作为一等数据集，而不是附属 URL 列表。
3. functional correctness / task completion 作为生成脚本晋升 gate。
4. 用 pass-rate 比较不同 agent / script version。
5. 保留失败任务的 action / observation evidence，支撑下一轮学习和修复。

## 本轮映射到 WebArchiver 的改动

- `application/generated_runs.py` 会从 `evaluation.benchmark_score` 派生 `functional_correctness_summary`。
- `functional_correctness_summary` 包含 `benchmark_task_count`、`passed_task_count`、`failed_task_count`、`task_pass_rate`、`status` 和 `reason`。
- 该摘要与 `benchmark_score_summary.pass_rate` 并存：前者给 reviewer 任务级 functional correctness 视角，后者保留通用 benchmark score 视角。

## 参考资料

- <https://webarena.dev/>
- <https://arxiv.org/abs/2307.13854>
- <https://github.com/web-arena-x/webarena>
