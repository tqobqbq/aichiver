# 第六轮精简决定与实施方案

2026-10-16 用户确认执行本轮审计建议。平台数据库由当前代码创建，修改 schema 后重建，创建后不随意改动平台定义。
删除生产侧完整 schema 漂移审计，保留建库、数据库真实约束及 PostgreSQL 版本要求。归档列表只验证最终展示条目。
提交前 `--validate` 及其短命独立宿主保留；统一宿主需要比较请求桥接、锁、取消和环境差异，本轮不实施。

## 已确认的边界

- 主项目表结构的保护通过现有生成 prompt 表达；表名由 ORM metadata 与迁移表名称自动生成。禁止生成脚本及生成工具删除、
  重命名或修改这些表的列、约束、索引、所属序列；package 可以管理自建业务表。不给可信代码增加 SQL 拦截、安全沙箱或新的授权流程。
- 保留 Learning、Template Tree、默认 hooks、人工 exact-commit 审核、候选预检、提交验证和 activation prepare。
- 保留数据库 PK/UNIQUE/FK、URL 碰撞复核、实际 Capture graph/正文完整性、标签与模型代际 CAS、COMMIT 不确定结果确认及取消清理。
- 不更改真实应用数据库，不执行付费模型或抓取实验，不做极限负载压测；使用系统依赖。
- 不增加兼容字段、旧入口或新的通用验证框架。已有本地实验改动与编辑器交换文件不纳入本轮修改。

## 执行顺序

先登记 AGENTS.md、最高需求与本方案，再按下列分工实施；最终统一更新现行文档并在源码静止后运行完整验证。

| 阶段 | 修改范围 | 完成标准 |
|---|---|---|
| 1 | 数据库与文档 | 删除 schema_status 深度审计及专用测试；reset 保持显式重建，revision/readiness 与独立 storage/frontier 健康检查清楚分离；保留真实建库与数据库行为测试 |
| 2 | Authoring | 注入自动生成的平台表名及 DDL 禁令；统一 terminal 合同；JSONL 事件只解析一次；精简宿主自建 prompt 数据校验；修正 completed 示例；保留 --validate 的独立资源并更新所有权测试 |
| 3 | Learning 与审核 | 一次读取 capture_id+features 供 UI/LLM 共用；保留提交 CAS；反馈取消两次无用预测；窄读 calibration；disabled 跳过无用数据构造；删除 latest 别名和无消费者样本字段 |
| 4 | G2 | 当前进程生成结果不再通过外部解码器完整重训自证；外部 artifact 仍重建核对；冻结输入和源码在明确边界验证一次并复用，不改变 split 隔离与 sealed/Gate 语义 |
| 5 | Template Tree 与默认 SDK | 内部 Plan 必传，删除无 Plan 后备解释路径；普通 render 不分配丢弃的 spans；默认 admission/render 内联到可覆写方法，保留 hooks，删除宿主返回值自证 |
| 6 | 抓取与归档 | Content-Type 规范化结果复用；删除 cookies 形状自证与恒零 sent_count；列表先合并截页再验证；删除内部批次/整数/候选计数/JOIN 等式重复校验；合并重复解码、排序及 state 查询；配置 origin 入口处理 |
| 7 | 完成验证 | 针对行为变化做回归；统一 unit/contract、前端、可用的隔离 PostgreSQL integration；记录通过结果和真实限制，更新本方案状态及现状文档 |

## 必须验证的行为

1. 生成与修复 prompt 包含当前平台表名及结构保护规则，metadata 新增表会自动进入清单；不恢复旧 completed 参数。
2. LLM terminal 的空白 reason、额外字段、非法 action 在同一入口拒绝；正常、截断、取消和续接事件指标保持一致。
3. 审核证据身份与特征来自同一 Capture；期间出现新 Capture 时提交仍由 CAS 拒绝过期证据；LLM 批次不重复读正文。
4. 学习反馈的结果与更新计数保持一致，只省去元数据预测和被覆盖的预测；旧 lineage/过期反馈仍拒绝。
5. G2 外部 artifact 篡改与 split/source 不匹配仍拒绝；同一内部实验结果不额外重训，源码比较测试在所有编辑完成后执行。
6. Template Tree 的抽取、渲染、drift、residual 和 round-trip 行为保持；必要数据分支不能按 Plan 非空一并删除。
7. GET/POST 列表排序、分页与 cursor 不变；展示页损坏仍失败，落选及 lookahead 候选损坏不影响当前页。
8. Content-Type、multipart identity、HTTP cookies/redirect、归档锁序和标签竞争行为保持；不把根事务回滚扩展为外部副作用回滚。

## 执行记录

2026-10-16：阶段 1–7 已完成。实施前先登记本方案、AGENTS.md 与最高需求，随后执行代码修改。
本轮基线已有的 `local_experiments/site_ai/pixiv/run_round.py` 修改及 `.AGENTS.md.swp` 均保留。

### 实际变更

- 删除生产 `db/schema_status/` 的完整漂移审计和对应专用测试；显式重建收敛到 `db/reset.py`，revision 常量归 `db/schema.py`。
  保留建库版本门、真实 PK/UNIQUE/FK、ProjectSecond 函数，以及隔离数据库的建库/重建/序列/约束行为测试。
  在线与离线 readiness 共用 revision 核对；离线 storage、frontier state 盘点继续保留。
- 生成、修复与 discovery prompt 动态注入 metadata 全部平台表名和 `alembic_version`；结构保护包括 schema-wide/cascading DDL，
  package 自建业务表和原有数据操作仍可用。prompt profile 更新为 v25。
- 保留 `--validate` 及其独立短命 Runtime/Engine/HostResources；修正所有权与生产入口可达性测试，将该工具如实列为入口。
  生命周期、取消、嵌套调用停止与事务回滚回归通过。统一资源明确归为“需要比较方案并验证的架构调整”。
- terminal JSON schema 由 Pydantic 合同生成，adapter 边界校验一次；复用已解析事件处理回调、指标与最终消息。
  删除自建 prompt 字段的重复校验/中转对象，默认 admission/render 内联到可覆写方法，保留真实 hooks。
- 审核 UI 与 LLM provider 共用同次 Capture ID/特征证据，提交时的最新 Capture CAS 保留；删除 `latest` 别名，
  保留语义独立的 `authoritative` 与 `latest_append`。反馈移除空特征预测与被保存值覆盖的预测，保留代际/陈旧上限。
  calibration 窄读，checkpoint 摘要不再实例化模型，disabled 跳过学习专用构造及扫描，fast/admission/history 仍执行。
- G2 内部实验不再经外部解码器完整重训自证，删除重复 source/split 核对；外部 artifact 仍严格解码、重建一次并比对。
- Template Tree 内部要求编译 Plan，删除未编译解释后备；普通 render 不分配丢弃的 spans。
- Content-Type encoder/render 复用已解析内容，删除恒 True 参数、cookies 容器形状自证和恒零 `sent_count`。
- 归档列表只读取并验证展示页 graph，候选查询仅投影必要 ID；保留排序、GET/POST 同秒规则、cursor 和 has_more。
  删除内部批次上限/整数/重复 ID 自证和 POST JOIN 已证明的等式；合并图验证中的 ID 解码，复用 SQL 排序。
  GET URL 结算可直接锁住状态行，省去 writer 再查一次，保持 state-before-Capture 锁序与其他调用的 1:1 状态保证。
  配置 origin 在入口规范化，replay 直接使用已验证配置；请求 Origin 安全边界保留。

生产 Python 与 G2 代码合计净减少 **1,465 行**（包括新位置的 reset，不含测试、文档或既有实验修改）。

### 保留边界的复核

- `FetchRequest` 和 `FetchedResponse` 都能独立接收 SDK 输入，各自规范化仍有作用；没有为消除这一边界引入新的
  normalized 类型、trusted 标志或拦截框架。multipart 原始边界与持久化 marker 仍分别验证。
- Template Tree 无匹配 anchor、无 embedded alignment 是实际数据分支；`compile_template()` 也可独立于完整
  authoring 校验调用，因此保留其必要入口检查，只删除 Plan 本身缺失的不可达解释路径。
- package render 与 package 内 archive read 是不同读取边界，继续独立验证；数据库约束、正文完整性、业务 CAS、
  COMMIT 不确定结果确认、取消清理均未删除。没有新增自动 schema 恢复功能。

### 验证结果

| 验证范围 | 结果 |
|---|---|
| 非 G2 unit/contract | 2,395 passed；随后新增 origin 配置回归也通过，共 2,396 项 |
| G2 全套（源码静止后） | 319 passed，包含 artifact/source/split/receipt/sealed 篡改与内部不重训回归 |
| PostgreSQL integration 全套 | 首轮 395 passed、1 failed；唯一失败是测试跨数据库读取锁，限定到隔离测试库后定向复验 1 passed，共 396 项通过 |
| 前端 | 18 个文件、66 项测试通过；TypeScript 与 Vite 生产构建通过 |
| 文档/差异 | 相对路径和文档契约检查通过；git diff --check 通过 |

Python unit/contract 合计 **2,715 项**通过，以上分组不累加此前重复的定向运行。
该阶段集成测试只用 `.env.local` 中的 `AICHIVER_TEST_POSTGRES_URL` 创建与删除独立 `wa_test_*` 数据库，未重置真实应用数据库。
后续追加精简已在用户停止实验后完成应用库重建与 bootstrap，见[追加审计验证记录](2026-10-16-code-and-workflow-audit.md#验证记录)。
本轮没有付费模型调用、真实站点抓取实验或极限负载压测，不把机制测试视为模型质量与 Learning rollout Gate 的证据。

验证时一并修正原有测试的三个过时假设：平台表集合遗漏已存在的 `apex_rate_limit_policies`；policy repository 的
`thresholds` 仍传旧字符串；PostgreSQL 锁探针遗漏当前数据库条件。生产对应合同未因此改变。
隔离 Python 原先缺少 `tldextract`/`requests-file`，已按项目声明补装至系统环境，未创建虚拟环境。
