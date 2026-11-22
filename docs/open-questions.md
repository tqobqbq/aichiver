# 未决事项

本文只保留尚未纳入需求的研究方向。已批准但未实现的工作和已确认的启用规则见
[当前状态与架构债务](current-state-and-architecture-debt.md)，不能转移到本文后当成可选研究。

## 候选发现与主题学习

现行首抓分层、复抓 sweep、页面学习与自动标注见[运行合同](site-ai-package-runtime-contract.md#urldiscoverylearning-与-frontier)。真实数据上的召回、抽样偏差、质量和成本仍待评估。

尚待研究的方向包括多跳探索、日历等 crawl-trap 识别、域名或模板的历史产出率、长期样本追踪和多主题隔离。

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
- package可通过应用DSN、SDK `db`或native client操作任意项目表、访问网络并启动子进程；标准 SDK 模块
  是direct convenience，不是权限边界（详见`docs/site-ai-package-runtime-contract.md`）；
- 普通fetch默认零内容持久化；默认 selected canonical GET 的成功/失败 standard-fetch fact 可以按现行
  `site-ai-package-runtime-contract.md` 结算，但这不是 body 持久化或 transport audit；
- 人工审核必须保留；
- package删除不自动清理业务表。

如果未来要改变这些决定，必须作为新需求更新最高权威文档，不能从残留代码或历史日志反推。
