# G2：Topic Frontier Loop

G2把显式提交的GET URL扩展成持续sweep。它只持久化URL身份、准入/结果事实和完成水位，不维护持久
执行队列、URL state machine或claim lease。

> 主题相关性只使用静态结构型页面文本和有限DOM结构。`head/script/style/noscript/template`及其后代
> 不贡献文本；不判断CSS、`hidden`、`aria-hidden`或computed style。URL/host/path/query、document
> title和ARIA属性值不进入FTRL特征。

## 持久事实

`get_urls`保存：

- `(full_domain_id, is_https, path_digest)`身份及用于碰撞复核/回放的原始`path`；
- score/topic_score/uncertainty与suppression；
- 最近attempt/success时间；
- 最近HTTP/result摘要和consecutive failures。

`sweep_state`保存连续完成水位、轮次开始时间和轮次号。`sweep_completions`只保存当前轮次尚未被水位
消费的`url_id`证明，不重复保存round或outcome；rollover与清空遗留marker在同一transaction提交。
FIFO、fast-feedback lane、in-flight集合、marker通知buffer和round tail只在进程内。

普通Site-AI routed fetch默认不创建capture、Artifact或record。frontier已有的URL/domain和调度事实不属于
隐式内容写入；package只有显式调用archive capture或其他持久化接口才保存内容。

## Sweep

每轮按`get_urls.id`升序扫描，并以轮次开始时的max ID作为普通lane尾界。`topic_score`只在发现准入时
使用，不重新排序已准入URL。fast-feedback lane可先于普通FIFO执行，但仍受同一安全、gate和transport
规则，并计入同一完成屏障。

RUN success把package authored effects、URL success摘要和该URL的completion marker放在同一个
invocation transaction；普通失败把URL failure摘要和相同结构的marker放在同一个平台transaction；
取消只写该URL的marker，不写attempt/result。outcome由URL结算事实或其缺省表达，不在marker中重复保存。
cursor flush先验证durable marker，再在同一个transaction推进连续水位并删除已消费marker。进程崩溃从
水位和marker恢复；已提交的URL不因内存通知丢失而重复运行。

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
→ COMMIT package effects + URL settlement + marker, or ROLLBACK
→ verify marker and atomically advance cursor + delete consumed markers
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
- crash重启从完成水位恢复，不越过未结算项。
- 多worker乱序完成时，水位只越过连续已结算前缀；COMMIT回包丢失后以marker恢复且不重跑。

当前本机CLI名称和参数以`python3 -m webarchiver.main --help`为准；不要从历史命令或测试文件推断
mounted运行面。
