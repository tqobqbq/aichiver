# 第四轮精简审计及决定（2026-10-10）

基线为 2026-10-10 的工作树（含 10-07 常驻 Cell 重构及此前未提交改动），实施前备份在仓库外
`/root/aichiver-baseline-20261010`。本文登记本轮审计发现、用户决定与执行状态；产品约束仍以
[需求与框架](requirements-and-framework.md)为准，与本文冲突的条文已同步修改。

用户决定（2026-10-10）：**按审计全部建议实施，Q1–Q6 采纳推荐方案；一律采用最简单、优雅、高效、简洁的实现。**
第 3 节表格即实施合同；第 5 节记录执行与验证。

## 1. 审计结论

前三轮已删除旧协议和大部分重复。剩余冗余集中在：

1. 10-07 新 Runtime 与调度热路径上的实际浪费；
2. 存储层（Git 仓库、commit export、frontend 物化、`durable_fs`、`layout`）仍按“宿主目录可能被并发替换或篡改”
   设计，保留 inode/nlink/fingerprint/标记文件校验，与 09-24 已确认的“可信树 tmp+fsync+rename”方向不一致；
3. frontier sweep 与 periodic 为“单 leader 下不存在的并发写者”和“COMMIT 不确定”维护整套 CAS、读回与分类状态机；
4. 贯穿全仓的内部值自证式校验。

以下已确认保留的范围不在删除之列，只清理其中的内部防御：Learning、Template Tree、`benchmarks/g2`、deep schema、
独立 `apex_blacklist`、常驻 Cell/FIFO/LRU/无 ctx、Codex 无上限 CLI、frontend 无保留期、fetch failure 四字段 baseline CAS。

## 2. 实测与确证的问题

| # | 问题 | 证据 |
|---|---|---|
| 1 | 非零 package 每次调用都执行一次 `git cat-file -t` | `PackageRuntime._execute` → `CurrentReleaseReader.current` → `CommitExportStore.materialize` 先 `require_commit` 再检查导出目录。小样本实测解析 1.2–1.9 ms/次，其中 git 子进程约 1.2–1.3 ms；Package 0 为 0.6 µs，热调用本身约 0.1 ms |
| 2 | leadership 每次操作查询 `pg_locks` | frontier 处理每个 URL 约 4 次；空闲 coordinator 每 50 ms 循环至少 2 次（约 40 QPS 空转） |
| 3 | authoring 每个 CLI JSON 事件都 fsync 审计行并原子重写 `session.json` | `_Session.event` 每条事件 3 次 fsync |
| 4 | frontend 每个静态资源请求打开 ready marker 并比对 fingerprint | `FrontendReleaseStorage.read → locate → _require_ready_release` |
| 5 | Artifact 每次读写从 `/` 逐级 `O_NOFOLLOW` 打开目录 | `LocalArtifactStorage._open_packfile → durable_fs.open_directory` |
| 6 | 次要重复 | Cell `_read` 与监督线程各自 20 ms 轮询；一次 GET 抓取约 6 次 `canonical_wire_url`（约 18 µs/次）；GET Capture 写入先锁 URL 行再锁 state 行；插入 Capture 后同事务整图读回自证 |

## 3. 用户决定与实施合同

| 议题 | 决定 |
|---|---|
| 热路径 | `materialize` 先查已发布的导出目录，存在即返回，只在导出时访问 Git；leadership 校验节流为每秒至多一次查询；authoring 事件只追加审计行，`session.json` 只在状态、续接 session 变化时及每 30 秒写一次；frontend 删除 ready marker；Artifact 直接按路径打开 packfile |
| Q1 frontier | `sweep_state` 由唯一 leader 普通写入（cursor flush、rollover 不再做多字段 CAS 与读回分类）。结算失败或 COMMIT 不确定时直接释放该 selection，不阻塞 coordinator；下轮扫描读取 URL 的 `last_processing_attempted_at` 决定是否重做（至少一次）。删除 processing/rollover 读回、恢复分类、pending 恢复队列和 coordination-blocked 状态。fetch failure 四字段 baseline CAS 保留 |
| Q2 periodic | 删除 settlement token 列与 10 列 CAS，只用 `id + schedule_version` CAS；结算失败释放 reservation，任务按至少一次再跑。删除读回、恢复分类与 pending 表 |
| Q3 authoring | 删除 `claim_owner`、`claim_expires_at`、TTL 与心跳线程；单 leader 与 workflow 操作锁已串行。`claim_epoch` 保留，继续用于 review 隔离、工作区与 job ref |
| Q4 错误码 | `GetUrlErrorKind` 只保留实际产出的值并重新编号：`network_error`、`timeout`、`not_found`、`validation_error`、`permission_denied`、`runtime_error`；删除 `unknown` 读取哨兵与按类名猜测词汇的通道 |
| Q5 target catalog | 删除 4 个上限配置与逐文件复制；Discovery 工作区只写 `catalog.json`，并以 `packages/<id>` 符号链接指向只读的 commit export |
| Q6 Pipe 返回值 | 删除 `wire_types` 白名单与递归校验/上限；返回值只需可在宿主 pickle 往返，宿主各消费点检查自己需要的类型 |
| 存储层 | Git 只保留 bare 仓库、commit、带旧值的 `update-ref`、导出与 cruft GC；删除进程组轮询、锁身份校验、ready/maintenance marker、commit 后复验、逐 ref 类型探测。commit export 与 frontend 物化保留 tmp → fsync → no-replace rename → 父目录 fsync，删除 staged discard、transient 正则与身份恢复。`asset_lock` 改为进程内锁（serve 与离线维护已由 leadership 互斥） |
| 校验规则 | 收窄 09-24 规则：只在 HTTP 请求、配置、外部进程输出、package 源码文件（`frontend.json`）处校验。读数据库只保留语义检查（悬空引用、URL 重建与碰撞、Capture graph），不复查列类型已保证的类型与范围；内部值对象、构造参数、宿主自身返回值、为测试替身做的鸭子类型、不可能条件、计数器溢出守卫和写后自证全部删除 |
| 小机制 | 删除 console source snapshot 缓存、Content-Type codebook 进程缓存、periodic per-package advisory lock（FIFO 与 drain 已串行同一 package 的事务）、`/health` 中的 runtime 快照、config 中的 model×effort 白名单、状态 JSON 的 `profile` 版本标签 |
| 死代码与杂项 | 删除生产零引用与仅测试使用的函数、字段、参数；合并重复实现与单类小模块；清理过期注释、残留目录和 `.gitignore` 条目 |

## 4. 已删除机制的边界说明

- “COMMIT 不确定时按业务事实恢复”仍成立：frontier 与 periodic 的事实恢复复用下一轮扫描/调度对数据库的读取，
  不再维护专门的读回分类状态机；系统继续接受至少一次执行。
- 单 leader 由 PostgreSQL advisory lock 保证；校验节流后，leadership 丢失到停止调度的窗口从毫秒级变为约一秒。
- Pipe 返回值不再有白名单：返回 package 自定义类型时宿主解码失败，本次调用回滚，Cell 退役。

## 5. 执行与验证

执行顺序：热路径 → 死代码 → Q6/Q4 → Q2/Q1/Q3/Q5 → 存储层 → 全仓校验规则与重复实现 → 文档与测试收尾。

### 5.1 完成状态

第 3 节合同已于 2026-10-10/11 全部实施（未提交；基线备份见文首）。`src/` 由 60,755 行降至 44,860 行
（-26%），模块文件 350 → 312；`tests/` 由 69,215 行降至 56,830 行。删除的测试只覆盖已删除的机制
（读回状态机、标记文件、内部类型/范围自证、计数器溢出守卫等），保留或改写了覆盖现行合同的测试。

### 5.2 实施中确定的细节

| 议题 | 结果 |
|---|---|
| Q4 错误码 | `GetUrlErrorKind` 六个值依次编码 0–5；异常按类名映射，未列出的类与 package 自报的未知类别归入 `runtime_error` |
| Label 来源列 | `topic_page_labels.source` 以 `PageLabelSource` coded enum 存储（human=2、llm=1），权威排序仍是 `(source, created_at, id)` |
| Content-Type codebook | 删除进程缓存后，每次在调用方事务内查找或 get-or-create |
| Politeness | 保留 fail closed：组装运行环境时缺少 throttle 则 HTTP 调用报 `PackageContractError`，不能绕过配额。`reserve` 返回重试秒数或 `None`；窗口改为整数秒，只在 Settings 校验（1–16 个互异时长、`1 ≤ duration < 2³¹`、容量不小于单次文档请求成本） |
| Package 源码边界 | 加载时检查 `router.select` 可调用；admission 结果必须是 bool。`frontend.json` 仍按 package 源码文件校验 |
| SDK 结果合同 | 保留 ProcessUrlResult/PeriodicResult 的 retry 合同与 RenderResult/FrontendActionResult 的 HTTP 语义；删除未使用的 `ProcessUrlResult.page_reward` |
| 外部进程输出 | LLM 页面标签输出只在 provider 边界校验一次；Claude 配置在 Settings 校验 model 非空、effort ∈ {low, medium, high, xhigh, max} |
| Model 写入的工作区 | 模型改写的 `GLOBAL_NOTES.md` 必须是普通文件（拒绝符号链接、FIFO、目录），避免读入其他文件或阻塞在 FIFO；共享 notes 替换为 last-writer-wins，不再加文件锁 |
| Fast feedback | 抽样分布不变，但改为一次 `randrange`，同一种子下的选择序列与旧实现不同（G2 replay 相应变化） |
| 结算状态 | frontier 与 periodic 新增 `settlement_failed`：结算写入失败时释放 selection/reservation，由下一轮扫描或调度按至少一次重做 |
| Capture ID | 冲突时只在 24 位 duration 字段内递增，循环以字段上界为界，耗尽时报 `CapturePersistenceError`，不进位、不无限重试 |
| 版本计数 | `score_version`、`schedule_version` 不做溢出预检；越界由 PostgreSQL 报错并整体回滚 |
| Authoring 可用性 | API 不再预先返回 503；preflight 未就绪时由 generator 在 job 内失败 |
| Frontend 名称 | 非零 package 注册与 Package 0 deployment 同名时，请求解析到 deployment，不再报冲突 |
| Artifact storage | `LocalArtifactStorage` 必须显式给出 `packfile_max_bytes`（默认值只在 Settings）；宿主资源与 CLI 共用 `build_artifact_storage(settings)` |
| 维护命令 | 输出 `status` 与 `cleaned`/`failed`；GC 使用 14 天 grace，不再做 GC 前 ref 复核 |
| 仓库残留 | `.venv` 与旧实验/工具残留移入备份目录，`tools/`、`benchmark-results/` 删除；安装文档改为装入系统 Python |

### 5.3 验证

2026-10-11 按目录串行运行，每批在 2 GiB、禁用 swap 的 cgroup 内执行；未运行任何负载或压力测试。

| 范围 | 结果 |
|---|---|
| 导入扫描（`aichiver`、`site_package_sdk`、`benchmarks` 全部模块） | 0 失败 |
| pyflakes（src、SDK、benchmarks、scripts、tests） | 仅既有的两处 benchmark 循环变量遮蔽提示 |
| 单元测试 `tests/unit` | 2,456 passed（其中 G2 benchmark 320） |
| Contract `tests/contract` | 334 passed |
| PostgreSQL 18 集成 `tests/integration`（仓库外临时 PG18 实例，未触碰系统集群） | 415 passed |
| 前端 `vitest run` / `tsc -b` | 66 passed（18 个文件）/ 无错误 |

### 5.4 执行中的事故

一次全量单测中，`tests/unit/archive/persistence/test_writer.py` 的 mock 让 INSERT 恒报冲突；删除 duration 上界检查后，
Capture ID 分配循环不再终止，MagicMock 记录的调用耗尽约 22 GB 内存，触发 OOM，机器随后重启。修复即上表的
“Capture ID”一行。此后每个测试批次都在 2 GiB、禁用 swap 的 cgroup 中串行运行。另一个集成测试伪造 `os.pwrite`
恒返回 0（常规文件上不可达），令写循环空转，已删除。
