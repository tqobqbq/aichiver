# G2：Topic Frontier Loop

G2把显式提交的GET URL扩展成持续sweep。它只持久化URL身份、准入/结果事实和完成水位，不维护持久
执行队列、URL state machine或claim lease。

> 主题相关性只使用静态结构型页面文本和有限DOM结构。`head/script/style/noscript/template`及其后代
> 不贡献文本；不判断CSS、`hidden`、`aria-hidden`或computed style。URL/host/path/query、document
> title和ARIA属性值不进入FTRL特征。

## 持久事实

`get_urls`只保存冷身份：

- `(full_domain_id, is_https, path_digest)`身份，其中`path_digest`是完整XXH3-128 UUID，原始`path`用于
  摘要命中后的碰撞复核和回放。

一对一的`get_url_states(url_id)`保存热状态：

- score/topic_score/uncertainty与suppression；
- 最近attempt/success ProjectSecond时间；
- 最近HTTP/result摘要和consecutive failures。

创建GET identity时同transaction建立state行；sweep明确join两表。这样每轮更新attempt摘要不会重写带
完整path的身份tuple。`last_error_kind` 在库内是 nullable SMALLINT code，代码和API边界使用稳定的
字符串枚举；已发布code只能追加，不能重排或复用。

`sweep_state`只有singleton `id`、完成水位`cursor`和本轮起点`sweep_started_at`。数据库没有
`sweep_completions`、durable round number、逐URL claim或outcome表。scan position、FIFO、fast-feedback
lane、in-flight集合、完成前缀和round tail都只在单coordinator进程内。

普通Site-AI routed fetch默认不创建capture、Artifact或record。frontier已有的URL/domain和调度事实不属于
隐式内容写入；package只有显式调用archive capture或其他持久化接口才保存内容。

## Sweep

每轮按`get_urls.id`升序扫描，并以轮次开始时的max ID作为普通lane尾界。`topic_score`只在发现准入时
使用，不重新排序已准入URL。fast-feedback lane可先于普通FIFO执行，但仍受同一安全、gate和transport
规则，并计入同一完成屏障。`get_urls.id`的Identity使用`CACHE 1024`，所以ID允许有gap；cursor是水位，
不是连续行号或已处理数量。

RUN success把package authored effects和URL success摘要放在同一个invocation transaction；普通失败在
平台transaction提交URL failure摘要；waiting/updating取消不写attempt/result。对应durable outcome已经
确定后，coordinator才从in-flight移除URL，并按`min(scan_id, min(queue ∪ in-flight)-1)`推进安全前缀。
多worker乱序完成不能越过更早的pending项。

cursor不逐项写盘：默认累计约1,024次结算或约30秒后批量flush，barrier、rollover和正常shutdown也会
尝试flush。重启从持久cursor之后重扫，并以`last_attempted_at IS NULL OR last_attempted_at <
sweep_started_at`过滤本轮已经提交的attempt。落盘水位可能滞后，crash因此可能重复扫描或让没有attempt
时间的取消项再次经过gate；设计不声称exactly-once。rollover在一个transaction内写`cursor=0`和严格递增
的数据库ProjectSecond，round tail在重启时重新读取。

## 路由准入与 Cursor

Scheduler必须先取得global shared execution lease，再选择工作。完整决策如下：

| 情况 | 是否运行 package | 是否推进 cursor | 是否写 attempt/result |
|---|---:|---:|---:|
| global exclusive gate冲突/维护 | 否，且不取项 | 否 | 否 |
| 可靠确认apex waiting | 否，直接取消 | 是 | 否 |
| 可靠确认current package非active或snapshot无效 | 否，直接取消 | 是 | 否 |
| package generation/delete gate冲突且DB复核为waiting/updating | 否，直接取消 | 是 | 否 |
| DB读取、取消结算或COMMIT结果不确定 | 否 | 否 | 否 |
| 正常package执行成功/失败/timeout | 是 | 是 | 写本轮attempt/result |

取消不延后、不重新排队、不fallback到package `0`、不运行pending。数据库恢复后，未推进项重试相同
数据库流程。shared global/package lease必须持有到invocation cleanup与transaction settlement结束。

## Package 调用

```text
acquire global shared lease
→ create selection Session
→ SweepFrontier selects URL
→ read apex current/waiting
→ acquire current package shared lease
→ reread status/binding/snapshot
→ router.py:run(ctx, bounded request)
→ close ingress and drain invocation
→ COMMIT package effects + URL settlement, or ROLLBACK
→ settle the process-local selection and advance only the safe completion prefix
→ lazily flush the singleton cursor
```

默认current是package `0`，不是NULL哨兵。路由不使用旧script ID、编号crawler或manifest。pending从不参与
执行。package可以返回`None`/JSON/bytes；平台不从任意dict猜测capture、discovery或其他持久事实。

## 发现与学习

package可显式`submit_url`把发现URL加入GET frontier。平台候选发现构件先以`canonical_wire_url`建立唯一
identity，再执行安全门、结构型文本/DOM评分、概率准入和fast feedback；不读取Unicode/percent legacy
候选，也不保存通用source-target graph。

pending feature只有实际返回HTML且具备对应页面评分时才训练FTRL。模型权重和匹配的calibration sidecar
是文件checkpoint，不建立数据库训练事件流。页面正文不计算或持久化相似度签名。

## 限速

平台`ctx.http`/`ctx.browser` helper按规范apex hostname共用PostgreSQL fixed-window policy：数据库时钟、
per-apex advisory transaction lock和全窗口原子upsert定义准入；不确定故障在transport前fail closed。
package只能对helper加严或添加AND window。

实际联网由宿主helper执行并统一经过URL/apex policy；package无egress的网络边界与`direct` route语义见
`docs/script-runtime.md`。

## 验证重点

- waiting/updating取消推进cursor但不改变attempt/result/限速计数；
- maintenance和DB indeterminate不推进；
- pending永不运行；
- 更新共享package期间没有新旧snapshot混跑；
- 普通fetch前后内容表/object bytes不增长，除非package显式保存；
- crash重启从持久水位恢复，已提交attempt由本轮时间过滤，允许水位滞后造成的有界重复；
- 多worker乱序完成时，水位只越过连续已结算前缀，绝不越过未结算项；
- schema中没有completion marker或round number，单数据库只运行一个拥有该易失完成前缀的coordinator。

当前本机CLI名称和参数以`python3 -m webarchiver.main --help`为准；不要从历史命令或测试文件推断
mounted运行面。
