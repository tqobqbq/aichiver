# G2：主题 Frontier

resident coordinator 持续处理已准入的 GET URL。frontier 使用一个内存 deque，ID scanner 从右侧追加，
已提交的 fast discovery 从左侧追加，统一从左侧取出；数据库保存身份、processing/suppression 和 sweep 恢复事实。

Learning 机制保留，但[当前 policy](../config/topic-learning-policy.json) 仍为 `mode: disabled`。
所有模式共用 ID scan 与 fast feedback 抓取；训练关闭或预测不可用时，fast 调度仍然执行。
真实数据、F0、sealed replay 与 Gate A–E 尚未评估，关闭模型时不预测或训练。

## 启动与有界操作

`make local-serve` 同时启动 HTTP API、常驻 frontier/periodic 调度和独立 workflow 线程，唯一 AppResources
持有 coordinator leadership 与 PackageRuntime。第二个同库 serve 不能取得 leadership；在线 CLI 不另启动调度进程。

服务运行时可在另一个终端执行：

```bash
rtk proxy make local-topic-summary
rtk proxy make local-run-topic ARGS="--max-iterations 15 --max-seconds 240"
```

`seed-topic`、`periodic-run`、`run-topic` 分别调用 `/api/operator/topic/seed`、
`/api/operator/periodic/run`、`/api/operator/topic/run`。
operator 先取得共享 control lock，再在 deadline 内等待已派发工作完成。常驻调度只在派发时持锁，调用执行和
workflow reconcile 不占用这把锁。operator 操作结束后常驻调度继续工作。

frontier/periodic 每次选择或恢复前重新确认专用 PostgreSQL session 仍持 leadership。连接或锁状态不确定时停止新调度，
不凭旧内存状态推进数据库事实。

## 持久事实与恢复

| 表 | 职责 |
|---|---|
| `get_urls` | canonical GET 冷身份，保留完整 path 并用 path_digest 定位 |
| `get_url_states` | score/uncertainty、suppression、processing、standard-fetch facts |
| `sweep_state` | cursor、sweep_started_at、fixed_tail、threshold_round、urgency_policy_state |
| `apex_domains` | current/pending/waiting、success/failure 和 automatic_authoring_count |

URL identity 与 state 同事务创建。latest GET Capture 按 `(url_id,id)` 推导，不另存 latest pointer。
queue、in-flight、安全完成前缀、fast ticket/one-hop evidence 与本轮计数留在进程内，不建立持久执行队列或 per-URL lease。

每轮按 `get_urls.id` 升序扫描到固定 tail。ID 可以有 gap；cursor 是安全水位，不是处理数量。
只有已可靠结算或排除的前缀才能推进 cursor，不能越过更早的 queued/in-flight 项。cursor 批量写入，崩溃后从
持久水位重扫，用本轮已提交的 processing 时间过滤已完成项；允许重复执行，不承诺 exactly-once。

同一 urgency policy 状态重启时复用完整 round facts。正常 rollover 原子更新 cursor/start/tail/threshold/policy；
COMMIT 不确定时比较这些已有字段。读不到可靠事实时保持恢复阻塞，不另建通用 operation history。

## Package 调用与两个事务

```text
确认 leadership
→ 选择 URL，读取 eligibility、current package 与 processing baseline
→ Runtime 调用 router.select(..., "process_url", {"request": ...})
→ Cell 执行 package，序列化返回值并提交 package 根事务
→ 调用方独立结算 processing/apex/job facts
→ 更新内存完成前缀并按需写 cursor
```

同 package 所有入口在同一 Cell FIFO 串行，不同 package 可以并行。等待更新、inactive、suppressed 或已失效的 selection
按其当前数据库事实处理；pending package 不作为执行 source。

| 结果 | Package 根事务 | Frontier 后续事实 |
|---|---|---|
| completed | COMMIT | processing 成功，apex success 增加 |
| skipped | COMMIT | processing attempt，success/failure 不增加 |
| deferred | COMMIT | 不写 processing attempt，按返回延迟重试 |
| 未捕获 package 异常 | ROLLBACK | 独立记录 processing failure，apex failure 增加 |
| 取消、timeout、暂不可调用 | 不据失败推断已无效果 | 不增加 success/failure，按调度事实延后或恢复 |

两次事务间崩溃时 package 数据可能已存在，主流程结算尚未写入；重试仍可能再次执行 package。
package 持久化应使用站点原生 identity、唯一约束和幂等写法。后续结算的 commit-unknown 只按 URL/sweep 等本业务事实恢复。

`suppress/unsuppress` 与 standard-fetch 成功观察写 package 根事务。默认 hook 只观察 selected canonical GET：
成功写 attempted/success/status 并清 error；失败应写 attempted/error、清 status、保留历史 success。

已确认标准 GET transport failure 必须按调用前 fetch baseline 做 CAS 并独立结算；operation 同时异常时，
processing 与 fetch failure 在同一短事务保存，不能随 package 根事务回滚丢失，也不能覆盖更新的 fetch observation。
默认 hook 已将确认的失败观察随完整 Cell 响应交给宿主；deferred 或超时宽限期收到失败观察时只结算 fetch facts。
同一次调用先成功后失败时，只有其自身已确认提交的成功可以推进 CAS baseline；根事务回滚或提交结果未知时仍用
调用前 baseline。详见[持久化决定](persistence-density-decisions.md#113-processingfetch-error-kind)。POST、其他 URL、
自建 client、browser、请求校验失败、quota 失败和后续解析异常不自动冒充这个 transport 观察。

completed/failed 的 apex 计数与自动 authoring 阈值判断共用调用方短事务和 apex 行锁。默认分数为
`5 * success + failure`，阈值为 `50,200,500`；已有 unfinished job 时不重复创建，人工 job 不消耗 automatic count。

## Discovery、Learning 与 fast selection

`urls.submit/submit_many` 先规范化和去重，再由目标 package 返回 exact bool admission。同 package 的 URL 由宿主
一次回调本 Cell 批量判断；跨 package 时宿主为每个目标 package 发起一次只读 `admission` 调用，不等待其写调用的 FIFO，
在其 Cell 中执行，目标事务独立。未知 apex 先由 Package 0 准入，黑名单主域直接拒绝。

默认 HTML helper 将整页 references 一次交给 `submit_discovered_html`，完成 target admission、批量预测、普通准入、
至多一次 fast 选择和统一持久化。assets 使用单独评分。disabled 模式保留目标准入的高召回路径，不调用模型；
fast 选择/前插在所有模式使用，训练开关与预测可用性只决定是否保留训练证据及更新模型。
具体选择与训练边界见[Learning 设计](learning-link-value-and-adaptive-frontier-design.md#51-一个高层默认接口)。

fast probability 必须满足 `0 <= p < 1`。先独立抽样，再按
`existing_unfetched > new > existing_fetched` 的最高非空类别或均匀探索选择。
只在 package COMMIT 明确成功后前插，同 URL 不同时 queued/in-flight。fast 内存状态丢失不影响 ID scanner 找到持久 URL。
独立抽样假设下可说明已有队列项以概率 1 最终获得机会，不提供确定性的有限等待上界，也不增加第二条 lane 或 burst 仲裁。

可变模型与 checkpoint writer 在应用进程唯一持有；SDK `learning` 经该 Cell 的连接请求只读预测及 lineage。
page direct、link direct、one-hop expansion 与 asset scorer 分开，一跳不递归使用 child expansion。

page/link direct 输出 `strong, weak, irrelevant` 三类概率；相关性取 `strong + weak`，因此弱相关
标签的相关目标也是 1。强相关评测单独使用 `p(strong)`。线上 one-hop 只用已经观察到的子页面值，
子页面未全部观察时保留 lower-bound telemetry，不用其他链接预测补齐训练标签。实际抓取后得到的
页面模型软观察按低权重学习，不增加独立校准证据。

`benchmarks/g2/learning_frontier` 仍保留旧 `weak_top1` 作为离线对照分支；该分支的预测补齐样本
明确标为软样本，不计入独立校准。它用于比较候选方案，不代表当前线上 partial settlement。
训练开启时，fast 尽快取得目标页面结果 Y，与链接特征 X 配对后更新并释放 X，避免特征长期驻留。
训练关闭时仍 fast 抓取，但不消费 X/Y 训练。completed 的学习标签与 skipped/deferred 区分，COMMIT 本身不构成成功标签；
post-commit feedback 失败不撤销已提交数据。
disabled/shadow 不创建在线标注 worker、队列或 sampling checkpoint；词典快照、人工标注 provider 及 shadow 预测继续可用。
生产 parent frame 只保存实际消费的选中边及真实子页观察，不保存整批预测排名，也不要求未选中预测的 update counter 一致。

active/expansion_active 模式的 adaptive sweep 用 score、uncertainty、完成次数及 processing/fetch 时间计算 urgency。
低于本轮 threshold 只软跳过该轮，不改 suppression 或 processing；恢复过的轮次不使用不完整的内存统计调整阈值。
具体算法见[Learning 设计](learning-link-value-and-adaptive-frontier-design.md)，Runtime 所有权以[执行合同](site-ai-package-runtime-contract.md)为准。

## HTTP quota 与验证

标准 `http.get/post` 在 transport 前由宿主预约一次 canonical apex quota：
数据库时钟、apex advisory transaction lock 和窗口原子更新定义准入。每次显式请求只预约一次，redirect 不另计 cost。
该短事务独立于 package 根事务，回滚不退回已预约额度；quota 不确定时不开始 transport。

宿主共享 HTTP/TLS 连接池，cookie 每调用隔离；timeout 使用显式/默认值与剩余 deadline 的较小值，browser 导航也受 deadline
约束。这些 helper 规则不限制可信 package 直接使用网络库。

验证应覆盖单队列、并发完成的安全 cursor、fixed tail/rollover/readback、两事务崩溃窗口、正常 deferred 提交、
概率边界和自动 authoring 计数。真实数据库和进程故障证据以[当前验证登记](current-state-and-architecture-debt.md)为准，
不把旧测试或未评估 benchmark 记成当前通过。
