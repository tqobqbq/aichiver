# 图能力边界

`src/aichiver/graph/` 当前不存在（does not exist）。不要为“以后可能有用”创建通用 graph package、edge 表或 graph
store；benchmark 输入中的 link graph 也不构成产品持久化需求。

## 当前归属

- 候选发现只写 canonical GET URL identity、准入结果和 URL state，不保存 source-target edge；实现位于
  `src/aichiver/site_ai/runtime/context/urls.py`、`runtime/context/packages.py` 和 frontier application。
- `crawl_plans` 是 package-owned scheduler fact。它的 `(package_id, apex_id-or-NULL, task_name)` identity 表示任务
  所有权和可选 execution context，不是 link graph，也不经过 `router` 的 request dispatcher。
- archive graph 是 capture、URL、request identity、Artifact 和 response metadata 的验证关系；它不等于页面链接图。
- template/codec 关系只属于可选的 `src/aichiver/site_ai/template_tree/` 算法，不是 package binding 或 route identity。

## 不混用的概念

- **Link graph**：来源 URL、目标 URL、anchor 和发现证据；当前不持久化；
- **Site structure graph**：section、pagination、archive、calendar 和调度拓扑；当前由 package-owned plans 表达；
- **Template graph**：wrapper、hole scope、codec relation、drift 和 route evolution；当前仅是可选算法数据；
- **Capture graph**：显式 archive capture 的 typed URL/capture/artifact 绑定，当前是唯一必须验证的 graph。

只有出现明确产品路径后，才能先在需求中定义一种新图的行、身份、引用、retention、写入者、读取者和 operator view，
再增加 schema。不得以 discovery URL、相同 Artifact bytes 或 `CaptureRef` 猜测 link graph。
