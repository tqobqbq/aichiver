# Frontier Ready Queue Topic-Aware Claim Ordering

日期：2026-05-22

## 1. 背景

### 1.1 当前实现

`FrontierReadyQueue` 是 frontier 调度的热队列层，由 `sync_frontier_ready_queue_item()` 从 `RuntimeFrontierItem` 投影写入，由 `claim_next_frontier_ready_queue_item()` 顺序取出。当前 claim 排序键为：

```
shard_id ASC, ready_bucket ASC, ready_at ASC, priority_desc ASC, url_id ASC
```

`priority_desc` 来自 `TopicFrontierState.priority_score`，是预计算的复合分。

### 1.2 已识别缺口

`RuntimeFrontierItem` 在 sync 时已携带 `topic_hit_score` 和 `branch_yield_score`，但 `sync_frontier_ready_queue_item()` 只读取 `item.hints.priority_hint` 写入 `priority_score`。结果是：

- 同一 ready bucket 内，主题相关性高的 URL 与低的 URL 只能靠 `priority_desc` 区分。
- `priority_desc` 是 `TopicFrontierState` 上的一个综合预计算分；它未必与最新 `topic_score + branch_yield_adjustment` 同步。
- 一旦 ready row 写入，主题相关性证据就从 ready queue 路径上完全消失，operator 也无法在不展开 `row_key_json` 的情况下观察 ready 集合的主题分布。

这违背了 synthesis doc（`docs/2026-05-16-external-research-synthesis-and-decisions.md`）"调度质量依赖主题命中"的核心判断。

## 2. 目标

让 ready queue 的 claim 顺序在保留 shard / ready_bucket / ready_at 公平性的同时，优先选择主题相关性更高、branch yield 更高的 URL，并把这两个信号作为可观察的独立列保留在 `frontier_ready_queue` 上。

## 3. 非目标

- 不引入 ML 训练、bandit 调度或 OPIC 评分。这些保留为后续方向。
- 不改变 `TopicFrontierState.priority_score` 的语义或 frontier projection 的排序逻辑。
- 不改变 reconciliation、stale lease reclaim 或 SQS-style visibility timeout 行为。
- 不改变 worker lease 或 ready-queue claim locking 协议。
- 不返回 raw URL 或 raw topic context。

## 4. 设计

### 4.1 Schema 变更

`frontier_ready_queue` 新增两列：

| 列名 | 类型 | 默认 | 含义 |
|---|---|---|---|
| `topic_score_bucket` | Integer NOT NULL | 0 | `min(10, max(0, int(topic_hit_score) // 10))`，把 0-100 的主题分映射到 0-10 桶 |
| `branch_yield_score` | Integer NOT NULL | 0 | `int(round(branch_yield_score or 0))` |

均为整数，避免浮点等价比较带来的索引顺序不稳定。分桶到 0-10 可控制热点列基数，让 PostgreSQL B-tree 顺序扫描在 claim 路径上保持紧凑。

新增复合索引 `ix_frontier_ready_queue_topic_claim_ordering`：

```
(shard_id ASC, ready_bucket ASC, topic_score_bucket DESC, branch_yield_score DESC, ready_at ASC, priority_desc ASC, url_id ASC)
```

旧索引 `ix_frontier_ready_queue_claim_ordering`（如存在）由迁移替换。如果原索引名不存在则不删除。

### 4.2 Sync 路径变更

`FrontierRunner.sync_frontier_ready_queue_item()` 在 INSERT 与 UPDATE 分支都写入新列：

```python
row.topic_score_bucket = _topic_score_bucket(item.topic_hit_score)
row.branch_yield_score = _branch_yield_score_int(item.branch_yield_score)
```

`_ready_queue_topic_score_bucket()` 和 `_ready_queue_branch_yield_score()` 是模块内私有 helper，定义如下：

- `_ready_queue_topic_score_bucket(score: object) -> int`：`None`、bool、NaN 或非数字返回 0；数值先 clamp 到 `[0, 100]`，再 `// 10`，clamp 到 `[0, 10]`。
- `_ready_queue_branch_yield_score(score: object) -> int`：`None`、bool、NaN 或非数字返回 0；否则 `int(round(score))`，clamp 到 PostgreSQL `INTEGER` 范围 `[-2_147_483_648, 2_147_483_647]`。

注意：现有 `_topic_score_bucket()` (frontier.py:229) 返回字符串桶（如 `"0-24"`），用于 `topic_calibration_drift_profile` 等诊断；新 helper 故意取不同名字，避免与之冲突。

新列不进入 `row_key_json`——它们是稳定的关系列，避免 JSON 重复存储。

### 4.3 Claim 排序变更

`claim_next_frontier_ready_queue_item()` 排序变更为：

```python
.order_by(
    FrontierReadyQueue.shard_id.asc(),
    FrontierReadyQueue.ready_bucket.asc(),
    FrontierReadyQueue.topic_score_bucket.desc(),
    FrontierReadyQueue.branch_yield_score.desc(),
    FrontierReadyQueue.ready_at.asc(),
    FrontierReadyQueue.priority_desc.asc(),
    FrontierReadyQueue.url_id.asc(),
)
```

`frontier_ready_queue_claim_preview()` 使用同一排序键，让 operator 看到的预览顺序与实际 claim 顺序一致。

### 4.4 公平性与饥饿保护

- `ready_bucket` 仍是排序键的第二位，因此低主题分 URL 不会被新到达的高主题分 URL 无限期插队——它们仍按 5 分钟 ready bucket 推进。
- 在同一 ready bucket 内主题分桶 DESC 排序时，低主题分 URL 可能等待到下一个 ready bucket，但这是 desired behavior：当前 bucket 内有更值得 claim 的候选。
- `topic_score_bucket=0` 与新加入的 `topic_score_bucket=0` URL 之间不会发生 topic_score_bucket 相对顺序变化，保留 ready_at FIFO。

### 4.5 兼容性

- 已有 ready row 在迁移后默认值为 0。下次 `sync_frontier_ready_queue_item()` 调用会用真实值刷新。
- `FrontierStrategyDescriptor` 不变。
- `reconcile_frontier_ready_queue()` 不变；它只检查 stale/suppressed 状态。
- `claim-next` / `run-next-from-ready-queue` / worker tick 路径继承新排序，无需独立改动。

### 4.6 可观察性

`row_key_json.claim_ordering_evidence` 增补字段（仅在 sync 时写入）：

```json
{
  "topic_score_bucket": 7,
  "branch_yield_score": 12,
  "topic_aware_ordering_profile": "frontier-ready-queue-topic-aware-claim-ordering-v1"
}
```

这让 operator 在不读关系列的情况下也能从 row_key_json 看到主题排序证据。`limitations` 字段保留：`bucketed_topic_score_only`、`not_runtime_recompute_at_claim`、`not_replacement_for_priority_score`，避免误把分桶证据当作运行时主题学习信号或 priority_score 的替代。

## 5. 测试策略

新增/修改的单元测试都通过 `tests/unit/test_application_frontier_and_execution.py` 与 `tests/unit/test_frontier_runner.py`（如存在），覆盖：

1. `sync_frontier_ready_queue_item` 在新行上写入正确的 `topic_score_bucket` 与 `branch_yield_score`。
2. `sync_frontier_ready_queue_item` 在更新已有行时也刷新这两列。
3. `topic_hit_score=None` 与负值 / >100 的边缘值会被 clamp 到 `[0, 10]`。
4. `claim_next_frontier_ready_queue_item` 在同 shard / ready_bucket 内优先返回更高 `topic_score_bucket`。
5. `topic_score_bucket` 相同时优先返回更高 `branch_yield_score`。
6. 两者都相同时回退到 `ready_at → priority_desc → url_id` 既有顺序。
7. claim preview 顺序与 claim 顺序一致。
8. `row_key_json.claim_ordering_evidence` 包含新 profile 与 limitations。

迁移测试：`tests/unit/test_alembic_version_table.py` 验证迁移线性。

## 6. 范围确认（Self-review checklist）

- 占位符：无 TBD。
- 内部一致：sync 写入、claim 读取、preview 读取使用同一组列与同一排序键。
- 范围：单一改动，不与其他 frontier 工作流冲突；适合一个实现 plan。
- 二义性：`topic_score_bucket` 的 clamp 边界、NaN 处理、negative score 处理都已显式说明。

## 7. 不在本设计中的后续方向

- OPIC / MAB-style 在线 priority 学习（参考新增的 `docs/external-project-research/opic/` 与 `docs/external-project-research/mab-adaptive-scheduling/`）。
- ClickHouse-style 列存 attempt 归档（参考 `docs/external-project-research/clickhouse/`）。
- URLFrontier gRPC 接口化（参考 `docs/external-project-research/url-frontier/`）。
- Scrapy-Redis 风格 Redis sorted-set 热路径（参考 `docs/external-project-research/scrapy-redis/`）。

这些都依赖一个稳定且主题感知的 ready queue 作为前置基础。
