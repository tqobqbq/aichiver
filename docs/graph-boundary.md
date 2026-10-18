# 图能力边界

`src/aichiver/graph/` 当前不存在。不要为“以后可能有用”创建通用 graph package、edge 表或 graph
store；benchmark 输入中的 link graph 也不构成产品持久化需求。

## 当前归属

- 候选发现持久化已准入的 canonical GET URL identity 和 URL state，不另存 admission audit 或 source-target edge；实现位于
  `src/aichiver/packages/context/urls.py`、`src/aichiver/packages/context/packages.py` 和 `src/aichiver/crawl/frontier/`。
- `crawl_plans` 是 package-owned scheduler fact。它的 `(package_id, apex_id-or-NULL, task_name)` identity 表示任务
  所有权和可选 execution context，不是 link graph，也不经过 `router` 的 request dispatcher。
- archive graph 是 capture、URL、request identity、Artifact 和 response metadata 的验证关系；它不等于页面链接图。
- template/codec 关系只属于可选的 `src/site_package_sdk/template_tree/` 算法，不是 package binding 或 route identity。

Capture 的 GET/POST 查询、投影与验证统一由 `src/aichiver/archive/persistence/graph.py` 承担，replay 只适配选择结果，
writer 额外比较本次写入 intent。后续 API 不重新验证同一次查询已保证的 JOIN 等式和字段形状。
归档 URL 列表和 history 先合并、排序、截页，再验证展示条目；只用于判断 has_more 的 lookahead
及落选分支不触发当前页失败，翻到损坏条目所在页时仍报错。
Package render 在同一事务内验证 Capture 并投影 current package 路由，结束事务后只携带普通值调用 Runtime，
不让 ORM 对象跨过 rollback 再触发查询。package 内的 archive read 属于另一个读取边界，仍独立验证。

## 不混用的概念

- **Link graph**：来源 URL、目标 URL、anchor 和发现证据；当前不持久化；
- **Site structure graph**：section、pagination、archive、calendar 和调度拓扑；当前由 package-owned plans 表达；
- **Template graph**：wrapper、hole scope、codec relation、drift 和 route evolution；当前仅是可选算法数据；
- **Capture graph**：显式 archive capture 的 typed URL/capture/artifact 绑定，当前是唯一必须验证的 graph。

只有出现明确产品路径后，才能先在需求中定义一种新图的行、身份、引用、retention、写入者、读取者和 operator view，
再增加 schema。不得以 discovery URL、相同 Artifact bytes 或 `CaptureRef` 猜测 link graph。
