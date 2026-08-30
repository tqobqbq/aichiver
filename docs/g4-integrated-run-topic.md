# G4：`aichiver run-topic`

`run-topic` 是本机批处理组合入口，不是daemon，也不建立逐轮运行历史。它可以组合seed、有限frontier
loop和Site-AI workflow触发；每个阶段仍必须遵守自己的transaction、gate和持久化边界。

## 前置条件

```bash
make local-migrate
make local-bootstrap
make local-schema-drift-check
```

schema check必须显示`expected_revision=0001_fresh_schema`和`status=ready`。项目只支持fresh database，
没有旧revision upgrade/stamp路径。

当前命令参数以：

```bash
python3 -m aichiver.main run-topic --help
```

为准。历史文档中的extractor、script ID、固定trial次数或旧package状态不能作为参数契约。

## Coordinator Leadership

`run-topic`使用coordinator runtime，并在一个专用PostgreSQL session上取得全局唯一的coordinator advisory lock。
`frontier-loop`和`periodic-run`使用同一把锁，因此三个命令不能针对同一数据库并行运行。API runtime不取得该锁，也不提供
手动run-next HTTP入口；命令在每次frontier/periodic选择和recovery前确认锁仍持有，无法确认时停止dispatch。

## Seed 与 Frontier

Seed负责把明确选择的GET URL提交到frontier。是否同时做显式archive capture必须由当前命令/API明确
选择；普通handler fetch不能因为是seed而自动保存response。

Frontier按`get_urls.id`执行id-watermark sweep：

- topic score只参与发现准入，不重新排序已准入URL；
- 没有评分lane或持久优先队列；
- 成功/失败attempt与完成水位可靠结算后才推进cursor；
- waiting/updating取消推进cursor但不记attempt/result；
- global maintenance、DB读取/结算失败或COMMIT不确定不运行也不推进；
- 达到本次时间/迭代边界时flush已可靠完成的buffer，不越过未结算项。

详细语义见`docs/g2-topic-frontier-loop.md`。

## Site-AI workflow 触发

组合入口只可以为选中的apex创建fresh unfinished job；它不能自动接受或激活代码。LLM随后可决定不创建、
复用/修改已有非零active package或创建新package。candidate在Git外生成，并严格经历：

```text
static checks
→ prepare + trial + cleanup + rollback
→ human review
→ accept only: reviewed candidate commit + formal prepare + atomic activation
```

默认current是`apex_domains.site_ai_package_id=0`，不是NULL或“未生成”script哨兵。生成/验证期间current
不变，pending/waiting表达未完成binding。`run-topic`成功返回只表示workflow已触发或某阶段已完成，不等于
人工accept、正式prepare或package active。

## 输出与失败

命令输出应保持有界，只报告当次phase摘要、frontier统计和workflow receipt；它不是持久审计表，也不能
装载网页response、candidate正文、trial transcript或无限错误列表。

- DB不可用时停止依赖DB的阶段，不绕过status检查继续；
- 单个正常fetch失败是本轮attempt并可推进cursor；
- Site-AI validation失败保留/结算当前workflow，由LLM决定是否修改继续；
- LLM决定none不产生package row，与人工reject已创建candidate不同；
- 第三方live target与真实LLM验证必须显式opt in，不属于默认unit test。
