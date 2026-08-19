# 未决事项

本文只保留真正尚未被批准为当前需求的研究方向。fresh Site-AI重构的必做差距记录在
`current-state-and-architecture-debt.md`，不能转移到本文后当成“可选”。

## 候选发现与主题学习

以下方向只有真实数据证明收益后才逐项评审：

- 文本不相关但能通向高价值页面的bridge/tunneling信号；
- 日历、无限query组合等crawl trap检测；
- domain/template历史产出率等聚合特征；
- opt-in且TTL有界的deterministic admission replay trace。

当前FTRL只使用静态结构型页面文本和有限DOM结构。不要为了这些研究预建图表、事件流或通用执行审计。

## 调度规模与外部信号

- WebSub、IndexNow、sitemap `lastmod`等recrawl signal尚未被纳入当前要求；现行重访依赖sweep轮次。
- 约10^5–10^6 domain/plan是容量方向，不是已验证SLA。多进程/多节点调度若未来需要，必须先定义
  claim/leader、故障重复语义和数据库成本。

## 明确不是未决项

以下决定已经确定，不应在实现中等待重新讨论：

- 没有固定trial次数或trial URL配额；LLM决定是否继续修改；
- operation 的普通 deadline/frame 限制由应用配置管理；package 不提供 limits override；
- 不要求manifest、编号crawler/codec配对、逐文件append-only或package版本行；
- 不做旧库迁移/兼容/回填/降级；
- package可通过应用DSN、`ctx.db`或native client操作任意项目表、访问网络并启动子进程；standard context
  是direct convenience，不是权限边界（详见`docs/script-runtime.md`）；
- 普通fetch默认零内容持久化；
- 人工审核必须保留；
- package删除不自动清理业务表。

如果未来要改变这些决定，必须作为新需求更新最高权威文档，不能从残留代码或历史日志反推。
