# 持久化密度改造：历史执行与证据摘要

> 状态：**Historical execution record**，主要基线为2026-08-14～15。
> 当前合同：`persistence-density-decisions.md`与`persistence-principles.md`。
> 原577行备份、SQL、benchmark参数、逐阶段清单和命令输出从Git history读取。

## 1. 交付边界

- 只维护fresh PostgreSQL 18与唯一`0001_fresh_schema`；不提供从旧revision的upgrade/backfill/dual-read/write/downgrade。
- 隔离测试库可create/drop/reset；未明确授权不得reset live DSN。
- PostgreSQL major upgrade与Aichiver fresh schema reset是两件事；当轮分别验收。
- 日期性backup路径、SHA-256、cluster版本、表大小和live row count只证明当时环境，不是当前实时状态。

## 2. 已实施的核心合同

### ProjectSecond 与 Capture identity

- 平台时间收敛为32-bit ProjectSecond，epoch固定为`2026-08-01T00:00:00Z`。
- GET/POST Capture使用不同namespace和typed ref；browser wire使用canonical十进制string。
- Capture ID编码finish/slot/duration，普通表不分区；零值合同和边界由codec/DB测试覆盖。

### URL identity 与hot/cold

- 删除`original_url`，统一从domain、scheme、port sentinel与exact path/query重建；IDNA、IPv6、percent escape和query顺序保留identity语义。
- `path_digest`保存完整XXH3-128 UUID，命中后比较exact path并在碰撞时fail closed。
- `get_urls`保存冷identity；`get_url_states`保存score/suppression、processing和fetch facts，减少attempt时WAL与heap rewrite。
- sweep只持久cursor/round facts，不建立per-item marker或持久priority queue。

### Capture graph 与Replay

- GET/POST Capture表分离；高频引用可取消FK但writer/readback graph verifier必须覆盖完整关系。
- history/timemap使用`(url_id,id)` keyset与nearest probe，不全量materialize或COUNT。
- replay未命中不回源；URL和Capture identity必须精确匹配。

### Artifact locator 与初始化

- Artifact ID成为永久physical locator`(file_id << 40) | offset`；不再重复保存file/offset列或sequence。
- `content_key`在一个UUID中编码40-bit size和88-bit XXH3前缀，用于内容identity；命中后不重读整个packfile逐字节确认。
- 一次性bootstrap建立ArtifactFile 0、空Artifact 0和首字节NUL的packfile 0；文件与DB哨兵按exclusive create、fsync、事务和崩溃重试结算。
- locator不支持就地relocation/repack；packfile committed tail、短写、物理截断和容量溢出必须fail closed。
  本地文件与 package/LLM shell 同属可信边界；2026-10-04 精简移除了逐层 inode/fingerprint 重验，
  保留数据库写锁、根事务前 fsync、原子 rename 和不确定提交的业务事实读回。

### Error code 与public wire

- processing/fetch error使用稳定nullable SMALLINT code，wire/API输出string enum；code只能追加不能重排。
- signed/zero ID、Content-Type code、pagination cursor和browser number边界统一收口。

## 3. 代表性PG18 benchmark结果

2026-08-14的CI快档用于相对布局选择，不证明TB级绝对性能：

- URL hot/cold：每attempt WAL约-50.34%，update time约-43.03%；
- XXH3 UUID相对SHA-256 BYTEA：heap+identity index约-14.0%，约-40.96 bytes/URL；
- Capture nearest/history保持index probe，无SeqScan；
- sequence cache与packed Artifact方案分别按当时阶段验证。

2026-08-29 的 expression URL identity 测试中，GET/POST 插入耗时增加约 53%/51%，对应吞吐下降约 35%/34%，超过 15% 门；最终仍持久化 XXH3 UUID。本历史快档不能覆盖后续结论。

## 4. 当轮发布证据

当轮曾执行并记录：

- PostgreSQL 18.6 fresh migration/bootstrap/schema status；
- 旧库custom-format备份、TOC核对和隔离restore drill；
- Artifact 0/packfile 0崩溃重试与幂等bootstrap；
- capture writer/readback/replay、URL reconstruction/collision和public wire定向测试；
- Python、frontend、compileall、diff-check与productization gate；
- live reset后只有bootstrap sentinel和Package 0的clean状态。

这些证据只对应当时树。后续schema删减、frontier learning和standard-fetch实现以现行文档为准。

## 5. 尚未取得的规模与运维证据

- 数据量超过shared buffers的lookup/update与WAL对照；
- 真实cookies/evidence TOAST和压缩样本；
- 10M+与目标上界的长期insert/update/replay负载；
- autovacuum、freeze、reindex和sequence/packfile长期运维；
- TB级未分区表、backup/restore、故障恢复与存储迁移演练；

这些不是当轮功能发布门，但在正式大规模上线前必须单独取得。原列出的 schema fingerprint 债务已在后续重构清理，不再列为规模验证待办。

## 6. 不可逆原则

- fresh schema不承担旧数据兼容；
- URL/Artifact/Capture identity一旦持久化，编码和collision语义不能静默更换；
- 普通runtime不隐式保存content；
- 不为exactly-once增加per-item恢复表；
- 不用日期性benchmark数字替代当前环境验证。
