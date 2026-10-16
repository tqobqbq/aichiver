# 第三轮代码与流程精简审计

审计日期：2026-10-04。基线为审计时的磁盘工作树，包括尚未提交的重构。后续用户要求按本文执行代码精简，并确认第 32 项整体删除 frontend URL 正则扫描、第 34 项统一正式编码特征键；第 33 项 deep schema 暂不改动。以下保留审计时的证据与建议，实施结果见文末，不取代已确认的产品合同。

主要结论：仍有明显的精简空间，集中在无生产消费者的旧协议、同一可信值的重复检查，以及这些检查引入的额外 SQL、Git 调用和磁盘同步。没有依据把 Learning、Template Tree 或事务正确性机制整体判为多余。

## 项目目的与结构

项目面向论坛、博客和个人站点，提供三条相互连接的主线：

| 主线 | 实际入口和所有者 | 必须达成的结果 |
|---|---|---|
| 网页保存与离线回放 | `api/archive` → Package Runtime → `packages/context/archive` → `archive/writer`；读取归 `archive/replay` | package 显式归档，保存 Capture 与 Artifact，离线读取不回源 |
| 主题抓取与学习 | `crawl/coordinator`、`crawl/frontier`、`crawl/learning`；纯算法归 `learning` | URL admission、单 deque、可恢复扫描、fast feedback，以及按阶段开放的模型能力 |
| Site-AI 生成与发布 | `authoring` → candidate Git commit → lifecycle validation → 人工审核 → activation | 对审核过的 exact commit 验证、准备并原子发布，支持更新、periodic 与可选 frontend |

`app.py` 是生产资源的唯一所有者；同 package 的 router、frontend action、periodic 共用驻留 Cell。`site_package_sdk` 是公共 SDK。数据库只维护 fresh PostgreSQL baseline，不需要旧接口、旧数据或旧源码布局兼容层。

本次清点：`src/aichiver` 293 个 Python 文件、49,091 行；SDK 45 个、13,452 行；后端测试 296 个、67,828 行；benchmark 25 个、17,052 行；前端源码及测试 72 个、5,291 行。这些物理行数仅说明规模，不等于可删除量。

依据为[产品需求](requirements-and-framework.md)、[架构](architecture.md)、[持久化原则](persistence-principles.md)、[第二轮已确认决定](2026-09-24-second-simplification-audit-and-decisions.md)，以及当前调用链。以下源码行号均对应审计时的工作树。

## 优先处理的流程与性能问题

### 1 每个发现链接重复初始化资源目录

`packages/context/urls.py:544` 为每个去重后的候选构造 target context；`environment.py:196` 调 `with_identity`，`context/base.py:121` 使用 `dataclasses.replace`，重新执行 `__post_init__`。后者重新检查 scratch，并调用资源目录 factory。

`packages/layout.py:122` 每次执行 `set_directory_mode`，`infra/durable_fs.py:227` 无条件执行 `chmod` 和目录 `fsync`。跨 package admission 的 `context/parent.py:98` 最终只发送 package ID 与 URL，之前构造的 context 没有被使用。

**建议：** operation 初始化时取得一次资源目录；同 package 的 apex 视图复用资源和能力，只替换 identity；跨 package admission 不构造本地 target context。这是明确的多余 I/O，不需要取消目录初始化时的持久性保证。

只读探针确认：构造一个 context，再复制 20 次同 package identity，资源 factory 共调用 21 次。尚未进行吞吐或耗时基准，不能据此声称确定的提速比例。

### 2 静态资源请求顺带加载整个 package source

`packages/frontend/resolver.py:97` 在 `_at_revision` 读取 registration，随后 `current → _resolve` 又读取两次；`:140` 调 `releases.resolve`。`source/current.py:71` 转到 `exports.materialize`，`source/exports.py:49` 检查 Git commit，并进入源码导出的锁和缓存流程。

但 `api/frontend.py:154` 的静态请求只使用 release 与已经物化的文件，`:229` 的 redirect 只使用 revision；action 则在 `:80` 再交给 Runtime，并传入 `expected_revision`。

**建议：** 请求层读取 DB current revision、active 与 registration，直接得到 `FrontendRelease`；真正执行 action 时才由 Runtime 加载源码。Package 0 的声明启动时解析一次。非零 package 的 source 配对、重试解析及 `ResolvedFrontendRelease` 包装可以随之收缩。

保留静态资源 currentness、旧版本 410、action 409，以及 Runtime 的 `expected_revision`。精简的是不必要的源码读取，不是发布并发保护。

### 3 提前 rollback 导致已验证 ORM 对象再次查询

`archive/queries.py:99` 的 `capture_selection_read_boundary` 返回带 ORM capture/url 的 `ReplaySelection`，但在 `:114` 的 finally 中先 rollback。SQLAlchemy 回滚会 expire 持久对象，设置 `expire_on_commit=False` 也不能避免。

随后 `api/package_render.py:162` 访问 capture ID，`:101` 访问 URL 的 domain ID，触发额外惰性查询，也将 graph 验证和后续路由事实读取分到不同事务。

**建议：** 在同一个只读事务中完成 graph 验证、请求绑定与路由字段投影；把所需值物化为普通数据后结束事务，不把 ORM 对象带过 rollback 边界。

package 子进程中的 `ctx.archive.read` 是新的数据库读取边界，仍需验证，不能把它与这里的重复读取混为一谈。

### 4 同一批源码和 frontend 文件被重复 fsync

`packages/source/repository/store.py:340` 的 blob 写入默认逐文件 fsync，随后 `publish_directory` 又在 `infra/durable_fs.py:292` 同步整棵目录树。frontend 的 `materialize.py:93` 已执行 `fsync_tree`，`frontend/storage.py:386` 发布时又同步一次。

**建议：** 暂存写入使用 `sync=False`；文件和 ready marker 全部写完后，由原子发布前的唯一一次全树同步承担持久性。rename 后父目录 barrier 和不确定发布结果的恢复继续保留。

### 5 查询模型 lineage 却执行完整预测

`crawl/learning/runtime.py:934` 的 `_family_lineage` 调 `family.predict(())`，仅为了取得 schema、calibration、更新计数等元数据；`:234` 的 `status_lineage` 对各 family 重复该过程，进入 family、ensemble、member 预测和锁路径。

**建议：** 在现有锁内直接读取 family 元数据。operation 内 lineage 冻结与并发一致性保持不变，无需构造空特征预测及其诊断结果。

### 6 同一 URL 和 Content-Type 被多次规范化

`url_identity.py:406` 先 canonicalize，随后调用的 `persisted_url_identity` 在 `:51` 再做一次。writer 在 `archive/writer.py:93` 已规范化，进入 `get_or_create_url → url_identity` 后又重复。

Content-Type 同样经过 writer `:95/:100`、`db/url_persistence.py:453` 和 `db/codebooks.py:33` 的重复处理。

**建议：** 外部入口规范化一次，内部传递已生成的 `UrlIdentity` 或 normalized body identity；codebook 专注 canonical name 到 ID 的映射。数据库重建仍保留读时校验，外部 header 与内部 multipart boundary marker 的语义不能混用。

## 可以直接删除的残留

以下项目已核对仓库内生产引用；公开 SDK 能力不因“只有测试调用”就自动列入删除。

| 编号 | 位置与事实 | 建议 |
|---|---|---|
| 7 | `capture/base.py:32` 的 `CaptureResult` 含 DOM、title、screenshot、artifacts 等字段，生产无引用，只有 `tests/unit/capture/test_result.py` 自测；transport 已使用 `FetchedResponse` | 删除类与专门测试，保留实际使用的 HTTP/content-type helper |
| 8 | `archive/persistence/graph.py:120` 的 settlement 全图加锁分支，`lock_for_settlement=True` 只有集成测试传入；writer 的真实调用 `archive/writer.py:179` 未启用 | 删除分支、参数及专门常量；保留生产 Capture 写锁和正常 graph proof |
| 9 | `archive/persistence/readback.py:111` 的 `capture_is_persisted` 没有生产调用；`models.py:117` 的 `CaptureWriteReceipt` 只有测试实例化；四种 reconciliation 状态在生产全部折成 bool | 删除无用入口与 receipt，收缩实际使用的 exact-write proof；保留 intent 与落库结果的比较 |
| 10 | `capture/politeness/postgres.py:370` 的 `_validate_postgres_precision` 只循环调用一个直接返回字段的函数，构造器及每次 reserve 都运行 | 整删该“验证”及透传 helper；保留窗口配置与 ProjectSecond horizon 检查 |
| 11 | `archive/artifacts/shared.py:18` 接收 `content_type`，`:23` 立即 `del`；writer/environment 仍传参 | 删除参数和传递链 |
| 12 | `capture/request_cost.py:61` 接受 html/page/asset/css 等别名，但唯一生产输入来自 `classify_request_kind`，只可能是 `document/other` | 删除别名 normalizer，直接映射 cost |
| 13 | `crawl/frontier/fast_feedback.py:706` 在生产 import 时扫描 dataclass 字段名是否叫 ancestor/ancestors/gamma/parent_frame | 删除字段名自检及 import 时调用；它不能证明一跳语义，保留真实一跳行为测试 |
| 14 | `crawl/learning/discovery_feedback.py:44` 的 `submission_index/history/selection_branch` 被创建和校验，唯一消费者 `runtime.py:533` 完全不读取 | 删除已选中 feedback 的三个字段及相应传输；选择阶段真正影响优先级的 candidate history 保留 |
| 15 | `packages/frontend/repository.py:37` 的 `registration_for_package` 只有测试调用；`application/platform/display_counts.py:136` 的 `invalidate` 也只有测试调用 | 删除两个无消费者入口；current registration 查询、TTL 与显式刷新继续保留 |
| 16 | `packages/source/repository/models.py:11` 的 `CandidateCommit` 有五个字段，唯一生产消费者 `authoring/jobs.py:320` 只取 commit OID | 直接返回 OID；测试比较前后 OID 即可，不为测试保留其余字段 |
| 17 | `packages/source/repository/store.py:328` 的 published 标志在所有正常到达末尾的路径都为 True，其余路径均抛异常 | 删除标志及 `:407` 的不可达检查 |

## 应收缩的重复协议与验证

### 18 Validation feedback 协议远大于实际产出

`authoring/validation.py:34` 是唯一生产编码入口，只生成一个 `InvocationFailed` 和一条 error type/message。`authoring/feedback.py` 却维护 no-op、previous failure、code、issue、stage、frames、多诊断及分级压缩；这些扩展字段没有现行生产 producer。

实际路径还会重复执行 `invocation_diagnostic → base_summary → dumps_summary → service.py:243 loads_summary`。feedback 是 `jobs.py:286` 的本地变量，在失败后传给下一轮生成，不是从 API 或数据库读取的外部 JSON。

**建议：** 内部传递实际需要的 bounded error，进入 prompt 时序列化一次；删除未接线分支。保留脱敏、文本与字节上限。`generation/prompts.py:149` 仍要求模型读取 stage/frames，应同步修正文案；如果确实需要 traceback 证据，应作为新增能力接通 producer，而不是保留空协议。

### 19 Graph 验证重复证明 SQL JOIN 和前一验证器的结果

`archive/replay/capture_lookup/graph.py:43/:139` 已用等值 JOIN 并刷新 ORM 值，`validation.py:45/:74/:112` 随后再次比较 JOIN key。JOIN 成功的行不可能违反同一个等式；outer join 缺失行检查仍有意义。

`archive/queries.py:127` 又检查 selection 类型、GET/POST ORM 类型、body/type 完整性和 generator slot；`api/archive/schemas.py:25` 还重验返回数量，而 `capture_lookup/selection.py:112` 已保证完整和顺序。

**建议：** graph 边界校验一次，后续只验证独立查询之间的 requested URL/capture 绑定。保留缺失行、URL 重建、Artifact 持久 span 和内容校验。

### 20 Artifact 派生属性被当成独立不可信字段

`archive/persistence/graph.py:487` 确认 `content_key` 是 UUID 后，还验证 size 是非负整数、hash 是 11 字节 bytes。它们来自 `db/models/captures.py:65` 和 `artifact_identity.py:64` 对 UUID 的位移、掩码及转换，形状已由计算方式确定。

**建议：** 直接 decode，不重复检查恒真条件。locator、ArtifactFile 存在性、written span 与实际内容 digest 校验仍保留。

### 21 存储 inventory 保留单一具体后端无法产生的分支

`archive/artifacts/inventory.py:94/:137/:144` 处理重复 listing、同一 file ID 多个 canonical path、正则匹配后再验证文件名格式，以及查询 PK 后再检查重复 ID。唯一来源 `local_backend.py:299` 是固定目录中的一次 `scandir`，路径由宿主构造。

`inventory.py:268` 又将完整字典投影为报告，唯一生产调用 `health.py:22` 连续调用两个步骤。

**建议：** 删除针对当前 provider 不可达的重复/路径分支，扫描直接生成有界报告。保留非法文件名、symlink/nonregular、stat 失败、missing/truncated/orphan，以及数据库与文件 span 的关系检查。

### 22 内部依赖和运行结果在相邻层重复校验

典型链条：

- `packages/context/urls.py:150` 每次 operation 探测 Session、admission、learning 方法、factory 和 RNG；同一 Session 又在 `context/base.py:28`、`archive.py:28`、`packages.py:27`、`controls.py:60` 检查。
- `packages/frontend/models.py:107` 从 DB 解码 registration 后，property、`FrontendRelease` 构造及其 property 再构造、再验证同一 registration。
- `crawl/frontier/state.py:183` 校验 candidate；`:241` 转 selection 时检查 candidate 类型，`:211` 再校验字段；反向 `.candidate()` 又重复。
- `crawl/periodic/state.py:294` builder 已校验并计算结算结果，`:257` 的结果对象再次校验、重算 expected version；readback 分类函数之间又重复类型判断。
- `learning/model/families.py:190` 与 `ensemble.py:129` 重验 sample weight；`:211` 的 bootstrap helper 逐 member 校验由内部计数器和 `range()` 产生的参数。
- `crawl/frontier/fast_feedback.py:650/:666` 每次随机抽样都反射 RNG 方法并验证结果，生产对象是 `random.Random()`。

**建议：** 校验收在 HTTP、配置、DB row/checkpoint、Pipe 和外部进程输出边界。内部已验证值用明确类型传递；不要给每个 constructor、getter、循环或转换再加一层自证。保留状态溢出、队列去重、数值语义、根事务及 CAS。

### 23 预测结果搬运无人消费的诊断字段

`learning/model/ftrl.py:26 → ensemble.py:27 → families.py:118` 计算或传播 prequential MAE、estimated accuracy、coverage、member values 和 prediction 内的 member update counts；生产出口 `crawl/learning/runtime.py:909` 与审核出口 `review_payloads.py:106` 不消费这些额外字段。

**建议：** 删除无消费者字段及专属计算。不要连带删除用于 confidence 的底层 error/count 状态、用于 trust 的 support 计算，以及 checkpoint/status 真实使用的 member update counts。

### 24 Git ref 更新先格式化再解析自己生成的命令

`packages/source/repository/store.py:1126/:1138` 验证 ref/OID 并生成 update/delete 字符串，`:1107` 随即交给 `repository/refs.py:66` 再 split、验证字段数、操作名和 namespace，只为提取需同步的 refs。

**建议：** 内部传结构化操作或直接附带 refs，仅在写入 Git stdin 时格式化。外部 Git 输出验证、受管 ref namespace 和 CAS 保留。

### 25 Lifecycle 与 activation 重复解析合同和可选入口

`packages/loader.py:81` 与 `contract.py:22` 重复布局检查；`loader.py:40` 对 validate 和 prepare 都调用 `validate_all`。发布时 `activation.py:28/:48` 又分别经 `frontend_release` 解析合同。

**建议：** 每个进程对 exact snapshot 解析一次并复用结果；validation 保留全部固定入口真实 import。activation 是否只导入 prepare 所需模块，应核对 import side effects 后收缩；不能仅依据验证发生过，就把 activation 的真实 prepare 删除。

### 26 Capture 图和 Template Tree renderer 各维护两套实现

Capture 在 `archive/persistence/graph.py` 与 `archive/replay/capture_lookup` 维护两套图表示、GET/POST JOIN 和验证编排。删除未用 settlement 分支后，可统一一个 projection 和验证结果，writer 再补自己的 intent 比较。当前普通 proof 每 kind 已是一条 SQL，问题是重复实现，不是声称现有 loader 存在逐行查询。

Template Tree 的 `template_tree/render.py:43` 与 `:89` 分别实现 Plan 和 Template 的 literal/iter/opt/oneof/scope/field；`:36` 的 Plan 分支在此前已返回，属于不可达分支。可参照 `extract.py:152`，统一 `Template → compile → Plan renderer`，保留两种公共入参。

这些合并需要验证语义等价；Template Tree 尤其要覆盖 default、derive、embedded 和 span，并观察只 render 一次时的编译成本。不能把不同性质的 lossless/codec/归纳认证简单删掉。

## API 前端与测试中的额外复杂性

### 27 手写 HTTP schema 又长又漏检

`api/crawl/plans.py:32` 手写键集合、bool/int/range 与空更新校验；`api/learning/topic_review.py:333` 自建 `_exact_payload`，另写 `_required_int`。同项目已有 Pydantic，但这些接口另造了一套解析规则。

已用隔离的 FastAPI TestClient 复现 term decision 接口：`{"decision":"invalid"}` 返回 400，`{"decision":[]}` 与 `{"decision":{}}` 却返回 500。原因是 `topic_review.py:292` 直接对未限定类型的值进行 set membership。

**建议：** 用严格 Pydantic 请求模型、Literal 和字段范围表达一次输入校验，删除手工框架。保留业务 CAS、数据库事实检查、字节限制和跨字段规则。此项是收敛边界验证，不是取消 HTTP 验证。

### 28 Readiness 为测试假对象保留无数据库连接的成功通道

`application/platform/readiness.py:162` 探测 `db.connection` 是否 callable，不是则返回 None；上层把 `db_schema is None` 纳入 schema ready。生产参数始终是 SQLAlchemy Session，该分支服务于不完整测试替身。

**建议：** 直接依赖 Session.connection，测试提供真实接口或 patch 边界。删除“未检查也算通过”的 None 通道。`api/overview.py:40` 起的多层 dict fallback、单元素 runtime rollup 和唯一 backend 的动态展示也可随报告类型收敛；保留 schema 未就绪时的诊断分支。

### 29 Cursor 编码存在纯内部 JSON 往返

`api/pagination.py:70` 把宿主构造的 filters dict dumps 后立即 loads，再验证一定是 dict。当前调用方只传字符串、整数和 None，不需要通用 JSON 规范化器。`:41/:43` 对同一 raw 值还做了两次 base64 编码。

**建议：** 直接比较结构化 filters，base64 编码一次。外部 cursor 的长度、格式、scope、filter 绑定和位置范围继续校验。

### 30 响应和前端仍留双字段与伪兼容形状

`api/domains.py:188` 同时返回值相同的 occurred_at 与 captured_at；`frontend/src/features/crawl/components/FrontierState.tsx:117` 再做二者 fallback。`features/crawl/types.ts` 将后端保证存在的列表字段设为 optional，额外产生大量空列表/零值兜底。

**建议：** 时间字段保留 captured_at 一个；响应类型准确表达必有字段和可空字段，把 loading/error 作为请求状态处理，不用缺字段兼容来掩盖协议问题。类似 `crawl/periodic/plans.py:92` 的 settlement token 只应在确有运维消费者时输出，不能因为数据库有字段就默认复制到 UI API。

### 31 测试在验证文件形状甚至另造错误的 pytest 收集器

`tests/contract/test_test_collection_layout.py:138` 自建 node ID，`:162` 只有 module 和函数名，遗漏类名与参数化身份，因此会误判合法的 `TestA.test_x` 和 `TestB.test_x`。module path 和 owned path 唯一性检查又在重复检查同一 rglob 集合。

`test_runtime_ownership.py:50` 仍维护已删除旧路径的黑名单；`test_module_names.py:6` 禁止 utils/helpers 等名字；`test_capture_replay_layout.py` 固定要求某些职责必须是目录而不是单文件。这些检查会阻碍正常合并，但不能证明功能正确。

**建议：** pytest 负责真实收集；删除过时路径和无产品意义的形状断言。保留单 Runtime 所有权、稳定 SDK、生产 import 完整性、unit/integration 服务依赖边界以及真实行为回归。模块可达性检查仍有价值，但它只能证明模块被导入，不能证明模块内每个函数有消费者。

`Makefile:10/:13` 还清除已无读取者的 `AICHIVER_CODEX_PROVIDER_ID`，可作为同批小清理处理。

## 已确认决定与待定边界

### 32 Frontend 正则扫描既误拒又漏检

审计时 `packages/frontend/materialize.py:31` 的正则把所有 absolute href 当作未版本化资源，并在 `:179` 对 HTML、JS、JSON 等文本统一扫描。该正则及其调用现已删除。

它的原有目的，是让浏览器读取同一 commit 随包发布的资源：相对 `./app.js` 会留在 `/frontend/<name>/_rev/<commit>/` 下，根绝对 `/assets/app.js` 会绕过该路径，外部 CDN 文件也没有随 package 固定。版本路径和 base 占位符仍有明确用途。

审计时只读探针结果：普通外站导航 `<a href="https://example.org/">`、站内导航 `<a href="/archive">` 都被拒绝，而 `const u="https://cdn.example/a.js"; import(u);` 不匹配。当时的编写合同只禁止未版本化的 asset URL，没有禁止导航。

**用户决定：按建议整体删除 URL 正则扫描。** 已删除扫描器及发布时的拒绝分支，原拒绝测试改为验证 HTML、JS、CSS、JSON 中的导航与资源引用保持原样。资源 base 由构建配置、相对路径或占位符约定承担；版本绑定、占位符替换、路径 containment、保留路径和实际文件检查继续保留。[编写指南](script-authoring.md)与 [Runtime 合同](site-ai-package-runtime-contract.md)已同步。

### 33 Schema drift 的物理列序与显式验收失败

`db/schema_status/tables.py:259` 检查物理列顺序；`report.py:42/:53` 把所有 diagnostics 都视为 not_ready。对于使用具名字段的 SQL，物理列序差异与缺少唯一约束不是同一严重度。

调用范围已经核实：deep schema 由显式 `productization-gate`（`make local-gate`，也被 `make productize` 调用）及 schema reset 后的检查使用，会连接实际数据库核查目录和结构；它不是仅检查源码的静态检查。在线 `/api/readiness` 和概览页使用 light 检查，schema 部分只读取 Alembic revision。`serve` 启动和正常抓取没有调用 deep gate。

所以 not_ready 的直接影响是 gate 报告失败及命令退出码 1，不是自动阻止服务启动或停止抓取。此项不在运行热路径，精简优先级低于重复 SQL、Git 和 fsync。

**用户决定：deep schema 暂不改动。** 保留当前检查项和 gate 失败规则，本轮不实施列序降级或删除建议。

exact function ACL、唯一 overload 和 sequence cache 的一致性也可另行讨论严重度，但不能未经逐项论证一起删除。PK/唯一性、索引与约束有效性、ProjectSecond、sequence 范围和不循环等正确性检查保留。代码并没有强制 PostgreSQL minor 版本一致。

### 34 学习模型是否还要接受任意整数特征键

`learning/feature_keys.py:60` 明写 ordinary test keys；`model/schemas.py:150` 和 `model/ftrl.py:298` 为没有编码 channel 的整数保留另一套处理。生产特征提取器使用可逆的 family/channel 编码，测试大量使用 `(7,)` 之类的简单整数。

**用户决定：统一正式编码键，删除测试专用分支。** SDK、模型和测试使用带 family/channel 的正式 frame，任意整数不再构成合法特征。测试改用明确的页面/链接编码键；不为测试保留生产兼容分支。空特征向量、已有数值与大小上限、family 边界仍按真实用途保留。

## 明确保留的机制

- exact commit、人工审核的 epoch/currentness、drain、activation 原子发布与具体业务的不确定 COMMIT 读回。
- URL admission、单 deque、所有模式的 fast feedback、提交确认后的前插、processing/fetch 分离及 baseline CAS。
- Capture/Artifact/URL 身份、数据库真实唯一约束、必要 FK/锁、内容与持久 span 检查、短读短写与最终持久化屏障。
- Learning 分阶段 Gate、Template Tree 及其不同性质的 roundtrip/认证；公共 SDK 已确认能力。
- 独立 apex_blacklist、动态 Content-Type codebook 的事务缓存规则、当前 frontend 的发布与版本绑定。
- `benchmarks/g2/learning_frontier`。此前用户明确决定保持现状，本轮没有将其整体删除列为可执行建议。

## 执行顺序与验证

建议先删除 7–17 项及未接线 feedback 分支，再处理 1–6 项的额外 I/O，随后按调用链收敛 19–31 项。Capture 图统一、Template Tree renderer 合并和 lifecycle import 收缩各自单独验证，不与机械清理混成一次大改。

精简时应优先验证数据/事务行为：COMMIT 不确定、SAVEPOINT 回滚、frontend 更新并发、Capture graph 绑定、fast feedback 与 processing/fetch 结算。性能改动再用 SQL/Git 调用次数和 fsync 次数验证减少的工作；尚未实测前不承诺提速比例或净删除行数。

本轮完成了模块分工审计、生产与测试引用核对、调用链检查，以及三项无外部服务探针：HTTP 错误输入、frontend 正则样例、context 复制的资源 factory 调用次数。

审计阶段已通过定向测试：`tests/contract`、`tests/unit/application/platform/test_readiness.py`、`tests/unit/capture/test_result.py`。这些结果只属于只读审计时的基线，不代表全量测试、真实 PostgreSQL 集成、规模或真实模型验收通过。

第 32 项实施后，frontend 物化与存储单元测试、文档路径检查共 **26 passed**。覆盖引用文本保留、精确 base 替换、SPA、保留路径、路径穿越/symlink 拒绝及发布恢复；deep schema 实现未改动。

## 实施结果（2026-10-04）

用户已授权执行本文，确认第 34 项统一正式编码键。第 33 项按决定保留，其余条目已落实：

| 审计项 | 最终实现 |
|---|---|
| 1 | 同 package 的 context identity 视图浅复制并复用能力、resources 和 scratch；跨 package admission 不再创建未使用的本地 context |
| 2 | frontend current/static/action 从一次数据库注册快照直接解析 release；静态请求不加载 Git 源码；Package 0 注册在启动时解析 |
| 3 | package render 在同一事务内完成 Capture 验证与路由投影，rollback 后只使用普通值，再调用 Runtime |
| 4 | 暂存写入不逐文件同步，由原子发布前的一次全树同步承担持久性；保留 rename 后目录屏障和发布恢复 |
| 5 | lineage 在现有锁内读取元数据，不再执行空特征预测 |
| 6 | writer/lookup 传递 UrlIdentity，内部 POST 持久化与 codebook 消费已规范化 Content-Type，数据库重建继续验证 |
| 7–17 | 删除 CaptureResult、未用 settlement 图锁、receipt/reconciliation 状态与入口、空精度检查、Artifact 无效参数、request-kind 别名、import 字段名自检、feedback 未用字段、两个无消费者查询/缓存入口、CandidateCommit 包装和 published 死状态；候选提交直接返回 OID |
| 18 | 验证反馈只携带脱敏、限长的错误类型和消息，生成 prompt 时序列化；删除无产出协议及 JSON 往返，同步修复引用旧接口的实验辅助脚本 |
| 19–22 | graph 边界验证后不重复检查 JOIN 等式、派生 UUID 字段和 DTO 形状；inventory 一次扫描生成有界报告；包、frontier、periodic 和 Learning 删除内部反射与重复结果校验 |
| 23 | 删除预测结果中无人消费的诊断字段及专属计算；confidence、trust、checkpoint/status 所需底层状态保留 |
| 24 | Git ref 操作直接附带需同步的 refs，不再解析自产命令字符串 |
| 25 | 复用合同读取与已导入模块；validation 仍真实导入全部固定入口并执行 prepare/trial，activation 执行 prepare，不额外导入无关入口或在子进程重复读取注册合同 |
| 26 | Capture writer/replay 共用一个 graph loader/validator；Template 输入编译成 Plan，统一由 Plan renderer 渲染 |
| 27–29 | HTTP 请求使用严格 Pydantic 模型；删除 readiness 的未检查成功通道及后端类名展示、overview 伪兼容兜底、cursor 内部 JSON 往返及重复 base64 编码 |
| 30 | domain capture 统一 captured_at；响应类型区分必有与可空字段，前端明确展示加载/失败状态；移除无消费者的 periodic settlement token 输出 |
| 31 | 删除文件命名、旧路径、目录布局、嵌套 import 文件形状和自制收集器断言；保留真实 pytest 收集、生产 import、Runtime 所有权和服务依赖边界 |
| 32 | 删除 frontend URL 正则扫描；版本绑定、占位符替换、路径边界与实际文件检查保留 |
| 33 | deep schema 检查项与 gate 规则保持不变 |
| 34 | SDK 与模型统一正式编码键；持久模型状态也验证对应 family；删除普通整数键的 support 分支，测试使用明确的页面/链接特征 |

已验证的工作量变化：context 复制不再增加资源 factory 调用；frontend current/static/action 各读取一次注册快照；
真实 PostgreSQL 回归确认 package render 只执行两条 SQL，且调用 Runtime 前事务已结束。
发布探针确认源码、frontend 资源和 ready marker 在正常路径各 fsync 一次，目录屏障仍保留。
这些证据说明消除了重复工作，不代表已经测得端到端提速比例。Template Tree 直接传 Template 时会增加编译成本，
重复渲染应显式编译一次并复用 Plan。对一个含两个普通字段的本地小模板，5 组各 2,000 次的中位数为
Template 路径 23.48 µs/次、已编译 Plan 路径 1.25 µs/次；这只观察本次编译开销，没有旧实现或真实页面吞吐基线。

全量验证另发现：当前 FastAPI 的 `app.routes` 包含嵌套路由包装，旧 inventory 反射循环会漏掉这些路由。
已改用框架提供的 `iter_route_contexts`，最低依赖同步到已验证的 0.141.1；路由清单仍为原来的 59 条，
并覆盖嵌套 prefix/tags、重复挂载和不进入 OpenAPI 的实际路由。历史审计中指向本轮已删除测试的链接也已改为历史说明。

最终验证（不累加此前定向测试）：

| 检查 | 结果 |
|---|---|
| 后端全量单元/契约测试，含 Learning benchmark 与 Chromium codec roundtrip | **3,337 passed** |
| 全量 PostgreSQL 集成测试，含 Chromium/Firefox 离线回放 | **488 passed** |
| 前端全量测试 | **66 passed** |
| 前端 TypeScript 检查与生产构建 | **通过** |
| 文档链接与路径、diff 空白检查 | **通过** |

已安装项目声明的可选 Playwright 依赖及 Chromium/Firefox，最终两套后端测试均无跳过项。
Python 测试只报告两条上游 Starlette/httpx、AnyIO 弃用提示。代码回归不代替真实站点规模测试或 Learning Gate A–E 验收。
