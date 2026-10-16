# 数据库表、字段与约束效率审计：历史证据摘要

> 状态：**Historical Audit**，基线为2026-08-24的dirty working tree与PostgreSQL 18.6。
> 最终取舍：`2026-08-27-maximal-schema-and-code-deletion-decisions.md`。
> 现行持久化合同：`persistence-principles.md`、`persistence-density-decisions.md`。
> 原1050行逐表审计、SQL、实验输出和候选方案从Git history读取。

## 1. 审计结论

最大收益不来自“删除全部外键”，而来自高基数行和零consumer索引：

- 两条Capture→Artifact反向索引没有读取者，按`10^11` Capture设计上界约占3.15 TB量级；
- Capture/Artifact冗余字段、控制面死时间戳/统计、latest-Capture缓存写和label重复blob可定向删除；
- GET URL identity与hot state继续分表，避免每次attempt重写冷`path`；
- 低频治理表的必要FK、PK/UNIQUE、NOT NULL和CAS必须保留，尤其Authoring与accepted package可执行完整SQL；
- 热表CHECK只有在decoder先fail closed、收益明确且所有写入者语义可覆盖时才可删；
- 不是所有可推导字段都应删除：必须比较总吞吐、WAL、cache与查询成本。

## 2. 代表性物理证据

当轮PostgreSQL 18.6测量得到的候选收益包括：

| 候选 | 代表性结果 | 后续状态 |
|---|---:|---|
| 删除GET URL heap digest、改expression identity | 约-16.188 bytes/row | durable吞吐门后被否决 |
| 删除POST URL heap digest、改expression identity | 约-16.532 bytes/row | durable吞吐门后被否决 |
| label authority string→有序SMALLINT | 代表性查询约130.429ms→99.377ms | 后续实施 |
| 删除无读取Capture Artifact反向索引 | 设计上界节省约3.15TB | 后续实施 |
| `get_url_states`简单CHECK删除候选 | synthetic bulk UPDATE约4.3%差异 | decoder前置后定向实施 |
| SHA-256 expression identity | 代表性计算显著慢于预计算digest | 否决 |

早期内存临时表中combined expression相对persisted digest只慢约5.5%，因此审计要求在durable真实布局上设硬门再决定。2026-08-29 的正式交替插入测试显示 GET/POST 耗时分别增加 53.14%/50.62%，对应吞吐下降约 34.70%/33.61%，超过 15% 门，WP13 整项回滚；最终继续持久化XXH3-128 UUID并复核exact path。

## 3. 逐域最终方向

- **Proxy/session**：删除未接线的集中持久proxy pool与apex session；保留单次请求显式`proxy_url`。后来的Authoring命名route工具是无状态实验能力，不是被删除的产品持久池。
- **Capture/Artifact**：删除无读取反向索引、无用时间字段和proxy provenance；保留typed graph与writer/readback verifier。
- **URL**：保留`path_digest UUID`、exact path、cold/hot split和identity UNIQUE。
- **Label**：保留human/LLM provenance与`created_at`历史；删除可由blob/header推导的重复字段并重建authority索引。
- **Rate limit**：删除可推导start，duration收敛为整秒，identity按apex+duration；不把请求失败混入页面价值。
- **Blacklist**：最终只保留`apex_blacklist(apex_domain_id)`，启动时一次加载immutable set，不做hot reload/generation polling。
- **Frontend**：registration/retention合并进已有宿主表，减少小表与状态owner。

## 4. 当时为何保留更多 FK

删除FK几乎不减少heap/index字节，却会失去覆盖裸SQL、Authoring DDL/DML、accepted package与operator写入的最后数据库执行点。应用层“先查后写”不能等价替代并发完整性；这是当轮保留边界；2026-09-23 又按“是否另有执行点及 reader 是否 fail closed”删减了低频 FK/CHECK，当前保留理由见[持久化原则](persistence-principles.md#约束边界)。不能用本历史意见恢复已经明确删除的约束。

## 5. 审计规则

1. 先证明字段/索引有无读取者和写入者；
2. 区分业务事实、可推导cache、诊断字段和历史证据；
3. 删除约束前先建立输入/decoder/I/O/并发fail-closed；
4. 高基数布局用durable PostgreSQL、WAL和并发测量，不用纯内存结果定案；
5. 候选审计不具有规范效力，后来决策/执行结果覆盖它。

完整逐表字节、SQL DDL、`pg_column_size`实验、500k/300k行测试和原P0/P1/P2清单从Git history读取。
