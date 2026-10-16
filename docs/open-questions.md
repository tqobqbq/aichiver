# 未决事项

本文只保留尚未纳入需求的研究方向。已批准但未实现的工作和已确认的启用规则见
[当前状态与架构债务](current-state-and-architecture-debt.md)，不能转移到本文后当成可选研究。

## 候选发现与主题学习

页面直接价值、HTML link direct/一跳 expansion 双头、资产分流、主进程唯一 learning singleton、默认完整 helper 的单次
fast selection、普通 admission/fast override 共用 URL persist、自适应 ID-sweep 和持久 round facts 已经确认，不再是未决项；
所有模式共用 fast 路径等机制已落地，实施与验证见[第二轮审计 5.5](2026-09-24-second-simplification-audit-and-decisions.md#55-2026-10-04-按文档实施)。Learning 已确认按对应及前序 Gate 分阶段开放；
当前真实评估尚未完成，policy 保持 disabled，见正式 learning design 与 execution plan。

以下扩展方向只有真实数据证明收益后才逐项评审：

- 多跳/递归 exploration；当前只训练直接子页面的一跳价值；
- 日历、无限 query 组合等专用 crawl-trap 模型；
- domain/template 历史产出率等跨页面聚合特征；
- durable/off-policy link sample 或 admission propensity/audit trace；
- 异构模型进入 production ensemble，而不只是 shadow challenger；
- 多 topic/profile 的模型与调度隔离。

不要为了这些研究预建完整 edge graph、通用事件流、长期 sample ledger 或执行审计。当前 production policy 仍未启用；
机制已接线不等于真实数据收益或 rollout 已证明。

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
