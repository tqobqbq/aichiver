# 全项目优化审计与执行方案（修订版）

日期：2026-07-24

修订：2026-07-25

适用基线：`/root/projects/aichiver` **当前 dirty working tree**，不外推到 `HEAD` 或线上版本

## 0. 本轮结论与用户确认的硬约束

原审计发现约七成到八成事实可靠，但原执行方案不能照单施工。尤其是：

- challenge/blocked 不是主题负例，禁止训练为 `reward=0`；
- 原基线标准 capture 的 Replay 双 upsert 曾经属实；当前 dirty tree 已修复标准路径，且仓库内生产脚本已经统一使用 `ScriptBase/store_capture`，本轮按用户确认删除通用 legacy fallback；
- 内容签名未接线的事实属实，其预算收益也被高估，本轮明确不实施；
- WebKB 已有 cold production scorer parity，真正问题是 admission starvation 与 warm/prequential 隔离；
- `url_pool` domain memo 必须保留 HTTP/HTTPS scheme 语义；
- storage 优化允许整组数据丢失或产生无引用物理尾部，但禁止提交错误引用或部分关系。

用户于 2026-07-25 确认以下约束，后续实现不得偏离：

1. **基线**：以当前 dirty working tree 为事实基线。
2. **优先级**：数据正确性 → 可观测性 → 吞吐 → 维护性重构。
3. **脚本能力最大、主线尽量小**：抓取、解析、站点决策、DOM 特征生成和保存动作在脚本内完成；共享运行时提供批量持久化原语与事务保证；Frontier/Archive 主线不补存、不重复解析、不重复建 replay 索引。
4. **最小返回面**：脚本只向主线返回 capture identity、执行 outcome 和有界的调度/学习特征；HTML、raw bytes、完整 DOM、发现 URL 大列表留在脚本/Artifact/批量写入层。
5. **不做页面重复内容**：不接 `content_signature`、SimHash、LRU 或 duplicate reward；不新增相关唯一索引。唯一内容身份约束保持 Artifact 的 `(size_bytes, content_hash)`。
6. **允许丢失、不允许错误**：事务整体未提交、文件中留下无引用尾部均允许；Capture 缺父记录、Replay 指向不存在 Capture、Artifact 指向未可靠落盘的 pack 区间、持久化 sweep cursor 越过未验证或未提交的 Capture 均禁止。
7. **调度契约不变**：GET 仍按 id watermark sweep；不得偷偷改为 best-first 或按 topic score 取代 sweep。

## 1. 审计与验证边界

### 1.1 已验证

- **规模基线**：当前 dirty tree 按物理 Python 文件以 `wc -l` 统计：`src/webarchiver` 97,562 LOC，其中 `site_ai/` 51,781 LOC、`application/` 10,325 LOC；`tests/` 下共有 235 个 `test_*.py` 文件。
- **测试 collection**：`env -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest --collect-only -q` 收集总计 3,241 个测试，默认 `not integration` 选择 3,225、排除 16，exit 0，命令总耗时 7.97 秒；`env -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest -o addopts='' --collect-only -q -m integration` 单独选择 16、排除 3,225，exit 0，命令总耗时 7.73 秒。两者只作集合分解，不相加成伪造总数。
- **默认全量回归**：`env -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest -q` 在默认选择的 3,225 个测试上全部通过，排除 16 个 integration 测试，exit 0，最终命令总耗时 229.40 秒；有 1 条第三方 `nengo` 使用 NumPy 私有命名空间的 `DeprecationWarning`。
- **integration 回归**：`env -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest -o addopts='' -q -m integration -rs` 为 5 passed、11 skipped、3,225 deselected、1 warning，exit 0，命令总耗时 12.77 秒。7 个 live-fetch 用例因未启用 `WEBARCHIVER_LIVE_SMOKE` 跳过，4 个 PostgreSQL schema/transaction/role 用例因未配置 `WEBARCHIVER_TEST_DATABASE_URL`/`WEBARCHIVER_TEST_POSTGRES_URL` 跳过；这些是未执行边界，不冒充通过。
- **静态验收**：`python3 -m compileall -q src/webarchiver scripts/system scripts/benchmark_site_ai_codex.py scripts/dev_live_smoke.py` 与 `git diff --check` 均无输出、exit 0。
- 标准 `platform_store` 已在 store 事务中写 Replay；`RecordedCapture.persistence_receipt` 只证明平台来源，fresh/reuse 还会分别签发包含 Capture+Replay 内容身份及完整 Artifact 依赖的 `CaptureSettlementReceipt`。进程内执行在根 UoW 清空前保留 primary receipt；worker 父进程仅在 child 结果已对父 Session 可见并完成 DB/URL 复核后签发。`ScriptExecutionResult.settlement_receipt` 把这份 typed proof 交给 Frontier，Archive/Frontier 不补写 Replay。独立 live-fetch/operator 仍由各自命令拥有、验证并结算根事务。
- SiteAI live-fetch 的 MANUAL Capture 旁路也已同事务 strict 写 Replay；Draft Live Gate 要求 runtime capture、`platform_store` 来源、matching UoW ledger、DB Replay/URL 与本次 Artifact trace。根 commit 不信任 trace 是否完整，而是从每份 Capture receipt 重建 response/request Artifact 依赖并与 standalone trace 合并，所以清空 trace 不能绕过 Capture 物理 bytes 复证。
- Capture pair 的结算锁已有真实 SQLite 双 Session 回归：reuse proof 以 `Capture → Replay` 顺序持锁直到脚本根事务 commit，成功 live refresh 以 `GetUrl → Capture → Replay` 顺序串行化旧 pair 淘汰；并发 refresh 在 reuse 根结算前不能完成，结算后旧 Capture 软删除、旧 Replay 删除且唯一 active Replay 指向新 Capture。Replay 必备约束针对 active/可服务 Capture；被淘汰的软删除 Capture 合法删除旧 Replay。PostgreSQL 锁序目前只经代码语义审查，尚无真实 PostgreSQL 并发 fixture，不能把这条 SQLite 证据外推成生产锁竞争实测。
- trial schema 的核心克隆表已包含 `replay_urlkey_capture_index` 与 `site_ai_record_views`；trial 内必须先完成 Capture+Replay、record bulk write、render 断言和精确 record row identity 证明。跨 schema 不再携带完整 record dict，只携带 `(row_id, content_hash)`；public settlement 重新读取并校验这些行后，才提升 record 明确引用的 raw `source_capture` Artifact 与 derived `useful_payload` Artifact、重写引用并批量写 public record。仅在隔离 schema 有效的 `source_capture_id` 会被删除，不伪造 public Capture identity；`TrialCapturedResult` 只表示隔离 trial/governance 成功，不是 public GET 的 durable capture，Frontier 不写 public URL durable outcome，并以 FIFO pending 保证持久化 sweep cursor 不能越过该 URL。
- local-pack 已改为 Session 级 `path -> required_end` dirty-pack ledger 与根 commit 前 durability barrier；写入 fd 由 Session 持有到根事务最终 commit/rollback，barrier 重新以 dir-fd、逐级 `O_NOFOLLOW` 锚定 root/packfiles/pack，复核可见目录项与原写 fd 的 `(st_dev, st_ino)`、长度，再 fsync 原 fd；同长度 inode replacement、unlink、short write、commit 前截断及 fsync/目录同步失败均阻止数据库提交。inventory/health 也从可信目录 fd 做 no-follow 扫描，symlink/FIFO/其他 non-regular `.pack` 不计为健康物理 pack，并按 `ArtifactFile.id`、物理 pack 与 live ranges 分层检查；Artifact `(size_bytes, content_hash)` 复用命中还会以 1 MiB 分块逐字节验证原物理 range，missing、truncated、同长度错误内容或 hash collision 均 fail-closed。
- URL pool 已按 ApexDomain → FullDomain → GetUrl 依赖序做有界 UPSERT/RETURNING，并保留同 host 的 HTTP/HTTPS scheme flags；明显超长 URL 会在 UTF-8 编码前按字符下界拒绝，避免让边界检查自身创建无界临时 bytes。单 SQL 除 rows/bytes 外还受 32,768 bind 参数上限：ApexDomain/GetUrl 为 `11 × rows + 2`，FullDomain 为 `4 × rows + 2`，按各自公式自动分块；SQLite 定向 fixture 已覆盖同 host 双 scheme、root/subdomain partial index、soft-delete revive、整批 rollback/retry、实际执行参数预算与 unsupported dialect fail-closed。
- URL pool 除单批 rows/bytes/delay 外，还有根事务 `script_url_transaction_max_rows` 与 `script_url_transaction_max_bytes` 硬预算；原始调用（包括最终被 identity 去重的重复 URL）都会消耗根预算，nested checkpoint/restore 会同步恢复预算。
- SiteAI record 持久化已改为有界 bulk UPSERT/RETURNING；原始输入在复制和去重前受 rows/单项 bytes/总 bytes 约束，单 SQL 另受 32,768 bind 参数上限并按 12 binds/record row（另 1 个固定 bind）分块，多 chunk 写入由自身 savepoint 保证整批原子，staging clear/promote 使用 `limit + 1` 预检、精确 rowcount 证明和集合 UPDATE，URL render 查询采用 `limit + 1` fail-closed。active identity 为 `(site_package_id, stage, staging_run_id, record_type, record_key)` 的 active-row partial unique index；0101 对 legacy delimiter key 派生行诚实清空，不伪造无损转换。
- SiteAI 执行开始时保存不可变 package/trial identity，提交前按 `ApexDomain → SiteAiPackage → SiteAiTrialRun` 固定顺序加锁、刷新并重验 status、apex、script、staging run 与 production route；并发 governance 冲突属于平台失败，Capture/Replay/Record 整个根事务回滚，不把健康 package 误冻为 authored failure。approval/reject/human review/production review/rewrite 最终 mutation 共用同一 apex mutex；缺失或重复 trial 不再临时伪造。reject 的草稿文件只在根 DB commit 后删除，rollback/commit failure 保留文件，删除失败至多留下物理 orphan。
- generation/rewrite 已使用短事务 durable lease：reservation 提交后才在锁外运行 agent、round-trip validation 与 token-namespaced package prepare；agent snapshot 会删除 lease token。最终发布重新按治理锁序锁 Apex/package，并同时重验 owner token、expiry、subject version、Apex hostname/status/route/delete 状态和 rewrite package identity；旧 owner 的失败清理不能释放 takeover owner，stale/expired/replaced 结果不能改 DB 或覆盖 package，只可能留下未发布 prepared orphan。
- package materialization 先按 `Apex → deployed predecessor package → predecessor crawlers → primary reservation` 锁序证明 lineage，再执行 crawler CAS。primary 必须仍指向原 draft path、`TRIAL`、inactive 且未被 Apex route/CrawlPlan/SiteAiPackage 占用；secondary 不按路径猜测复用。`supersedes` 只接受同 Apex 当前 deployed predecessor 的 active crawler，approval 会再次证明候选 DB manifest 与磁盘 manifest 全对象一致，并只接受 review note 精确命名本候选的 refused predecessor。manifest 只在锚定 staging dir-fd 下以 `O_NOFOLLOW | O_EXCL` 创建；publish 只接受 `renameat2(RENAME_NOREPLACE)`，不可用即 fail-closed，不退回普通 rename。文件树、parent、grandparent 按 leaf→parent→grandparent fsync，rename 后再次复核 source/target parent、grandparent 与发布树 identity。
- package promotion 在捕获旧树前先取得 durable publication barrier，因而第二发布者不能持有 stale backup；备份、目标树、recovery metadata 与目录 rename 都经过 fsync。根 commit 才打开 gate 并清 recovery，根 rollback 恢复旧树；nested rollback、未知 DB outcome、restore/barrier failure 均保留 recovery 并保持 gate 关闭。草稿 commit 后删除冻结 resolved path 与 `(st_dev, st_ino)`，不会误删同路径 replacement。
- approval Git 不再 stage 真实 index 或移动 HEAD：临时 `GIT_INDEX_FILE` 从固定 base 建树，只加入 package path，以 `commit-tree` 生成对象并由 prepared ref 保活；DB 保存 SHA 后，确认根 commit 才用单个 `update-ref --stdin` 事务 CAS 发布 package ref 并删除 prepared ref。review 使用独立 reviews ref；旧并发 settlement 不能覆盖新 ref，nested rollback 不发布，HEAD 与真实 index 在 ignored/unborn/concurrent fixture 中均保持不变。
- review audit 只在确认根 DB commit 后发布；事务内 pending events 受 256 rows/1 MiB 上限。单 package history 以 reviews 目录 inode 的跨进程 `flock` 串行，既有和新增内容均验证为 UTF-8 JSONL object，总量上限 16 MiB；同目录临时文件完整写入并 fsync 后原子 replace，再 fsync 目录。路径与文件使用 dir-fd/`O_NOFOLLOW`/inode 复验，不创建持久 lock artifact；post-commit 文件或 Git 失败只记录错误，不把已经完成的 DB commit 伪报为失败。
- `CaptureStatus.COMPLETED` 的 GET 与 POST 都必须引用 active response Artifact；合法空响应保存为 size=0 Artifact。非完成 Capture 可以没有 response Artifact，但任何已声明引用都必须完整解析；POST 无论状态都必须存在 RequestBody 及其 active request Artifact。response Artifact 保存 transport 原始字节，`artifact_processor_script_id=0`。Capture settlement 以固定 500-id chunk 加载 Capture、RequestBody、Artifact 和 ArtifactFile metadata，复核 `written_bytes` 覆盖 range，并按 `(file_id, offset, size, hash)` 对物理范围去重后流式核对 size 与 XXH3-128。
- SiteAI useful JSON 另存为派生 Artifact，record 的 `artifact_refs.useful_payload` 指向该派生 Artifact；成功 Capture 的 raw response Artifact 用于平台覆盖 exact-shape `source_capture`。真实 SQLite + LocalArtifactStorage fixture 已证明两个 Artifact id 不同、Capture bytes 与 raw response 逐字节相等、record 精确引用派生 JSON。authored refs 在 Capture/Storage I/O 前受 16,384 occurrences、256 distinct identity 与 JSON rows/bytes/depth 上限，平台 enrichment 后再次汇总并批量锁定 active Artifact 行、证明 id/pack-location pair 指向同一行，再对每个物理对象只读取一次。malformed、missing、ambiguous、id/location mismatch 或物理损坏均 fail-closed；storage factory/read 异常及既有行的 hash/size 损坏归类为平台完整性失败，不伪装成 authored record failure。
- 自定义表逻辑名统一映射为 `wa_custom_<script_id>_<name>` 物理名，DDL 与全部 CRUD 只走该脚本所有权命名空间；不读取、不写入旧的无前缀全局表，也不以 denylist 猜测核心表名。映射采用完整十进制 script id 与完整逻辑名直接编码，超过 PostgreSQL 63-byte identifier 上限就拒绝，不截断或使用可能碰撞的短 hash。owner、DB 与根 custom-table UoW 只取 platform `bind_runtime` 时保存的不可变快照；`ScriptContext` 冻结且每次 CRUD 在 SQL 前复核 runtime/context 的 DB identity、script id 与 UoW，最终 SQL 使用绑定快照中的 DB/owner。普通赋值、`object.__setattr__` spoof、runtime identity 漂移、DB mismatch 与无 bound runtime 均 fail-closed；parent/child frame 各用当前 owner，但共享根预算。insert/update/delete 共享一个跨父子脚本帧、跨 primitive 调用的根事务 ledger：insert 累计 rows/bytes，update/delete 共用 mutation rows；每次调用失败只恢复自己的 checkpoint，SAVEPOINT 结算不确定则清空 ledger 并中止根事务，且中止标记只有 root rollback 才能清除，后续 nested rollback 不能误解锁 root commit。成功提交或失败回滚完成最终根结算后都会清空 ledger。该边界已有 fake-PostgreSQL SQL/RETURNING 与真实 SQLite nested-runtime 回归，尚无真实 PostgreSQL catalog/并发执行证明。
- `saved_record_count` 不再从 authored dict、`saved_tables`、`saved_records` 或 record shape 推断。SiteAI record writer 以 `store_record_views()` 的实际去重持久化返回行生成 typed receipt；runtime 核对保存数与精确 `(row_id, content_hash)` identities 后，`ScriptExecutionService` 才把该平台值写入 `ScriptExecutionResult` 并投影，Archive 与 Frontier 每次投影也显式传递它，worker 明确传 `None`。禁用保存时可信值为 0；脚本伪报 999 在没有 typed proof 时被删除。`ScriptExecutionResult.settlement_receipt` 是另一条独立 typed channel：有 primary Capture 时必须与 `(capture_kind, capture_id)` 精确匹配，无 Capture 时为 `None`，不能从 authored evidence 推断。
- 真实 SQLite Engine commit 事件回归已证明：非隔离 staging 成功和 production 成功各发生一次物理 root commit；governance、record 或 projection 的 commit 前平台失败均为零 commit 且 durable row counts 不变；双 SQLite 隔离 fixture 明确观察到 trial 写事务提交、按 identity 重读的只读事务结束、public 写事务提交。它证明刻意的两阶段写入顺序和完整 record 不跨边界，不证明 PostgreSQL schema/锁行为。
- package `render_url` 统一在 rollback-only SAVEPOINT 与 script commit guard 内执行：它能读取同一外层事务刚写入、尚未提交的 record，但其 ORM/flush/raw SQL 对 record、Artifact、package/governance 的任何 mutation 都在 `RenderResult` 完整物化后强制回滚；render 直接 `commit()` 仍会拒绝并使脚本根事务失败。SAVEPOINT rollback 结果不确定时根事务被标记为 aborted，不能继续提交。isolated public settlement 的未知 commit 异常统一包装为 non-durable `SiteAiPlatformPersistenceError`，不得被当成 authored package failure 或允许 Frontier 推进。
- 主线 capture、auto-generation 和 worker log 已经过固定 schema、有界条数/字符串的 projector；MB 级 raw/agent/DOM/record 内容不会被复制进 Archive/Frontier envelope。
- file-backed SQLite、两个独立 Session 的 worker-runtime 回归已证明：`run_capture` 返回前 commit，父 Session 可立即复核 Capture+Replay 与请求 URL并签发 settlement receipt；未提交或 rollback 的 worker Capture 对父 Session 不可见。另有真实 `spawn` synthetic child 回归覆盖严格 64 KiB JSON Pipe、成功 result、result 前故障退出、调用线程被 `BaseException` 中断、忽略 SIGTERM 后 SIGKILL+waitpid/reap 以及 timeout 后无 late write；只有确认 reap 才释放并发槽。它证明进程/IPC/终止协议，不冒充生产 `_execute_capture` + 子进程 `SessionLocal` 的端到端数据库初始化测试。
- Sweep durable success/reuse 必须携带 matching typed GET receipt；flush 先批量重证 Capture+Replay、Artifact dependency、ArtifactFile extent 与物理 bytes，再在同一事务写 URL outcome、cursor 并 commit。URL success/failure UPDATE 以 `last_attempted_at IS NULL OR last_attempted_at < attempted_at` 做时间戳 CAS，因此 stale outcome 不能覆盖较新状态，commit acknowledgement 丢失后的同一 failure batch 重放也不会重复计数。flush 未确认时保留内存 outcomes 且不推进内存 watermark；rollover 未确认时清空并从 durable `SweepState` 重载。
- `WorkerExecutionOutcomeUnknown` 与 authored/平台 `BaseException` 均不能伪造成 durable outcome：Frontier/CrawlPool 回滚当前 Session，把 selection 非耐久地恢复到同一 FIFO，不写 URL failure、不推进 cursor；重复 recovery 不重复入队。root UoW、ScriptExecution、PlanRunner、Sweep flush/rollover 都先尝试 rollback，rollback 同时失败时用 `BaseExceptionGroup` 保留原异常与清理异常。
- Archive 的可选 readability signal 对 local Artifact 只读取 64 KiB 物理前缀，不再为了截断结果先加载完整对象；未知 storage backend 若不能证明 bounded prefix read，则省略该可选信号而不是执行无界读取。
- schema readiness 不再只看表/列或索引列集合：现在比较索引名称、列顺序、unique 与 dialect partial predicate，比较命名 UNIQUE、FK 列/目标/ondelete/onupdate 及 CHECK 名称/表达式；缺少 Artifact `(size_bytes, content_hash)` 唯一约束或出现额外会改变写语义的 UNIQUE/FK/CHECK 均 not-ready，普通附加非唯一索引仍允许。
- site_ai 生产 agent 已收敛为唯一 autonomous build surface：select/write/author/repair phase、restart/no-write 控制、fresh provider fallback 与 production staged 双轨均已删除；旧 `MCP_PHASE` 只保留显式拒绝门。Claude `workspace-write` 因没有经过 canary 的 OS 级写隔离而在启动 CLI 前 fail-closed，read-only 又不得挂载 mutable build MCP；provider 成败/超时只记录脱敏白名单 telemetry。

### 1.2 尚未验证

- 生产页级 CPU profile 与 HTML 页面尺寸分布；
- 真实 Playwright 调用率、launch/navigation 分段耗时与 P95；
- PostgreSQL 生产规模 EXPLAIN、锁竞争与批量拐点；
- 生产 `_execute_capture` + 子进程 `SessionLocal` 初始化的真实端到端 spawn，以及 PostgreSQL 下 commit-before-result 故障注入；进程/JSON Pipe/超时终止与 reap 已由 synthetic spawn child 验证，不再把旧 ProcessPool `future.cancel()` 当作 running task 终止保证；
- 长跑 FTRL 活跃桶增长、checkpoint 大小/耗时；
- packfile 断电注入与真实文件系统 crash-consistency；
- 当前 WebKB 数字是否已按最新 visible-DOM scorer 重跑；
- hostile same-UID 并发写者下达到 `openat2`/`renameat2(RENAME_NOREPLACE)` 级别的路径 TOCTOU 证明；当前实现拒绝 symlink 并复验 inode，但不宣称抵御拥有同 UID 且刻意在系统调用间换树的攻击者；
- promotion recovery、Git prepared ref 的自动 startup reconciler；当前 crash orphan 可识别且 fail-closed，但仍需人工对账；
- approval 最终结算仍会在持有治理锁时执行 package filesystem 与 detached Git prepare I/O，尚无生产延迟和锁竞争数据；
- review audit 在 DB commit 后的文件/Git publication 发生永久 I/O 故障时可能丢失，当前选择是既不回滚，也不把已完成的数据库事务伪报为失败。

因此性能优先级是待基准验证的假设，不能写成已证实收益。

## 2. 目标架构：脚本保存、运行时原子化、主线最小化

```text
Frontier / Archive 主线
  选择 URL、预算、调用脚本
              │
              ▼
脚本
  fetch / auth / Playwright / DOM parse / 评分 / 发现
  生成 Artifact 与有界 DOM/主题特征
  调用 store_capture / URL batch / record bulk 能力
              │
              ▼
ScriptUnitOfWork（共享运行时能力，不是主线业务）
  Artifact + Capture + Replay + script-owned URL/record writes
  有界 flush / 批量核验 → before-commit durability barrier → 单次 commit
              │
              ▼
主线只接收 typed receipt
  capture ref + outcome + bounded feedback
              │
              ▼
Frontier outcome / watermark（后续独立事务）
  只接纳已经提交并复核的 durable capture
```

上述“单次 commit”适用于 production 与不使用独立 schema 的执行路径。PostgreSQL isolated trial 是刻意保留的两写事务例外：Capture/Replay、trial record row 与 render 证明先在隔离 trial schema 的根事务中提交；离开隔离上下文后，平台只凭精确 `(row_id, content_hash)` identity 重读 trial rows，随后把 raw/derived Artifact 提升、public record 写入和 trial governance 放进 public 根事务。两次写 commit 之间不虚构原子性；public promotion 失败可以留下仅隔离 schema 可见的 trial 事实，但不得留下错误 public 引用、返回 public durable success，或允许 sweep cursor 越过该 URL。

### 2.1 `store_capture` 的语义

`store_capture` 是“保存一次抓取结果”，不是恢复：

- 解析/创建 URL 或 POST request body；
- 保存 Artifact 物理字节及 Artifact 行；
- 写 GetCapture/PostCapture；
- 在同一事务写 Replay URL-key 索引；
- 产生平台可信的 `RecordedCapture`/receipt。

以后按 URL-key 查 Capture、读取 Artifact、render 的过程才是 replay/恢复。

### 2.2 主线返回契约

已落地的跨边界核心类型是紧凑的 Capture settlement proof，而不是脚本自由返回值；省略非关键 import 后的结构如下：

```python
@dataclass(frozen=True, slots=True)
class CaptureSettlementReceipt:
    capture: CaptureReplayPersistenceIdentity
    artifacts: tuple[ArtifactPersistenceIdentity, ...]

@dataclass(slots=True)
class ScriptExecutionResult:
    script_path: str
    capture_id: int | None
    capture_kind: str | None
    script_id: int
    result: dict | None = None
    is_trial: bool = False
    trial_run_id: int | None = None
    worker_logs: list[dict[str, object]] = field(default_factory=list)
    saved_record_count: int | None = None
    settlement_receipt: CaptureSettlementReceipt | None = None
```

有 primary Capture 时，receipt 必须与 `(capture_kind, capture_id)` 精确匹配；无 Capture 时必须为 `None`。Frontier 的完整版本化 `FrontierFeedback` dataclass 仍是 W4 待办；当前消费的是 allowlist projector 产生的有界 evidence，而 durable GET success/reuse 已强制携带 matching receipt。完整 DOM、HTML、raw bytes、site-specific record view 和发现 URL 大列表不得穿透到 Frontier 主线。嵌套脚本内部仍可自由传值，但平台主线只消费 typed receipt。

这里的“脚本能力最大”不是让脚本把内部对象返回给主线，而是让 fetch、DOM 解析、站点规则、特征生成和保存都在脚本/共享 runtime 内完成；“主线最小”是主线只拿到可信 capture ref、outcome 与有界特征。

### 2.3 正确性失败模型

| 状态 | 允许 |
|---|---|
| 整个 capture bundle 未提交 | 是 |
| 文件已追加、数据库回滚，留下无引用尾部 | 是 |
| Artifact/Capture/Replay 先耐久提交，随后 durable outcome/sweep cursor 在独立事务提交 | 是 |
| Capture 已提交但父 URL 不存在、声明引用的 active Artifact 不存在、COMPLETED GET/POST 无 response Artifact，或 POST 的 RequestBody/request Artifact 图不完整 | 否 |
| Artifact metadata 与 store-time receipt 不同、`ArtifactFile.written_bytes` 不覆盖 range，或 pack bytes 缺失/截断/同尺寸损坏 | 否 |
| active/可服务 Capture 缺匹配 Replay，或 Replay 指向不存在/错误 Capture | 否 |
| sweep cursor 已越过该 URL 但 Capture/Replay 尚未提交或未验证 | 否 |

数据库与文件系统不能组成真正的单一事务，因此有意选择“先文件耐久、后数据库提交”。在所依赖的 fsync 与文件系统语义成立时，目标失败模型是崩溃最多产生数据库不可见的 orphan，而不产生数据库引用的 missing bytes；真实断电 crash-consistency 仍属未验证边界。

### 2.4 数据库批量性能契约

批量化以正确性为前提，并且必须有界：

- 可缓冲的 URL write-set 同时受行数、估算字节数和最长等待时间限制，任一阈值触发 flush；同步执行的 record/custom-table primitive 不等待凑批，而是先受 rows/bytes/columns/bind-parameter 硬边界约束，再立即有界分块；
- 按父表到子表的依赖顺序写入，使用 conflict-safe bulk INSERT/RETURNING 取回可信 identity；
- Capture settlement receipt 最多 4,096 条；Capture/Replay、RequestBody、Artifact 与 ArtifactFile metadata 以固定 500-row chunk 加载、刷新和锁定，不按 Capture 执行数据库 N+1。Artifact identity 按 id 去重并检测冲突，物理 bytes 按 `(file_id, offset, size, hash)` 去重后每个 range 只流式验证一次；
- production 与非隔离 staging 中，脚本根事务内的 Artifact、Capture、Replay、发现 URL 与 SiteAI record 必须作为一个依赖一致的写入单元；任一外键、Replay 校验或 durability barrier 失败则该根事务回滚。PostgreSQL isolated trial 按上文两事务模型执行，每个事务内部仍必须关系完整；
- Frontier durable outcome/sweep cursor **不与 Capture 共用同一数据库事务**：`execute_url` 必须先完成 Capture/Replay 根提交或对 reuse/worker 结果取得数据库耐久证明，返回 matching GET receipt 后 Frontier 才可缓冲 durable outcome；Sweep 在写 URL/cursor 前再次批量重证关系、metadata、extent 与物理 bytes；
- 允许整个脚本根事务未提交，允许文件系统留下数据库不可见的 orphan/tail；禁止只提交父子关系的一部分，也禁止持久化 sweep cursor 越过未验证或未提交的 Capture/Replay；
- 非 DB 网络请求不得被数据库重试重发；DOM/record validation 应尽可能在持久化前完成，但必须保留 commit 前 fail-closed 校验，使其失败能够回滚整个脚本根事务。

当前已完成有界 URL dependency batch、SiteAI record bulk UPSERT/lifecycle bulk UPDATE、Capture settlement 固定 chunk 批量重证、每物理 range 一次 bytes proof 和统一根 commit；Artifact/Capture/Replay 的写入本身仍以逐 capture ORM/flush 为主，通用跨实体 bulk write-set 与不重发网络的 DB retry 尚未完成，不能宣称数据库批量化整体完工。

## 3. 事实盘点与修正

### 3.1 当前事实：已修复边界与剩余问题

1. 标准 HTML 路径已经能把一次预建 selectolax document 交给 hub/discovery 共用；但 stdlib readable/topic 路径及 site-specific record extraction 尚未统一，生产 CPU 占比也未 profile，因此 W3 只能记部分完成。
2. Playwright 主 capture、login、captcha 已统一为一次 `goto` 加有界 settle，TimeoutError 不再触发第二次导航；三处仍各自 cold launch Chromium，且 launch/navigation/P95 插桩未完成。
3. 标准 `platform_store` 的 Replay 双 upsert 已消除；`store_capture` 以自身 savepoint 保证 direct-store 的 Capture/Replay/GET URL 状态要么一起成功、要么一起回滚，不能靠调用脚本不捕获异常来维持完整性。live-fetch Capture 旁路已补 strict Replay；成功 refresh 先锁 URL，再按稳定顺序锁旧 Capture/Replay，只有旧 active Capture 与旧 Replay 一一对应时才会同事务淘汰旧链，失败 refresh 保留最后成功 Capture。reuse proof 则锁住既有 Capture/Replay 直到根结算，阻止并发 refresh 在 proof 与 commit 之间替换被返回的 pair；该并发保证已由 SQLite 双 Session fixture 证明，PostgreSQL 仍待真实并发验证。Draft Live Gate 已删除 authored-dict fallback。仓库内生产脚本已统一走 `ScriptBase/store_capture`；通用 `script_execution`、worker、Archive 与 Frontier 的迁移 fallback 也已删除，并由版本化 IPC envelope、exact UoW ledger 与数据库复核替代。
4. `url_pool.flush_with_history` 已按 ApexDomain → FullDomain → GetUrl 的依赖序批量 UPSERT/RETURNING，以 scheme set 同时维护 `seen_http/seen_https`，失败保留 pending write-set 供外层 rollback/retry。单批 rows/bytes/delay 与根事务 rows/bytes 是两层硬边界；重复 URL 也计入根预算，不能借去重绕过。真实 PostgreSQL conflict、参数拐点和并发锁行为尚未验证。
5. `DriftItem` 仍没有稳定 typed locus；仅增加 `page_start/page_end` 不能满足 JSON-Pointer 式结构定位。
6. local artifact 已从“每 put fsync”改为“每次正常根 commit 尝试对每个 dirty pack 执行一次 fsync”；ledger 记录每个 path 的最大 `required_end`，barrier 会在 fsync 前拒绝 short write 或中途截断。异常结算后的再次 commit 尝试可能重新触发 listener，不能写成整个事务生命周期绝对至多一次。复用已有 Artifact 前必须逐字节验证物理 range，不能只信 `(size, hash)` 行。store 后释放冗余 `raw_bytes` 只缩短双 body 驻留，不能消除 fetch 时的峰值。
7. local-pack inventory/health 的 key-space 错配已修复，并能检查 missing、truncation、range beyond EOF、overlap、hole/tail；whole-pack reclaim、partial compaction、payload/hash scrub 与 DB+FS 一致快照仍未完成。
8. site_ai legacy 生产双轨已删除：host 内部 phase 固定为 build，agent 返回的 ControlEnvelope wire 明确拒绝 `phase` 字段；select/write/author/repair MCP surface、no-write/restart、fresh provider fallback、`MCP_PHASE` 分派和 staged workflow 均不再可达，旧环境变量只会触发 fail-closed。`agent_generation` 与 supervisor 已拆至紧致的单轨编排，历史 benchmark 文字不构成生产入口。
9. capture 请求与 transport 也已收为单轨：外部/API/脚本调用只接受顶层 `request_method`，旧顶层 `method` 显式拒绝；`ScriptRequestSpec.method` 仅是规范化后的内部字段。URL-only `capture_transport` hook、loader 探测、生成模板 transport import/参数和唯一 requests transport policy map 已删除；默认 HTTP 与 Playwright 都实现唯一 typed `request_transport(ScriptRequestSpec)` seam，旧 authored hook 在类定义或 contract load 时 fail-closed。
10. 主线结果泄漏已收窄：capture result、自动生成结果与 worker logs 经过 allowlist projector；完整 record/HTML 不进入 `ScriptExecutionResult`、Archive 或 Frontier。`saved_record_count` 与 `settlement_receipt` 分别走平台 typed channel；前者来自实际 record row identities，后者在进程内根结算前或 worker 父侧 durable DB/URL 可见性复核后签发。HTML 只按可信 Capture identity 从 Artifact storage 读取。
11. Capture 与 record Artifact 已分离：COMPLETED GET/POST 的 response Artifact 指向原始响应字节，非完成 Capture 可以没有 response Artifact；任何声明的 response 引用和 POST 必备的 RequestBody/request Artifact 都必须解析为 active row。SiteAI useful JSON 是独立派生 Artifact，record 的 `useful_payload` 引用派生 identity，平台覆盖的 `source_capture` 引用成功 Capture 的 raw identity。历史验收只认 exact-shape `source_capture`，不回退到 useful JSON 或按 URL 猜测；`content_type` 最多 512 UTF-8 bytes，同一 Artifact 最多 8 个 content-type variants，单 Artifact raw bytes 最多 128 MiB、合计最多 512 MiB，decoded HTML cache 合计最多 512 MiB。根 proof 合并不可省略的 Capture receipt dependencies 与 standalone trace，再批量锁行并逐物理 range 验证 size/hash；缺 ref、损坏、storage 故障、预算超限或把 derived JSON 冒充 HTML 都会 fail-closed。
12. SiteAI record 已按 durable identity 做 bounded bulk UPSERT/RETURNING；原始输入在复制、去重和 SQL 前受调用级总 rows/bytes 与单项 bytes 限制，重复 identity 不能绕过输入预算。多 chunk UPSERT 与 lifecycle transition 各自有 savepoint：record UPSERT 的 RETURNING identity 必须精确匹配请求 identity，lifecycle UPDATE rowcount 必须精确匹配 `limit + 1` 预检计数；render-by-URL 也以 `limit + 1` fail-closed。active durable identity 纳入 `record_type` 并改用 partial unique index，使任意多条 soft-deleted history 可共存而 active row 仍唯一；0101 只在 legacy identity 路径清空 derived record rows，已是目标 schema 时保留 canonical rows。
13. candidate approval 必须存在唯一匹配 package/apex/script/staging_run 的 `status=candidate AND acceptance_status=accepted` TrialRun；staging 只做 bounded existence/preflight。文件发布与 DB savepoint 按正确退出顺序绑定，`RELEASE` 结果不确定时先恢复文件再 root rollback，调用者即使捕获异常后另行 commit 也不能提交半审批状态。
14. 自定义脚本表的逻辑名以无碰撞、63-byte fail-closed 的 `wa_custom_<script_id>_<name>` 映射绑定脚本所有权；DDL/write/select/update/delete 全部只使用该物理名，因而脚本不能借自定义表 API 读写核心 relation 或另一脚本的表，且不保留旧全局表兼容入口。CRUD 已有 rows/bytes/columns/bind-parameter 硬边界：write 是分块 multi-VALUES + RETURNING，select 流式计数并限制总返回 bytes，update/delete 先有界锁定 id 再集合 mutation，所有写 primitive 自带 savepoint。write rows/bytes 与 mutation rows 还分别进入 parent/child frame 共用的根事务 ledger，重复调用不能绕过总预算，nested 失败恢复调用前 checkpoint，根结算统一清空。`CREATE TABLE IF NOT EXISTS` 后还会按当前 search path 精确核验列、类型、nullable/default/generated/identity 与 `id BIGINT PRIMARY KEY` 自增契约，不把同名错误 schema 报为成功。
15. generation/rewrite 的长 agent turn 已从整段持有 `ApexDomain FOR UPDATE` 改成短事务 durable lease：reservation 先提交，agent 与 token-namespaced package prepare 在锁外运行，最终重取治理锁并对 token/expiry/subject-version 做 CAS 后才 publish/commit。agent 只接收删除 lease token 的不可变 Apex snapshot，旧 owner 清理使用 owner CAS，不能释放 takeover owner；并发 fixture 已覆盖 stale/expired/replaced result、Apex route/status/hostname/delete 漂移和 rewrite package subject 漂移。
16. package promotion、approval Git 与 review audit 已按 DB 根事务结算：文件 gate/backup 在 DB commit 前建立，detached Git commit 由 prepared ref 保活，JSONL audit 在 commit 后 COW 发布。确认的根 rollback 不发布 Git/audit，并恢复 package。nested rollback 或 SAVEPOINT membership 不确定时不猜测根事务结果，而是保留 recovery/prepared ref 并保持 package gate 关闭。该设计允许可识别 orphan 或 audit 丢失，但不允许旧结算覆盖新 package ref、错误恢复 package 树或把 DB rollback 记录成已发布。
17. plan process 的 package 顶层 import 已改成 lazy convenience exports；一次本机施工 checkpoint 中，相关测试模块导入约由 7.8 秒降至 1.4 秒，该数字不是跨环境性能结论。另设最大 300 秒的 platform startup hard timeout。脚本 wall-clock/no-progress 预算只从 child 完成平台 bootstrap 并发送 `started` 后计时，避免把健康的 interpreter/DB 初始化误算成 authored script 卡死。
18. 普通 capture/apply-schema worker 已删除无法终止 running future 的 `ProcessPoolExecutor`；每个请求使用独立 `spawn` + `setsid` child，`BoundedSemaphore` 限制并发，结果只接受固定键集、最大 64 KiB 的 JSON Pipe envelope。timeout、EOF、child crash、调用线程中断、oversize/invalid result 以及“副作用可能已提交但未收到完整结果”都会 TERM→grace→KILL→reap，只有确认回收才释放槽；未知结果抛 typed `WorkerExecutionOutcomeUnknown`。父侧只有在 Capture durable 可见并复核后才签发 receipt；Frontier 对无 receipt/unknown outcome 做 non-durable FIFO defer，不写 failure、不推进 cursor。

### 3.2 原审计中必须修正的说法

- “每成功 capture 双 upsert”改为“标准新建 capture 路径”；fresh store、reuse、trial 与 worker transport 必须分别列契约，legacy authored return 不再是支持来源。
- “HTML 解析发生在网络/DB 前”不准确：`standard_capture` 先 fetch/store，再评分与发现。
- “FTRL 无界”不准确：feature id 受 `HASH_DIM=2**22` 限制；实际问题是三个 Python dict 的高内存上限和 checkpoint 开销。
- permission-lease 旧措辞与 repository-structure/frontier/notifications 描述在当前 dirty tree 已修正，不得继续列为未施工。
- local-pack cleanup 与单 range `delete_key` 已 fail-closed，inventory/health/live-range 核心也已接线；待办是受控 whole-pack reclaim、partial compaction 与一致快照，不是绕过删除禁令。
- W9a 只解决 wait/双导航，不解决 cold launch 根因；browser pool 是否做由真实数据触发。
- W11b 在 store 后清 `raw_bytes` 只能缩短驻留，不能消除 fetch 时已经发生的峰值双份内存。

### 3.3 明确不做

| 项 | 理由 |
|---|---|
| useful-text SHA/SimHash/LRU/duplicate reward | 用户明确暂不做页面重复内容 |
| `content_signature` 唯一索引 | 内容去重/内容身份唯一索引只允许 Artifact `(size_bytes, content_hash)`；不影响 URL 等关系身份约束 |
| challenge/blocked → 主题 reward=0 | transport censoring 不是主题不相关 |
| best-first 取代 id sweep | 破坏既定调度完整性契约 |
| 跨 Pod 配额、billing、WARC/WACZ、运行时 LLM | 当前范围外 |
| 未 profile 先 prune FTRL 或建 browser pool | 行为/故障面大，缺少触发数据 |

## 4. 修订后的执行工作包

### W0 — 文档诚实与可复现基线

当前状态：**部分完成**。本文件已绑定当前 dirty tree 并区分定向、全量与生产验证；最终 commit/push identity 由 SCM 与交付说明记录，不在包含自身的 commit 内虚构自引用 digest。最新 benchmark 数据 digest 和历史 tombstone allowlist 尚未统一固化。

- 保留当前 dirty tree 状态、测试命令、policy/model/data digest；性能报告必须记录 commit 与 diff 状态。
- 已更新 permission-lease 的 GeneratedSpec/HTTP 旧措辞。
- `repository-structure.md` 已将 frontier 改为 `get_urls`/`post_urls`/sweep/crawl_plans；无消费者的 notifications 已标记为 dead debt，没有假装文件不存在。
- 文档验收应只扫描指定现行章节；历史 tombstone 的统一 allowlist 尚未固化，禁止用全仓 `rg` 假判绿。

### W1 — 取消：页面重复内容

当前状态：**按范围完成并删除死实现**。本轮不实现页面相似/重复判定；readable-text SHA/SimHash/块摘要、term-mining exact-content 合并与 shadow SimHash、duplicate reward、未接线的 Frontier signature stub 及 `get_urls.content_signature` 物理列均已删除。0102 只负责从旧库删除该 nullable legacy 列；不新增页面内容索引、训练或门控。内容身份只按 Artifact `(size_bytes, content_hash)` 精确字节复用；codec、可重放性、审计和 Artifact 完整性所需的哈希不属于页面去重，继续保留。

### W2 — Script-owned capture receipt 与 replay 单一所有权

目标：保存动作由脚本调用的共享原语完成；主线不补写标准 capture。

当前状态：**单一 Capture envelope、跨边界 settlement receipt、script/runtime 内 record 保存与 SQLite settlement 回归已落地，生产规模验证仍未完成**。fresh/reuse 会签发包含 Capture+Replay 内容身份及完整 response/request Artifact identities 的 `CaptureSettlementReceipt`；进程内 primary receipt 在根结算前保留，worker 父侧在 durable 可见性复核后签发，并通过 `ScriptExecutionResult.settlement_receipt` 交给 Frontier。根结算先 `flush()`，以锁定且 `populate_existing` 的固定 500-row chunks 重证关系和 metadata，再合并 receipt dependencies 与 standalone trace 验证 pack extent/bytes。完整 record/HTML 不穿透主线；reuse pair 的锁保持到根 commit。真实 PostgreSQL 并发与生产 worker 端到端初始化仍未验证。

1. ScriptExecution/worker 主线的新 capture 持久化 origin 只有 `platform_store`；worker transport 与 trial 状态是正交维度，不伪装成持久化来源。独立 live-fetch/operator 旁路明确拥有并结算自己的根事务。
2. `store_capture` 是储存抓取结果，不是恢复。它在自身 savepoint 与调用者根事务内写 Artifact、Capture、Replay 和 GET URL attempt/success 状态，并向 runtime 记录 immutable `RecordedCapture`；任一步失败都会回滚该 primitive 的全部数据库关系，即使 authored script 捕获异常也不能留下部分关系。已经 append 的物理字节不会倒写撤销，允许成为无数据库引用的 tail/orphan。POST 不写 GET URL 状态。
3. 进程内执行忽略脚本自由返回值，只读取本帧 `runtime.primary_capture()`：
   - fresh store 必须有 `platform_store` 来源，并在 `pending_platform_stores` 中存在唯一 matching `CaptureSettlementReceipt`；
   - primary reuse 不伪造 fresh-store entry，而是在 `pending_reuses` 中记录由既有 Capture+Replay 与 response/request Artifact 图签发的 receipt，并对既有 pair 持 settlement lock 到根 commit；同一根事务仍可产生 auxiliary Artifact、自定义表或普通 ORM 写入。所有 Capture receipt dependencies 与 standalone Artifact trace 在最终 physical proof 中合并验证；
   - authored dict、手工返回但未写入 runtime 的 `RecordedCapture`、错误 kind/id 或缺少持久化证明都不得成为主线 capture。
4. worker IPC 使用唯一的固定版本化 envelope：

   ```python
   {
       "schema_version": 1,
       "capture": {
           "kind": "get",
           "id": 19,
           "evidence": {...bounded projection...},
       },
   }
   # 没有 runtime capture 时：
   {"schema_version": 1, "capture": None}
   ```

   父进程精确拒绝错误版本、缺键、多余键、错误类型与非法 identity；收到 Capture 后先按请求 URL 复核 durable Capture+Replay，再签发包含 Artifact dependencies 的 receipt。父侧签发不把 `FOR UPDATE` 锁泄漏到返回边界；最终 Sweep flush 会重新锁定并复证关系、metadata、extent 与物理 bytes。失败直接传播 non-durable persistence error，不降级、不补写。
5. Archive/Frontier 只消费已验证的 typed execution result，不再解释脚本 dict、不再根据 receipt 猜来源，也不再补写 Replay。
6. 主线 envelope 只携带 capture ref、outcome 与 `project_capture_result` 允许的有界调度/学习证据；不携带 HTML、raw body、完整 DOM、record view 或发现 URL 大列表。
7. `store_capture` 的 record-producing 路径必须调用 runtime writer；configured writer 未调用、重复调用、返回未类型化 receipt、泄漏 `record_view`/`saved_records`、保存数与 `(row_id, content_hash)` identities 不一致，或 root commit 前任一 row 缺失、软删、内容改变，均 fail-closed 并回滚。最终 proof 显式 `flush()`，再以锁定且 `populate_existing` 的查询覆盖 Session identity-map 旧值。worker 进程边界在尚不能原子执行该 writer 前明确拒绝 SiteAI record 保存，不退回旧 consumer/IPC record payload。
8. COMPLETED GET/POST 的 response Artifact 保存 raw response，合法空响应仍有 size=0 Artifact；非完成 Capture 可以没有 response Artifact，但任何声明引用都必须解析为 active row。POST 还始终要求 RequestBody 及其 active request Artifact。SiteAI derived useful JSON 与 raw response 分离，codec/historical acceptance 只据可信 raw source 读取并验证。
9. Capture、Artifact trace 与 record identity ledger 都有根事务上限和 nested restore。Capture receipt 自身携带不可省略的 Artifact dependency；根 proof 合并 receipt dependencies 与 standalone trace，按 artifact id 检测冲突、按物理 range 去重验证。Artifact trace 的 `ensure()` 使用 artifact-id 索引，restore/clear 同步维护。
10. trial capture 的 Replay 与 SiteAI record row 写在隔离 schema；trial write commit 后只交接精确 `(row_id, content_hash)`，public settlement 重新读取且内容完全匹配才可提升 raw `source_capture`/derived `useful_payload` Artifact并批量写 public record，同时移除 trial-local `source_capture_id`。`TrialCapturedResult` 不携带可验证的 public GET Capture，因此 Frontier 不得把它记录为 public durable outcome；该 URL 必须留在 FIFO pending，使持久化 sweep cursor 不能越过它。
11. fresh、reuse、仅 auxiliary write 与 worker/trial 的成功执行遵循同一 fail-closed 结算契约：先 flush/验证 Capture proof、typed record receipt、公开 projection 与所有 pending ledger，再结算各自拥有的根事务；不能因复用既有 primary Capture 而漏提交同事务新写入，也不能让 Session close 静默回滚后仍返回成功。root settlement、ScriptExecution cleanup 与 Sweep flush/rollover 都覆盖 `BaseException`；`KeyboardInterrupt`/`SystemExit` 也先尝试 rollback，rollback 双失败以 `BaseExceptionGroup` 保留两侧异常。真实 Engine 事件测试证明非隔离 staging 与 production 成功各一次 root commit，三个 commit 前平台失败 seam 均为零 commit；isolated trial 则刻意分为 trial 写与 public 写两个事务，中间只按 identity 重读验证。
12. SiteAI 配置 typed record writer 时，只把健康 TTL `reuse` 改成 fresh fetch，避免复用旧 Capture 却没有生成本次 record；recent-failure backoff 的 `defer` 仍保留并抛出 `CaptureDeferred`。SiteAI/Archive/Frontier 都把该异常视为调度延后，不冻结 package、不记录 durable URL failure、不推进 cursor。
13. nested route 中不产生 record 的 child Capture 可作为辅助 Capture+Replay 加入共享根 UoW；child 一旦提交非空 `record_view`，共享 record UoW 会被永久 poison 到根 rollback，父脚本即使捕获异常也不能继续提交。record writer 只允许根 frame 调用一次，不保留 parent/child 双 writer 或完整 record 回传兼容路径。
14. record 内 `artifact_refs` 按 JSON 全树递归收集、验证和 trial→public 重写，不只处理顶层字段；同一 trial/public 数字 id 碰撞时也按已证明的 `(id, pack location)` identity 重写，缺失、歧义、未授权或重写后残留 trial identity 均 fail-closed。
15. package `render_url` 是 authored read/validation surface：在 rollback-only SAVEPOINT 中可见外层未提交 record，但所有 ORM/raw SQL mutation 在返回前被丢弃；直接 commit 仍由 Session guard 拒绝并使根事务回滚，SAVEPOINT settlement 不确定则根事务永久 fail-closed 到显式 root rollback。

验收：

- fresh standard capture 只写一次 Replay；reuse 不新增 Replay upsert，而是复核既有 Capture+Replay 与本次请求 URL 的一致性；
- reuse proof 未根结算时，并发 live refresh 不得替换该 Capture+Replay pair；refresh 完成后旧 Capture、旧 Replay、新 active pair 与 URL last-capture identity 必须一致；
- Replay 写失败时同一脚本根事务内的 URL/Artifact/Capture/record 不提交，且不得生成可 settle 该 URL 的 durable outcome；
- capture 成功后 URL-key replay 可查；
- fresh store、reuse、worker、trial 各有明确测试；authored dict/显式返回对象和旧 worker payload 有拒绝测试；
- trial schema 缺 Replay 表必须在执行前/写入时 fail-closed；public promoted record 不得保留 trial-local capture FK-like identity；TrialCapturedResult 必须保持 public GET URL 为 FIFO pending，sweep cursor 不得越过该 URL；
- worker schema 的版本、精确键集、类型与父侧 DB/URL 复核均有 fail-closed 测试；
- in-process 与 worker 路径都必须返回 matching primary receipt；省略 Capture Artifact dependency、active Artifact 缺失/软删、`written_bytes` 不足、同尺寸 pack 损坏或清空 standalone trace 均阻断结算；
- caller 收到 capture 成功前脚本根事务已经耐久提交；Frontier 缺 receipt、kind/id 不匹配或复证失败时保持 FIFO pending，不推进持久化 sweep cursor。

### W3 — 脚本内 HTML 单树解析

当前状态：**部分完成**。PR3a 的预建 document 传递与 hub/discovery 复用已实现并有回归 fixture；尚无覆盖整个 standard capture 的 `parse_html <= 1` 计数验收，PR3b 也未由 CPU microbenchmark 触发。

PR3a：

- `standard_capture` 构造一次 selectolax document；hub 与 discovery 共用。
- `HtmlDiscoveryContext` 接收预建 document。
- 暂不折叠 hub/discovery 语义；先保持所有 `a[href]` occurrence、hard-rejected/canonical duplicate 和自定义 extractor/evaluator 行为。
- 当前 fixture 证明 hub/discovery 可共用传入 document；仍需新增 whole-path 计数验收 `parse_html <= 1`，stdlib feed 暂允许 2 次。

PR3b 只有在 microbenchmark 显示 stdlib feed 为显著热点后，才合并 readable-text/topic/readability 文本遍历。

### W4 — 训练入口收窄修复

当前状态：**部分完成**。header-less HTML 已能依赖平台 `is_html_capture` 证据进入训练，challenge/blocked 未被改成主题负例，Frontier 只消费有界投影；示意中的版本化强类型 `FrontierFeedback` 仍未完全替代 dict envelope。

- header-less HTML 与脚本 `is_html_capture`/magic 判定对齐。
- challenge/blocked 继续丢弃 pending，只记录 transport/domain-health 观测。
- 主线只消费 projector 生成的有界 feedback；不重新解析 HTML。完整 `FrontierFeedback` dataclass 替代剩余 dict seam 仍是待办。
- 不取消 k 上界，不做全量延迟监督。

### W5 — WebKB warm/prequential 与 admission 实验

当前状态：**未完成且最新结果未验证**。现有 benchmark 能表达 admission policy，但尚未按当前 dirty scorer 重跑本文要求的 fold-isolated warm/prequential 与 admission scan。

- 删除“补 `score_link_for_benchmark` cold parity”的过时前提；当前 `_cold_start_priority` 已调用生产 scorer/fusion。
- 重新生成当前 scorer baseline，记录 working-tree、数据、policy/profile/model digest。
- fold-specific train/heldout 隔离，禁止任意 WAFT 注入造成 heldout 泄漏。
- 增加 warm/prequential replay 与重复 link occurrence strongest 语义 fixture。
- 优先扫描 admission floor/quota/probability；现有报告已显示 admission starvation，应先于解释 FTRL 改善。

### W6 — scheme-safe domain/URL 批量写

当前状态：**部分完成，代码核心已落地**。有界 URL pool 已按 ApexDomain → FullDomain → GetUrl 依赖序批量 UPSERT/RETURNING，保留 scheme flags、partial-index 与 soft-delete 语义；`seen_at` 在 staging 边界统一转成 UTC，避免 SQLite wall-clock 与 PostgreSQL timestamptz 对同一瞬间产生不同 first/last 结果。全新 URL 批只执行一次逻辑 GetUrl INSERT 阶段；混合批先以 DO NOTHING + RETURNING 精确区分本次新建行，再只对冲突 identity 做有界集合更新。每个物理 SQL 还受 32,768 bind 参数预算，ApexDomain/GetUrl 按 `11 × rows + 2`、FullDomain 按 `4 × rows + 2` 自动分块；record UPSERT 则按 `12 × rows + 1` 分块。默认 256 行仍各为单条，超大合法配置不会越过协议参数上限。SQLite 定向测试及 PostgreSQL SQL 编译检查已通过，但真实 PostgreSQL 并发 conflict、rollback/锁竞争、EXPLAIN 和批量拐点未验证。

- `flush_with_history` 在一次批内按 `(apex, subdomain, scheme)` 或“host 聚合 + scheme set”解析，确保 `seen_http/seen_https` 都被更新。
- 同 full domain 的 N 个 URL 不再逐条查询/create；ApexDomain/FullDomain/GetUrl 的 RETURNING 结果以 `populate_existing` 刷新同 Session 已加载对象，不能让调用方继续观察旧 soft-delete/scheme 状态。
- GetUrl 先对扁平 `all_url_values` 执行一次 `DO NOTHING + RETURNING`，再按 uncertainty 分组对冲突 identity 做有界集合更新，并保留 score max-merge。
- 单批使用 `script_url_buffer_max_rows`、`script_url_buffer_max_bytes`、`script_url_buffer_max_delay_ms` 三上限；容量阈值在 admission 时触发，delay 阈值只在下一次 admission、`should_flush()` 或显式 flush 时生效，没有后台 timer。
- 物理 SQL 另受固定 bind 参数硬上限并自动分块；该分块不改变逻辑 write-set、依赖顺序或完整 identity 核验。
- 根事务另受 `script_url_transaction_max_rows`、`script_url_transaction_max_bytes` 硬预算约束；预算按原始写入请求累计，identity 重复也计数，不能靠单批去重绕过。nested checkpoint/restore 同步恢复 pending write-set 与根预算。
- `UrlWriteBudgetExceeded` 穿透 gateway，不能降级成普通 route rejection 或继续报告 capture 成功。
- PostgreSQL/SQLite 都要覆盖同 host 双 scheme、并发 conflict 和 rollback 测试。

### W7 — HashedFTRL 容量观测，暂不剪枝

当前状态：**未完成**。没有足够的长跑 bucket/checkpoint 观测，不实施 prune 或异步 save。

- 先记录活跃桶数、namespace 分布、增长曲线、checkpoint bytes/save latency。
- 未定义 prediction/confidence/calibration 容差、旧 checkpoint 策略和 model/sidecar 一致性前，不实现 prune 或异步 save。

### W8 — Drift typed locus 契约

当前状态：**未完成**。typed locus schema 与迁移 fixture 尚未落地。

先定义后实现：

- `template_field_path`；
- `template_address_parts`；
- `canonical_span`；
- `raw_char_span`（不得把 Python 字符索引误称 byte offset）；
- missing-anchor 的 `nearest_anchor/window/insertion_point`。

仅有 `page_start/page_end` 不作为验收完成。

### W9 — Playwright 单导航与数据触发复用

当前状态：**部分完成**。W9a 三处单导航与 TimeoutError fixture 已完成；分段时延/调用率/P95 观测和 W9b browser pool 均未完成。

- W9a：主 capture/login/captcha 统一禁止 timeout 后二次导航；注入 TimeoutError 验收每次逻辑导航只 `goto` 一次。
- 插桩拆分 launch、navigation、settle、content、close 时延并记录调用率/P95。
- W9b browser pool 仅在 launch 被证实为主要占比后实施；必须定义 apex/session/proxy 隔离、TTL、崩溃重建和退出关闭。

### W10 — site_ai legacy 删除与单一 autonomous build surface

当前状态：**完成**。ControlEnvelope/provider schema、MCP catalog/meta/server、tools/preflight、prompt/generation guide、stdio transport 与 supervisor 均已收敛为单一 autonomous build surface；production legacy staged 入口和 Codex/Claude fresh fallback 已删除，测试迁到 build-only 契约。

- host 内部 phase 固定为 `build`，agent 返回的 ControlEnvelope wire 不得携带 `phase`；旧 `WEBARCHIVER_SITE_AI_MCP_PHASE`、select/write/author/repair 控制与旧 envelope 均显式拒绝，不保留兼容执行分支。
- provider 候选按单次 autonomous run 选择，不在一次生成中 fresh fallback 换模型/环境；失败、超时与 telemetry 走统一 supervisor 记录。
- Claude 写模式在没有经 canary 验证的 OS 写隔离时启动前 not-ready；cwd、permission mode、realpath 或事后扫描不冒充物理隔离，read-only 也不能挂 mutable build MCP。
- 保留的 `repair_targets` 是同一 autonomous session 的验证报告，不是 repair phase；历史 benchmark 中的 select/write/staged 文字只是 tombstone，不是生产可达面。

### W11 — ScriptUnitOfWork、批量耐久与 pack 完整性

#### W11a：批量数据库 Unit of Work

当前状态：**部分完成**。已有 root-shared 有界 typed Capture/Artifact/record ledger、固定 500-row Capture/Replay/dependency metadata chunks、receipt dependency 重建、每物理 range 一次 bytes proof、nested restore、BaseException-aware root settlement、Sweep receipt reproof 与时间戳 CAS，以及 URL/record/custom-table bounded bulk write；尚无通用 Artifact/Capture/Replay bulk write-set、显式批量 Artifact/Capture API 与不重发网络的 write-set DB retry。

1. 网络请求不得在 DB retry 中重发；DOM/评分/record validation 应尽可能在写入前完成，但当前 SiteAI typed record writer 仍在同一根事务内执行 codec/render 断言，这是保证失败整体回滚的刻意取舍，尚未用 profile 证明需要再拆。
2. 脚本将 URL/发现 URL 暂存到有界 write-set；Capture/Artifact ledger 也有硬行数边界，但 Artifact/Capture 行本身尚未改成通用 bulk API。
3. 统一校验后按依赖顺序批量写父表和子表，使用 conflict-safe INSERT/RETURNING。
4. SiteAI record 原始输入必须在复制、去重与 SQL 前同时检查调用级总 rows、单项 bytes、总 bytes 与每 SQL bind 参数；durable identity duplicate 也必须计入输入预算。物理 chunk 取 rows/bytes/bind 三者最小阈值，record 多 chunk UPSERT 置于自身 savepoint，并用 RETURNING 精确证明每个请求 identity；后块证明失败时不能让调用者捕获后提交前块。若未来一次脚本根事务允许多次 record store，还需增加跨调用共享总预算，不能把当前调用级上限误称为通用根预算。
5. staging clear/promote 在 UPDATE 前以 `limit + 1` fail-closed 预检受影响行数，再在自身 savepoint 执行集合 UPDATE，并要求 retired/promoted rowcount 精确等于预检；不得循环逐行 mutation，也不得静默截断。
6. Capture bundle 在脚本根事务先耐久提交；Frontier 只缓冲携带 matching GET receipt 的 durable outcome。Sweep 后续事务在更新 URL/cursor 前重新验证 receipt 的关系、metadata、extent 与物理 bytes，不虚构两次 commit 的原子性。URL outcome 以 attempt timestamp CAS；stale/commit-ack-loss 重放不覆盖较新状态或重复累计 failure。
7. 脚本执行根事务内的保存 primitive 只 flush，不自行 commit；事务边界由 script runtime/UoW 统一管理。独立 operator/MCP 命令若不嵌在脚本根事务中，则由该命令明确拥有并结算自己的根事务，不能把它误写成可参与另一个 Session 的外层 rollback。
8. 瞬时 DB 错误可复用已抓到的 write-set 重试，但不得重新发送非幂等网络请求。
9. 所有使用 SAVEPOINT 的可达数据库 primitive 共用 fail-closed settlement：Python legacy sqlite transaction mode 下，在首个 SAVEPOINT 前建立真实 physical parent transaction，避免 RELEASE 偷提交；PostgreSQL 不额外注入 BEGIN。body 失败可局部回滚，但 SAVEPOINT RELEASE/ROLLBACK 的结果一旦不确定，就必须回滚并标记根事务已中止，后续 commit 继续 fail-closed。调用者外层 rollback 必须能撤销 get-or-create、direct `store_capture`、nested `capture_url`、URL submit、record/custom-table bulk 与 trial public promotion；独立 live-fetch 则必须在自己的根事务校验失败时先 rollback，绝不返回成功。root commit、ScriptExecution cleanup、Sweep flush/rollover 均覆盖 `BaseException`；rollback/cleanup 双失败必须聚合保留，flush commit 未确认不得清除 outcome，rollover 未确认必须重载 durable state。
10. 自定义表的逻辑名先以 runtime-bound `script_id` 派生为唯一物理 relation，所有 DDL/CRUD 共用这一条解析路径，不接受 context 字段作为 owner，也不接受无前缀全局表 fallback。write/select/update/delete 同时受 rows、bytes、columns 与 bind parameters 限制；写入分块 RETURNING、查询流式有界、mutation 先锁定不超过阈值的 id 再集合更新/删除。parent/child 脚本使用各自绑定 owner 并共享一个根 ledger，insert 的 rows/bytes 与 update/delete 的 mutation rows 跨调用累计；普通失败恢复本次 checkpoint，SAVEPOINT settlement 不确定则根 rollback 并清空 ledger。同名既有物理表还必须通过精确 catalog schema 证明，不能依赖 `CREATE IF NOT EXISTS` 静默兼容。

#### W11b：before-commit durability barrier

当前状态：**部分完成，核心机制已有定向验证**。Session 级 `path -> required_end` dirty-pack、写 fd 跨写入保持到根事务结束、每次正常根 commit 尝试以 dir-fd/no-follow 重开目录链并对每个 dirty pack 一次 identity/length 复核与 fsync、durable mkdir/父目录同步、rollback orphan 收养，以及 inode replacement/unlink/short-write/truncation/sync failure 阻断 commit 已实现；真实断电、真实文件系统 crash-consistency 与 PostgreSQL 真并发仍未验证。

- 物理 append 后把 dirty path、本事务要求的最大文件末端 `required_end` 与原写 fd identity 记录在当前 Session/UoW；写 fd 只在最终 root commit/rollback 后关闭，不再每 put 单独 fsync。
- 数据库 commit **之前**，每次正常根 commit 尝试中，每个 dirty pack 先验证物理长度覆盖 `required_end`，再 flush/fsync 一次；新建 pack 同步父目录。异常后的再次 commit 尝试可能重新触发 barrier。
- fsync 或目录同步失败必须抛错并回滚数据库事务。
- DB commit 成功后才能向 caller 返回 durable success。
- 崩溃产生的 unreferenced tail 允许存在，由 integrity/compaction 后续处理；禁止 DB 先 commit、文件后异步 sync。

#### W11c：pack integrity 与回收分层

当前状态：**部分完成**。inventory/health 已按 file-id/物理 pack/live ranges 检查，并保证对外 diagnostic detail 有界且同时返回精确总数；prefix 与 range delete fail-closed，在线 Artifact identity 复用也已做分块 exact-byte proof。**内部扫描内存并非全量有界**：实现仍保留 `artifact_files`、`physical_by_file_id`、若干 file-id/path set/list、`range_summaries` 等全量 pack maps，只把 detail collectors、per-pack overlap sample 与对外报告截断。离线全量 payload/hash scrub、whole-pack reclaim、partial compaction 与 DB+FS 一致快照也未完成。

1. inventory/health 验证物理文件位于 backend canonical absolute path，并按 `ArtifactFile.id`、物理 pack、live ranges 比较；不把绝对物理路径与 `artifact-pack://...` range URI 当作同一 key-space 直接比较。
2. 检查 missing file、truncation、range overlap、range beyond EOF、重复/空洞统计。
3. whole-pack reclaim：只有无任何 live Artifact 时才可删除。
4. partial-hole compaction 单独工作包；不得把删除单个 `artifact-pack://offset` 错当成删除一个物理对象。
5. local-pack prefix delete 与单 range delete 当前均显式 fail-closed；cleanup 只报告精确 whole-pack 候选，不执行删除。原先“先读 DB 引用快照、再逐 key 删除”的通用 backend 分支已删除：任何没有与写入方共享 lease/advisory lock 及 generation/version 条件删除协议的 backend 都 fail-closed。在定义 whole-pack reclaim/compaction 契约前，不把 pack URI 前缀或单个 offset 冒充可独立删除的物理对象。

## 5. 依赖顺序与剩余路线

下列顺序记录工作包的依赖关系；已落地项只作为施工顺序证据，不表示仍待重复实施。尚未完成或需要生产数据触发的部分以第 4、7 节状态为准。

### 阶段 A：正确性基础

1. W0 修正文档与基线。
2. W2 runtime provenance、标准路径 replay 单一写入与 versioned worker envelope。
3. W11a/W11b ScriptUnitOfWork 与 before-commit durability barrier。
4. W11c 修 pack inventory/health。

### 阶段 B：低风险吞吐

1. W6 scheme-safe domain/URL batch。
2. W3a 脚本内单树复用，不折叠语义。
3. W9a 三处单导航和分段观测。

### 阶段 C：学习与基准

1. W4 只修 header-less HTML 与 typed feedback；不引入 challenge 负例。
2. W5 重跑 current baseline、admission scan、warm/prequential。
3. W7 仅做容量/持久化观测。

### 阶段 D：由数据触发

- W9b browser pool；
- FTRL prune/async checkpoint；
- W8 typed locus 实现；
- partial-hole pack compaction。

## 6. 成功度量与阻断条件

| 工作包 | 必要信号 |
|---|---|
| W2 | fresh Replay upsert=1、reuse upsert=0；in-process/worker 返回 matching settlement receipt；省略 dependency、metadata drift、soft-delete、extent 不足、同尺寸 bytes 损坏及清 trace 绕过均 fail-closed；Sweep 缺 receipt 或复证失败不推进 cursor；reuse settlement 前并发 supersede 不得完成 |
| W3a | `parse_html<=1`；发现集、hub、规则分、custom extractor 快照不变 |
| W4 | header-less HTML 可训；challenge 主题更新恒为 0 次；pending 有界 |
| W5 | current baseline 可复现；fold 无泄漏；admission/FIFO 差距可解释 |
| W6 | N 同 host URL 的 domain resolve 接近 unique `(host, scheme)`；双 scheme flags 正确；重复输入不能绕过根 rows/bytes 预算 |
| W11a/b | record/custom bulk RETURNING 完整且后块失败不泄漏前块；Capture/dependency 固定 chunk、每 physical range 一次 proof；Sweep timestamp CAS 拒绝 stale outcome，ack-loss 重放不重复计数，rollover unknown 重载 durable state；`KeyboardInterrupt`/`SystemExit` 触发 rollback 且双失败保留两侧异常；SQLite SAVEPOINT 不偷提交；每次正常 root commit 尝试每 dirty pack fsync=1；short-write/fsync failure 阻止 DB commit |
| W11c | 健康 pack 不再同时报 orphan/missing；截断/重叠 fixture fail-closed |
| W9 | TimeoutError 仍只有一次 goto；有 launch/navigation/P95 分段数据 |

任何包出现以下情况必须停止 rollout：

- 需要主线重新解析或持有 HTML/raw bytes；
- 为标准脚本恢复外层补偿保存；
- DB commit 可能先于 dirty pack 耐久；
- 吞掉外键、Replay 或 fsync 错误后仍报告成功；
- 为性能绕开 Artifact `(size_bytes, content_hash)` 内容唯一约束；
- 未经数据就改变 sweep 选择语义。

## 7. 本轮执行状态

以下状态按“工作包全部验收条件”判断；“核心机制完成”不自动等于整个工作包完成，“单元测试通过”也不等于生产环境已验证。

### 7.1 已完成

- **约束与语义确认**：基线是当前 dirty tree；`store_capture` 是储存抓取结果，不是 replay/恢复；脚本内完成抓取/解析/特征/保存，主线只收有界必要数据。
- **W1 范围决定**：不做页面重复/相似内容；内容唯一索引只保留 Artifact `(size_bytes, content_hash)`，不增加 `content_signature`/SimHash 等内容索引或 reward。
- **主线有界边界组件**：capture result、auto-generation、worker logs 已固定 schema、条数与字符串上限；raw bytes、HTML、完整 DOM、agent transcript 和 record 大对象不穿透主线。`ScriptExecutionResult` 分离 typed `saved_record_count` 与 `settlement_receipt`；Frontier durable GET outcome 必须携带 matching receipt，两者都不能从 authored dict 恢复。
- **Capture/record Artifact 语义**：COMPLETED GET/POST 必须有 raw response Artifact，合法空响应保存 size=0 Artifact；非完成 Capture 可无 response，但声明引用必须 active；POST 始终要求完整 RequestBody/request Artifact。Capture receipt dependencies 与 standalone trace 合并做 exact physical proof；SiteAI useful JSON 保持独立派生 identity。
- **W10 单轨**：site_ai production 只保留 autonomous build；legacy staged phase/fresh fallback 已删除，Claude workspace-write 在缺少 OS 隔离时启动前 fail-closed，telemetry 只保留脱敏白名单。
- **Generation/rewrite lease CAS**：短事务 reservation、锁外 agent/prepare、token+expiry+subject 最终 CAS、takeover-owner 保护及 Apex/rewrite subject 漂移回归均已完成。
- **Package identity 与结算**：materialization/approval 会复证 Apex、predecessor、crawler reservation 与完整 manifest；manifest/publish 使用 dir-fd、`O_NOFOLLOW | O_EXCL`、`RENAME_NOREPLACE` 与 leaf→grandparent fsync；promotion 以 barrier-first durable recovery 绑定 DB 根事务，Git 以 prepared/final/reviews detached refs 结算，review JSONL 以 root-commit 后 bounded COW 发布。
- **回归证据边界**：最终 collection、默认全量、完整 integration marker 与静态验收只在第 1.1 节记录一次；不把有重叠的定向集合相加，也不以较早 checkpoint 冒充最终工作树结论。

### 7.2 部分完成

| 工作包 | 已完成 | 尚缺 |
|---|---|---|
| W0 | 本文与当前 dirty tree、验证边界对齐；commit/push identity 交由 SCM 与交付说明记录 | 统一固化 benchmark digest 与历史 tombstone allowlist |
| W2 | 单一 platform origin/versioned envelope、store/reuse/worker settlement receipt、500-row relationship/metadata chunks、response/request dependency 重建、root 与 Sweep physical bytes reproof、timestamp CAS/ack-loss/unknown-outcome 防推进、BaseException rollback、typed record writer/saved count、SQLite reuse/supersede settlement、64 KiB spawn IPC 与 trial identity-only handoff | PostgreSQL 生产规模/真实 settlement 并发；生产 `_execute_capture` + child `SessionLocal` 端到端 spawn/故障注入 |
| W3a | 预建 selectolax document 在 hub/discovery 复用 | whole-path `parse_html<=1` 计数验收；PR3b 需 profile 触发 |
| W4 | header-less HTML 训练入口和有界 Frontier evidence | 完整版本化 typed feedback 替代剩余 dict seam |
| W6 | ApexDomain/FullDomain/GetUrl 依赖序批量、双 scheme flags、单批 rows/bytes/delay/bind 参数、根事务 rows/bytes 硬预算、conflict-safe UPSERT/RETURNING | PostgreSQL 真并发/rollback/锁/EXPLAIN 与批量拐点 |
| W9a | capture/login/captcha 单次 `goto` 与 TimeoutError fixture | launch/navigation 分段观测；W9b 数据触发决策 |
| W11a | 有界 root typed ledger、Capture receipt 与 standalone trace 合并 proof、Artifact-id O(1) trace index、固定 500-row dependency chunks、每物理 range 一次流式验证、Sweep CAS/ack-loss replay、BaseException-aware settlement、domain/URL dependency batch、record/custom-table bounded bulk、SQLite physical SAVEPOINT parent 与真实 commit-count 回归 | 通用 Artifact/Capture/Replay bulk write-set、显式跨 capture 批量 store API 与不重发网络的 DB retry；真实 PostgreSQL catalog/并发验证 |
| W11b | 写 fd 持有到根事务结束；每次正常根 commit 尝试前以 fd-anchored/no-follow 目录链按 `required_end`、inode 验证并对每个 dirty pack 一次 fsync，目录同步及 replacement/unlink/short-write/truncation/sync failure 均 fail-closed | 真断电/真实 FS crash 与 PostgreSQL 并发验证 |
| W11c | fd-anchored file-id/物理 pack/live-range inventory/health、对外 bounded detail + exact totals、prefix/range 与无 generation-safe protocol 的通用 delete fail-closed、在线复用 exact-byte proof | 内部全量 pack maps 的内存上界、whole-pack reclaim、partial compaction、离线全量 hash scrub 与一致快照 |

### 7.3 未完成

- W3b 的 stdlib/readable/topic 合并（必须先有 microbenchmark）；
- W5 当前 scorer 的 fold-isolated warm/prequential、admission scan 与新 baseline；
- W7 FTRL 长跑容量观测；在观测前仍不做 prune/async save；
- W8 Drift typed locus；
- W9b browser pool；
- 通用 Artifact/Capture/Replay bulk write-set、不重发网络的 DB retry、whole-pack reclaim 和 partial-hole compaction。

### 7.4 未验证

- PostgreSQL 生产规模、真实并发 conflict/锁竞争、EXPLAIN、批量参数/吞吐拐点；
- 生产 `_execute_capture` + 子进程 `SessionLocal` 初始化的端到端 spawn，以及 PostgreSQL commit-before-result 故障；synthetic spawn 的 JSON IPC、timeout/crash、kill/reap 已验证；
- packfile 真断电、真实文件系统 crash-consistency，以及 DB 与文件系统跨介质一致快照；
- 生产页级 CPU/内存 profile、HTML 尺寸分布、Playwright 调用率与 launch/navigation/P95；
- 当前 visible-DOM scorer 的最新 WebKB 结果、长跑 FTRL bucket/checkpoint 曲线；
- hostile same-UID 的系统调用间路径替换；promotion recovery/prepared ref 尚无自动 startup reconciler；review audit 的 post-commit publication 在永久 I/O 故障下允许丢失。

本轮实施保留用户已有 dirty changes，不回滚、不覆盖无关修改；允许为正确性、单一所有权和紧致单轨设计实施必要的跨文件重构及 legacy 删除，不以“最小补丁”作为牺牲结构质量的理由。
