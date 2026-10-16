# 极限删减：历史实施与验收摘要

> 状态：**Historical / Completed with evidence limits**。决定见
> `2026-08-27-maximal-schema-and-code-deletion-decisions.md`。
> 原803行WP手册、逐文件操作、命令与回滚步骤从Git history读取。

## 1. 当轮边界

- 项目未上线、当时库内无业务数据，允许重写唯一`0001_fresh_schema`；未明确授权不得reset live DSN。
- 不新增Alembic revision，不写upgrade/backfill/dual-read/dual-write/downgrade。
- 每个schema变更必须同步ORM、migration、bootstrap、schema status、API/frontend fixtures和测试；不能留红灯给下一WP。
- 当时工作树已含其他未提交修改，最终没有强行为每个WP制造独立commit，以测试、schema状态和本记录作为证据。

## 2. Work package 结果

| WP | 结果 |
|---|---|
| 1 | 删除集中proxy运行面、`capture/escalation/`及Capture proxy引用；保留per-request显式`proxy_url` |
| 2 | 删除`proxy_endpoints`、`apex_sessions`两表 |
| 3 | frontend registration/retention合并进宿主表 |
| 4 | 删除控制面死时间戳和统计字段 |
| 5 | 删除两条零读取Artifact反向索引与`artifacts.created_at` |
| 6 | Content-Type code收缩为SMALLINT并保留耗尽fail-closed |
| 7 | label瘦身、source code与human-first authority index |
| 8 | rate-limit window删除可推导start并改整秒identity |
| 9 | latest GET Capture pointer改为state-row锁+`MAX(id)`推导 |
| 10 | decoder先fail closed，再删除5条hot-state CHECK |
| 11 | blacklist改为apex-only FK表与启动immutable singleton |
| 12 | 同步现行持久化/架构/runtime文档 |
| 13 | expression URL identity 因吞吐下降约 35%/34% 超过 15% 门而整项回滚 |

## 3. 当轮 schema 事实

```text
revision      = 0001_fresh_schema
status        = ready
tables        = 20
foreign keys  = 10
CHECK         = 25
table UNIQUE  = 8
explicit idx  = 13
fingerprint   = 919507a122978a30b5742d465543a25738c8102bcb439f43e041accc3126c5d1
```

fingerprint 仅为当时的核对值。2026-08-31 后该机制曾被登记为 Hash 债务，后续已清理；当前 schema 不以该摘要为真相，也不恢复该机制。表、约束与索引数量同样只是历史快照。

## 4. WP9并发证据

Capture writer与label/latest reader统一先锁`get_url_states`，reader持锁后走`get_captures(url_id,id)`索引读取`MAX(id)`并与展示Capture比较。

当轮在PostgreSQL中执行40轮并发竞争：

- reader在writer COMMIT后看到新的MAX(id)；
- stale evidence被拒绝；
- `pg_stat_database.deadlocks`增量为0；
- 删除latest pointer后语义与旧CAS保持一致，减少持续缓存写。

## 5. WP13吞吐门

PostgreSQL 18.6、100,000行×8轮交替中位数：

```text
GET  persisted digest ≈ 728,379 rows/s
GET  md5 expression   ≈ 475,618 rows/s  (-34.70%)
POST persisted digest ≈ 707,796 rows/s
POST md5 expression   ≈ 469,907 rows/s  (-33.61%)
```

旧记录把耗时增幅误写为吞吐降幅；此处已按 rows/s 更正，否决结论不变。两者仍超过 15% 硬门，故恢复`path_digest UUID = XXH3-128(path UTF-8)`、原UNIQUE与exact path复核；最终schema无`md5(path)`expression index或相关major-upgrade REINDEX规则。

## 6. 日期性测试与环境边界

当轮曾取得：

- frontend 47/47与TypeScript/Vite production build；
- PostgreSQL integration在WP13回滚前约461 passed / 6 skipped；
- 回滚后URL identity定向integration 19/19再次通过；
- 全部468个integration tests完成collect/import；
- fresh reset/bootstrap/drift/readiness与clean artifact root productization smoke；
- schema/ORM/migration、URL collision、blacklist、label和rate-limit定向测试。

最后一次环境不允许创建临时CREATEDB/CREATEROLE管理员，因此`2 passed / 466 skipped`不能冒充最终全量重跑。上述数字只证明对应日期的工作树；当前状态看`current-state-and-architecture-debt.md`。

## 7. 回滚原则

- schema WP通过Git/工作树和fresh reset回滚，不建立兼容migration；
- WP13按预先硬门完整回滚，不局部保留；
- COMMIT/DB状态不确定时不从文件或内存猜测；
- live reset必须有明确数据丢失授权和备份/restore计划。

完整文件清单、每WP命令、原diff、DevSpace物理删除限制与端到端smoke流水从Git history读取。
