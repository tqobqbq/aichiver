# 图能力边界

`src/webarchiver/graph/` 当前不存在（does not exist）。不要为“以后可能有用”创建通用 graph package、edge 表
或 graph store；benchmark 输入中的 link graph 也不构成产品持久化需求。

## 当前归属

- 候选发现写入 `get_urls` 的 URL 身份与准入分，不保存 source-target edge；诊断属于
  `src/webarchiver/candidate_discovery/` 和 `src/webarchiver/application/frontier*.py`。
- 主动计划的调度拓扑属于 apex-owned `crawl_plans` 和 package `router.run` 的逻辑 request，不依赖发现边。
- template / codec 关系只属于可选的 `src/webarchiver/site_ai/template_tree/` 算法，不是平台 package binding。
- package workflow、审核与发布属于 `src/webarchiver/site_ai/{workflow_*,review_workflow,package_*}.py`；
  `src/webarchiver/route_packages/` 只负责通用运行 gate 和准入。

同批 canonical URL 去重只是身份处理，Artifact 的相同字节复用只是 payload identity；两者都
不能被解释为持久 link graph 或页面正文去重。

## 未来准入条件

以下概念不得混成一个通用模型：

- Link graph：来源 URL、目标 URL、anchor 和发现证据；
- Site structure graph：section、pagination、archive、calendar 和调度拓扑；
- Template graph：wrapper、hole scope、codec relation、drift 和 route evolution。

只有出现明确产品路径后，才能选择其中**一种**图，并先在权威需求中定义：必须持久化的行、
身份与引用约束、retention、写入者、读取者、operator view，以及为什么现有事实无法表达它。
这些问题未确定前，不创建 `src/webarchiver/graph/`。
