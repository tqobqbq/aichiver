# ClickHouse

## 基本信息

- 类型：开源列式 OLAP 数据库
- 主线归属：主线 1 / 主线 3
- GitHub：<https://github.com/ClickHouse/ClickHouse>
- 官方文档：<https://clickhouse.com/docs>
- GitHub stars：约 38,000（截至 2026-05-22）
- 知名用户：Ahrefs（全球最活跃的 web crawler 之一）

## 公开资料里的实现框架细节

- 核心定位是列式存储的 OLAP 数据库，针对大规模分析查询优化。
- Ahrefs 公开披露使用 ClickHouse 存储和查询数万亿行 web crawl 数据，GROUP BY 查询亚秒级响应。
- 主要特性：
  - 列式存储，压缩率高，扫描速度快
  - 向量化执行引擎，充分利用 SIMD
  - MergeTree 系列引擎支持高吞吐写入和后台合并
  - 支持物化视图，实时聚合写入数据
  - ReplicatedMergeTree 支持多副本高可用
- Python 客户端：`clickhouse-driver` 和官方 `clickhouse-connect`。
- 适合事件流写入（append-only）和聚合查询，不适合高频点查和事务更新。

## 与 WebArchiver 的相同点

- 都需要处理大规模 crawl 事件数据（attempt、audit、learning event）。
- 都需要对 frontier 健康状态做实时聚合分析。
- 都面向 10^9 URL / 10^11 capture 量级的数据规模。

## 与 WebArchiver 的关键差异

- ClickHouse 是分析数据库，不适合替换 WebArchiver 的事务性 Postgres（URL 状态、lease、DDL 治理）。
- ClickHouse 不处理 frontier 调度、AI 脚本和 WARC 写入。
- 引入 ClickHouse 增加了基础设施复杂度，需要维护两套数据库。

## 对本项目的启发

- WebArchiver 可以把 `FrontierAttempt`、`LearningEvent` 等 append-only 事件路由到 ClickHouse，减轻 Postgres 分析查询压力。
- ClickHouse 物化视图可以实时聚合 domain-level 抓取成功率、yield 分布等 frontier 健康指标。
- ML feature extraction（用于 learning loop）可以直接在 ClickHouse 上用 SQL 完成，不需要把数据导出到 Python。
- Postgres 保留事务性状态（URL、lease、DDL），ClickHouse 承接分析和监控，职责分离清晰。

## 建议优先借鉴

1. 先在 Postgres 上验证分析查询的性能瓶颈，再决定是否引入 ClickHouse。
2. 设计事件写入接口时保持 ClickHouse 兼容（append-only、无更新），方便后续迁移。
3. 参考 Ahrefs 的公开架构文章，了解大规模 crawl 数据在 ClickHouse 上的 schema 设计。

## 参考资料

- <https://github.com/ClickHouse/ClickHouse>
- Ahrefs ClickHouse 使用案例：<https://clickhouse.com/blog/ahrefs-case-study>
