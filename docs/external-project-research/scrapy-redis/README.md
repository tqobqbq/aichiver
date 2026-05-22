# Scrapy-Redis

## 基本信息

- 类型：开源 Scrapy 扩展，Redis 驱动的分布式 frontier
- 主线归属：主线 2
- GitHub：<https://github.com/rmax/scrapy-redis>
- 官方文档：项目 README
- GitHub stars：约 5,400（截至 2026-05-22）
- 最近活跃：稳定维护

## 公开资料里的实现框架细节

- 核心定位是把 Scrapy 的进程内 frontier 替换为共享 Redis 数据结构，使多个 worker 可以协同抓取。
- 主要组件：
  - `RedisCrawlSpider`：从 Redis 队列拉取起始 URL
  - `RFPDupeFilter`：基于 Redis Set 的全局去重过滤器
  - `RedisSpiderQueue`：Redis sorted set 作为优先级队列，score 决定抓取顺序
- 多个 Scrapy worker 进程共享同一个 Redis 实例，实现水平扩展。
- 去重集合和优先级队列都存在 Redis，worker 重启后状态不丢失。
- score 可以由外部逻辑写入，实现灵活的优先级策略。

## 与 WebArchiver 的相同点

- 都需要多 worker 共享同一个 URL 队列和去重状态。
- 都需要基于优先级（score）决定抓取顺序。
- 都需要 worker 重启后 frontier 状态持久化。

## 与 WebArchiver 的关键差异

- Scrapy-Redis 依赖 Scrapy 框架，不处理归档证据、WARC 写入和结构化保存。
- Scrapy-Redis 的 score 是静态写入的，不包含 WebArchiver 的 topic scoring 和 learning loop。
- WebArchiver 当前用 Postgres 作为 frontier 状态存储；Scrapy-Redis 用 Redis sorted set。

## 对本项目的启发

- Redis sorted set 作为 canonical frontier 的模式可以作为 WebArchiver 高吞吐调度层的参考。
- 全局共享去重 Set 的设计可以补充 WebArchiver 当前基于 Postgres 的去重方案，在热路径上减少数据库压力。
- score-based priority 映射到 WebArchiver 的 `priority` 字段，可以直接用 Redis ZADD/ZPOPMIN 实现 O(log N) 调度。
- 多 worker 共享 frontier 的架构验证了 WebArchiver 水平扩展方向的可行性。

## 建议优先借鉴

1. 用 Redis sorted set 作为热路径调度层，Postgres 作为持久化和审计层。
2. 把去重过滤器从 Postgres 查询移到 Redis Set，降低调度延迟。
3. 参考 score 写入机制，把 topic scoring 和 branch yield 结果映射为 Redis score。

## 参考资料

- <https://github.com/rmax/scrapy-redis>
