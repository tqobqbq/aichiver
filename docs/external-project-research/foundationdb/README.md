# FoundationDB

## 基本信息

- 类型：distributed ordered transactional key-value store
- 主线归属：主线 2
- 官网：<https://www.foundationdb.org/>
- 文档：<https://apple.github.io/foundationdb/>
- Features：<https://apple.github.io/foundationdb/features.html>
- Developer guide：<https://apple.github.io/foundationdb/developer-guide.html>

## 为什么纳入

WebArchiver 的 frontier hot queue 需要在十亿级 URL 上按 key 顺序扫描 ready rows，同时又要在 claim 时原子地更新 row、lease、attempt 和 host budget。FoundationDB 的核心模型正好提供一个强对照：有序 key-value keyspace、range read、ACID transaction、MVCC 和 watch。即使 WebArchiver 当前继续使用 SQL 表，也应该按“ordered keyspace + small transactional mutation”的思路约束 hot queue row shape。

## 可借鉴点

- Ordered keyspace 适合把 `shard_id + ready_bucket + ready_at + priority_desc + url_id` 作为可扫描 hot key，而不是靠全表排序或 offset scan。
- Claim 应尽量成为单个小事务：读 ready row，验证 still-ready，写 lease / attempt，更新 row status，并调整 host in-flight。当前 WebArchiver 已在服务层串联这些动作，但还没有数据库级 compare-and-set / row lock。
- Transaction payload 要小。ready row 只应保存 ids、hash prefix、score/status 和 compact evidence；raw URL、payload、完整 decision audit 都不应进入 hot queue value。
- Range scan 与 watch 是不同层次。当前 `claim-preview` / `claim-next` 是 bounded polling；后续如果要 worker push / wakeup，也应保持 bounded key range，而不是全局队列扫描。

## 与 WebArchiver 的差异

- FoundationDB 是底层存储系统；WebArchiver 当前是 PostgreSQL/SQLAlchemy 应用服务，不应为了一个 slice 引入新数据库。
- FoundationDB transaction 可以跨多 key 原子提交；当前 WebArchiver 已在单行 ready-row claim 和 claim-next 候选扫描中使用 `SELECT ... FOR UPDATE SKIP LOCKED`，claim-next 也已把 locked candidate row 交给共享 locked candidate helper，但仍缺少把 claim、visibility timeout 和 row mutation 合成一次数据库事务/SQL 的 atomic dequeue。
- FoundationDB 的 watch 是 key-level notification；WebArchiver 目前没有 worker wakeup protocol，只有 operator/API-driven bounded scans。

## 本轮落地

- ready-queue claim response 现在返回 `frontier_lease_token` 和 `frontier_lease_expires_at`，让后续 worker 可以直接调用 lease renewal 或提交带 token 的 result，而不是再查一遍 lease list。
- 该 token 的原文只在 claim payload 中返回一次；DB 仅在 `frontier_ready_queue.row_key_json.claim` 保存 token hash / prefix、claim expiry、attempt id 和兼容 `claim_marker_id` marker，避免恢复旧 `frontier_leases` 表。

## 后续建议

1. 把 ready-queue claim 从 bounded scan + locked candidate helper 推进到数据库级单事务 dequeue，例如 `FOR UPDATE SKIP LOCKED` 后立刻 conditional `UPDATE ... WHERE crawl_status IN (...) RETURNING`.
2. 把 `run_next()` 的 terminal execution/update body 提取为 shared helper，让 ready-queue claim 可以驱动同一 lease/attempt completion path。
3. 保持 hot row value compact。任何 worker progress、full audit、capture artifact、raw URL 和 AI evidence 都应保存在 append-only attempt / capture / audit 表中。

## 参考资料

- <https://apple.github.io/foundationdb/features.html>
- <https://apple.github.io/foundationdb/developer-guide.html>
