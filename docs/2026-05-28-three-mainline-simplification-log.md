# Three Mainline Simplification Log

本文保留三主线精简后的当前结论，不再把已删除的中间设计当成长期历史清单维护。schema 真相以 `src/webarchiver/db/models.py` 和 `migrations/versions/0099_final_schema.py` 为准。

## Current Mainlines

1. **Wayback-like 保存主线**：capture 保存 URL、artifact、capture facts 和 replay lookup。正文搜索索引、短生命周期网络响应复用和额外 payload digest lookup 不保留。
2. **Topic frontier 主线**：`FrontierRunner` 从 URL/domain/topic state 投影 runtime candidates，批量补充进程内 URL id 队列，执行时重新解析一个候选，并把事实写入 `frontier_attempts`。短期执行控制不落盘。
3. **AI 站点 crawler 主线**：generated workflow 生成、注册和试跑脚本；站点 crawler registry 和 payload facts 落盘；schedule worker 直接扫描 due crawler rows。

## Durable Schema Decisions

- 保留 codebooks：`scheme_codes`、`request_method_codes`、`content_type_codes`。
- 保留 replay URLKEY lookup：`replay_urlkey_capture_index`，用于 URL key + capture timestamp 查找。
- 保留 compact graph：`topic_link_edges` 聚合 source/target edge features，不维护单独 raw link event 表。
- 保留 generated crawler registry/payload rows，schedule worker 直接扫描 due crawler rows。
- 保留 route package trial facts，不维护单独 URL parking rows。

## Runtime-Only Decisions

- 网络资源不跨请求、跨 worker 暂存；需要时重新请求。
- 内容正文搜索不建 durable document table。
- Frontier 下一步选择通过进程内 URL id 队列和 runtime projection 计算；短期 wait/fairness/pacing 只存在内存中。
- Background maintenance 只运行进程内 runtime queue refill 和 due scan，不恢复内部持久队列或 notification lifecycle。

## Cleanup Result

本轮精简的标准是：没有产品级长期价值的协调状态不建表；没有当前调用方的 helper 不保留；不为了兼容已删除 schema 保留 wrapper、fake row 或兼容响应。当前原则集中记录在 `docs/persistence-principles.md`。
