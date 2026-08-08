# Web 控制台与纯客户端存档回放：讨论结论及执行方案

> 历史设计说明：本文保留 2026-07-29 的控制台和显式 archive-capture 回放方案，不是当前
> Site-AI 默认持久化规范。普通 Site-AI fetch、package/record/trial 的现行需求以
> `docs/requirements-and-framework.md` 和 `docs/site-ai-package-storage-simplification-plan.md` 为准；
> 本文中固定 source capture/Artifact、`site_ai_record_views` 或按 script 身份的假设均不得用于新实现。
> 本文的 canonical/legacy 等价 URL 聚合也已废弃；fresh 读写只使用 `canonical_wire_url` 单一身份。

| Status | Value |
| --- | --- |
| Authority | Historical design; lower than current requirements |
| Date | 2026-07-29 |
| Scope | Single-instance, single-topic WebArchiver |

本文汇总当轮关于 Web 控制台、存档历史、网页回放、运行参数、脚本与笔记、LLM 修改、数据统计和
人工打标的讨论结论，并给出当时的执行方案。它只解释脚本显式选择保存的 archive capture；与当前
需求冲突时以 `requirements-and-framework.md` 为准，不得在代码中保留两套 Site-AI 默认持久语义。

本文描述的是目标状态。文中明确标为“现有”的能力可以复用；其余均为待实现内容，不能因为已有
路由、ORM 或空表就宣称功能已经完成。

## 1. 已确认的总原则

1. 继续采用当前的单实例、单主题架构，不引入 workspace、tenant、用户、角色或管理员模型。
2. 控制台界面统一使用英文；本文继续使用中文说明设计。
3. 不实现登录和权限管理。部署环境默认是自用、可信网络；这是明确接受的产品边界。
4. 项目参数是 timeout、并发数、池大小、抓取预算等运行配置。前端必须显示默认值、覆盖值、
   实际值以及生效时机，并允许修改白名单内的参数。
5. 存档网页在访问者自己的普通浏览器中执行 JavaScript。服务端不启动 Chromium，不使用 CDP、
   浏览器扩展、正向代理或 Service Worker 作为回放前提。
6. 回放只读取本站已经持久化的 URL、capture 和 artifact；匹配失败必须返回本站错误，绝不回源。
7. 公共回放地址采用 Wayback 风格的可读原始 URL，不使用 Base64，也不暴露 capture ID：

   ```text
   /render/{timestamp}/{original_url:path}
   ```

8. `timestamp` 是 Unix epoch 秒的十进制整数，不增加 `time_selector`，也不用
   `parent_capture_id`。内部子请求携带其父 capture 的实际时间秒。
9. 时间选择规则是绝对距离最近；等距时选择更早的 capture；同一秒仍有多个候选时选择较小 ID。
10. Timemap 和 Timegate 只包含 GET。POST 只在归档页面实际发起相同 POST 请求时参与回放。
11. 彻底删除 `replay_urlkey_capture_index`，所有读写、结算、trial、API、测试和文档改为直接使用
    capture 事实。不增加替代表、字段或索引，也不保留兼容壳。
12. 接受无新增时间索引方案的性能边界：通过现有 `url_id` 索引把全表缩小到单 URL 的历史后，
    对这 `k` 条 capture 做 `O(k)` 最近时间选择。
13. PostgreSQL 内部时间继续使用 `TIMESTAMPTZ`；产品回放 URL、API 输入和普通 JSON 输出使用
    Unix 秒整数。不要把数据库列改成无时区时间或字符串。
14. multipart 请求在捕获和回放两侧统一为项目固定 boundary，Content-Type 身份中移除 boundary，
    正文中的语法 boundary 同步替换后再计算 artifact hash。
15. 允许查看和人工修改 `scripts/domain/`、Site-AI package 文件及全局笔记；LLM 修改必须经过
    draft、diff、验证/trial 和人工 apply，模型不能直接覆盖生产文件。
16. 人工判断统一进入一个 Review 页面。Topic Relevance 复用现有主题标签链路，其余四类复用
    `human_labels`，不新增标签表。

## 2. 明确不做的事情

- 不新增 replay 索引表、物化视图、capture 时间列或复合索引。
- 不把 `finished_at` 改成 `TIMESTAMP WITHOUT TIME ZONE`、Unix 整数数据库列或文本列。
- 不把 POST 放入普通网页 Timemap/Timegate，也不拿 POST 响应替代 GET 子资源。
- 本阶段不修改 Playwright 捕获逻辑来自动持久化所有网络子资源。未捕获资源在回放时明确失败。
- 不实现远端回源兜底、在线与存档混合加载或“找不到就访问原网站”。
- 不依赖服务端浏览器、CDP、浏览器扩展、正向代理或用户安装额外软件。
- 不实现 WebSocket、EventSource 等实时会话的历史模拟；这类连接在回放中本地失败。
- 不新建通用审计、文件版本、LLM draft 或标签任务表。优先使用现有事实表和受控文件目录。
- 不提供任意 SQL 控制台，也不把 artifact 主 payload 内联到表格 JSON。
- 不在本阶段解决认证、恶意归档脚本隔离或公网多用户安全问题。

## 3. 当前实现基线

### 3.1 可以直接复用的后端能力

当前工作树已经有以下能力，但多数尚未完整接入前端：

- readiness、overview、operator overview 和 frontier summary；
- capture 列表、手工执行、detail、manifest、dependency index、debug package 和 revisit profile；
- frontier 分页、run-next、retry、suppress、运行队列和 domain 状态；
- script metadata、summary、trial、review、DDL gate 和 trial batch；
- generated script 列表、preview 和基础 diff；
- Site-AI package 列表、dossier、生成、rewrite、approve/reject、production review、文件列表与读取；
- Topic Relevance queue、标签、active learning、term candidate 和训练样本导出；
- `GET/PUT/DELETE /api/settings` 及 15 个带类型和上下界的白名单参数；
- `GET /api/tables/stats`，PostgreSQL 使用 planner estimate，避免对大表执行全量 `COUNT(*)`；
- `runtime_settings`、`llm_jobs` 和 `human_labels` 三张控制台相关表。

### 3.2 当前控制台的实际状态

`frontend/src/App.tsx` 目前是没有 URL 路由的单页长列表。它已经显示运行状态、立即抓取、
run-next、最近 capture、元数据搜索、两个受控表、generated 文件名和部分 Site-AI 控制，但存在以下
主要缺口：

- 没有导航、独立页面 URL、浏览器前进/后退和 SPA fallback；
- 没有完整 URL 历史、统一 GET/POST 时间线和可分享的时间回放地址；
- settings 和 table stats 后端存在，但前端没有接入；
- frontier 分页与 retry/suppress、domain、execution trace、capture dossier 没有完整界面；
- generated script 只显示文件名，未使用 preview/diff；
- `scripts/domain/` 没有源码读写界面；
- topic review、通用 human labels 和 LLM job 没有界面；
- 当前 replay iframe 使用 `sandbox=""`，会禁止 JavaScript 和表单，与目标回放语义冲突。

### 3.3 不能误判为已完成的能力

- `llm_jobs` 目前只有 ORM/schema，没有提交 API、claimer、恢复机制或后台 worker。
- `human_labels` 目前只有 ORM/schema，没有 queue、写入 API 或消费流程。
- settings 的 `effective` 当前只可靠地修改 API 进程内的 Settings 单例；spawn worker 和独立 CLI
  进程不会自动获得相同覆盖值。
- `max_link_candidates_per_page` 当前没有生产消费者，不能在 UI 中显示为“已生效”。
- 当前 Site-AI asset 保存是直接覆写，没有 base digest、diff、trial 或 CAS 冲突检查。
- 当前 replay 仍以 `/{capture_kind}/{capture_id}` 为公共身份，并不能完成 POST 动态回放。

## 4. 最终前端信息架构

控制台改为有稳定 URL 的应用壳，左侧导航或窄屏顶部导航包含以下七个一级页面。每个页面都必须有
独立 loading、empty、error 和 stale 状态，不允许一个接口失败导致整个应用不可用。

| Route | English label | 核心工作流 |
| --- | --- | --- |
| `/overview` | Overview | readiness、schema、worker、storage、frontier、Site-AI、近期失败与快捷入口 |
| `/archive` | Archive | URL 搜索、存档 URL 列表、GET/POST 历史、capture dossier、Timemap、回放与分享 |
| `/crawl` | Crawl | 手工 GET/POST、frontier 分页、run-next、retry/suppress、domain、plan 和 execution trace |
| `/scripts` | Scripts & Site AI | domain/generated/package 文件、源码、diff、trial、治理、LLM job 和 notes |
| `/data` | Data & Statistics | 表规模、存储规模、列信息、受控分页浏览、过滤和排序 |
| `/review` | Review | 五类人工判断队列、证据、快捷打标、历史和纠错 |
| `/settings` | Settings | 分类参数、default/override/active/pending、生效方式、校验、reset |

全局壳保留后台刷新开关和最后更新时间，但刷新只失效当前页面相关 query。破坏性或不可逆操作使用
明确确认；普通 retry、label、save 不弹出多余确认。页面文案、按钮、错误信息和空状态全部为英文。

### 4.1 Archive 页面

Archive 是回放和历史的主入口，不再让用户先知道 capture ID。

- 按原始 URL、hostname、HTTP status、capture kind 和时间范围搜索；
- 先显示 URL 身份，再展开该 URL 的 capture 时间线；
- GET 时间线显示时间、状态、HTTP status、artifact 可用性、script 和 capture evidence；
- POST 时间线额外显示规范化 Content-Type、request body digest 和 response artifact；
- 选中 capture 后显示 manifest、dependency index、debug 信息和回放；
- 时间轴允许输入/选择目标 Unix 秒，并生成 `/render/{timestamp}/{raw-url}` 分享地址；
- 缺失资源必须在回放诊断中列出本地错误，不能静默访问 live site；
- 历史列表使用后端 cursor，不在浏览器中对“最近 100 条”假装完整历史。

### 4.2 Crawl 页面

- 手工抓取同时支持 GET 和 POST；POST 表单可输入 Content-Type 和文本/JSON/body；
- 显示 frontier 分页、分数、失败、抑制原因、next action，并接通 retry/suppress；
- 显示 domain 状态与 domain captures；
- 显示 sweep/plan runtime、最近 execution 和 capture trace；
- 所有执行按钮返回可点击的 capture 或明确失败原因，不只显示 toast。

### 4.3 Scripts & Site AI 页面

- 统一文件树区分 Hand-written Domain、Generated、Site-AI Packages、Approved Knowledge 和
  Review Notes；
- Generated 默认只读，可查看完整源码和真实 unified diff；
- `scripts/domain/*.py` 支持人工编辑和 LLM 修改；
- Site-AI package 继续使用现有 package/trial/approve/reject 治理，不绕开 promotion gate；
- 文件编辑器显示当前 SHA-256、dirty 状态、diff、validation 和 trial 结果；
- LLM job 作为可恢复的异步任务显示 queued/running/completed/failed；
- 只有人工点击 Apply 且 base digest 未变化时，candidate 才能原子替换目标文件；
- 当前执行中的 Python frame 不热替换；下一次 loader 读取因文件指纹变化自动使用新版本，无需重启。

“Global notes”需要在界面中区分两种语义：

- `global_prompt.md` / `global_notes.md` 是现有 legacy review assets，不应宣称会进入生成 agent；
- 真正提供给 LLM 的全局知识是经过人工批准的 `site_packages/knowledge/**/*.md`。LLM 可以提出修改，
  但必须经过 diff、规则校验和人工 promotion。

### 4.4 Data & Statistics 页面

- 显示所有 ORM 表是否存在、估算行数、列数、table/index/total bytes 和 ANALYZE 新鲜度；
- PostgreSQL 默认使用 `pg_class.reltuples` 等统计信息，不对大表自动执行精确 `COUNT(*)`；
- 表数据读取是只读、后端分页、后端排序和后端过滤；
- 密钥、credential payload 等敏感列保持遮蔽，即使当前产品不做登录；
- 不提供自由 SQL，不返回 artifact pack 中的正文 bytes。

### 4.5 Review 页面

一个页面聚合两套现有持久化，不为了 UI 统一而复制事实：

| UI queue | Persistence | Subject | Label vocabulary |
| --- | --- | --- | --- |
| Topic Relevance | `topic_page_labels` | `get_url` | `strong`, `weak`, `irrelevant` |
| Capture Quality | `human_labels` | `get_capture` / `post_capture` | `good`, `partial`, `bad` |
| Search Relevance | `human_labels` | GET/POST capture | `relevant`, `partly_relevant`, `irrelevant` |
| Link Importance | `human_labels` | `get_url` | `important`, `normal`, `unimportant` |
| Extraction Quality | `human_labels` | `site_ai_record_view` | `good`, `partial`, `bad` |

Topic Relevance 继续触发现有 score/suppression/训练链路。其他标签先作为可查询的人类事实；只有明确
实现消费者后才能在 UI 中声称它们会改变模型或调度。

`human_labels` 保持 append-only。纠错通过追加新标签完成，当前值按 `(created_at, id)` 最新者解释；
Search Relevance 的 query、rank、结果快照，Link Importance 的来源页面证据等放入现有
`evidence_json`，不新增列。

## 5. Wayback 风格回放 URL 契约

### 5.1 公共形式与双 origin 边界

为了同时满足“其他机器直接打开”和“归档 JavaScript 绝不把浏览器带到原站”，部署使用两个 HTTPS
origin，但仍是同一个 WebArchiver 后端实例：

- `APP_ORIGIN`（例如 `https://archive.example`）提供控制台和可分享的 replay wrapper；
- `REPLAY_ORIGIN`（例如 `https://replay.archive.example`）只提供 iframe 内的归档 payload。

两个 origin 使用相同的 Wayback path。远程用户打开的是：

```text
GET {APP_ORIGIN}/render/{timestamp}/{original_url:path}
```

wrapper 中归档页面及其全部重写请求使用：

```text
GET  {REPLAY_ORIGIN}/render/{timestamp}/{original_url:path}
POST {REPLAY_ORIGIN}/render/{timestamp}/{original_url:path}
```

`APP_ORIGIN` 的 route 不读取 artifact，只生成固定 wrapper 和指向 `REPLAY_ORIGIN` 的 sandboxed iframe；
`REPLAY_ORIGIN` 的 route 才执行 GET/POST capture lookup。两个 hostname 可以终止到同一反向代理和同一
ASGI 进程，不需要第二套数据库或服务端浏览器。

由于 fragment 不会发送给 APP server，wrapper 的项目自有脚本读取自身 `window.location.hash`，再把它
作为 fragment 附加到 iframe 的 replay URL；它不能混入嵌入原 URL 的 path/query。wrapper 生成 iframe
`src` 时还必须使用同一 raw URL serializer 并做 HTML attribute escaping。

示例：

```text
https://archive.example/render/1767225600/https://example.com/a/b?q=one%20two#section-2
```

- `timestamp` 必须是非负十进制 Unix 秒整数；小数、ISO 字符串和 14 位 CDX 时间都不接受；
- `original_url` 必须是绝对 `http` 或 `https` URL；拒绝 userinfo、控制字符和非法端口；
- fragment 不属于 HTTP 请求身份。重写器把它保留为外层 replay URL 的 fragment，服务端不会收到它；
- 原 URL 的 query 就是 replay 请求 path 后面的 query，不增加任何 replay 自有 query 参数；
- replay payload 的 GET 和 POST 使用同一路径，HTTP method 决定查询 `get_captures` 还是
  `post_captures`；
- 其他 method 返回 `405`，不会代理到原站。

### 5.2 为什么不用 Base64

Base64url 确实能让路由分隔更简单，但会增加约三分之一长度、降低可读性，并要求每个链接额外编解码。
Wayback Machine 采用的也是 timestamp 后直接嵌入原始绝对 URL 的形式。这里选择浏览器原生 URL
序列化加必要 percent-encoding：scheme、host 和路径结构仍可读，空格、Unicode 和保留字符由 URL
标准处理。

不能对整个原 URL 使用 `encodeURIComponent`，也不能依赖 FastAPI 已解码的 path parameter。实现必须：

1. 客户端先用 `new URL(value, archivedBase)` 解析相对地址并生成绝对 URL；
2. hostname 使用浏览器的 IDNA 序列化，非 ASCII path/query 使用 UTF-8 percent-encoding，非法 URL
   在客户端直接标记为本地错误；
3. 将 `hash` 单独保留为 replay URL 的 fragment；
4. 服务端从 ASGI `raw_path` 和原始 `query_string` 重建嵌入 URL，只进行一次受控解析；
5. 保持 `%2F`、`%23`、重复 query key、query 顺序、空 query value 和非默认端口的身份语义；
6. 反向代理必须关闭会合并 `//`、解码 `%2F` 或重写 request target 的规则。

捕获入口和回放入口最终必须共用同一 canonical wire-URL helper：host 统一为 IDNA A-label，path/query
只编码非 ASCII code point，已经存在的 ASCII percent escape、保留字符、query 顺序和值保持不变。
不使用会排序 query 或丢弃 tracking 参数的 SURT 作为 capture 查询身份。

既有数据可能在 `get_urls` / `post_urls` 中保存 Unicode host/path，而浏览器一定会请求 A-label 加
percent-encoded URL。为避免大规模合并 frontier/domain 事实，也不增加索引，read-only lookup 固定尝试一个
有界等价集合：A-label/U-label host，以及 path/query 的 canonical form 与“只解码有效非 ASCII UTF-8
octets”的 legacy form；绝不解码 `%2F`、`%23`、`%26` 等 ASCII 保留字符。若多个现有 URL row 命中，
聚合它们的 `url_id` 后通过现有 capture URL 索引共同选择最近时间，而不是任意挑一行或扫描全表。新写入
只使用 canonical form。测试必须覆盖重复 representation 跨多个 url_id 的历史合并。

### 5.3 父时间传播

最外层 URL 的 timestamp 是目标时间。服务器选中 capture 后，将该 capture 的实际 `finished_at`
向下取整为 Unix 秒，注入为 `parentTimestamp`。HTML、CSS 和运行时产生的每个子 URL 都使用：

```text
{REPLAY_ORIGIN}/render/{selected_parent_capture_second}/{absolute_child_original_url}
```

如果子资源本身是 HTML 或 CSS，它被选中后再以自己的实际 capture 秒作为下一层父时间。这样每一层都
围绕产生该引用的父 capture 选择临近资源，同时 URL 中仍只有时间和原 URL，没有内部 capture ID。

## 6. 不新增索引的直接 capture 查询

### 6.1 GET 查询

查询发生在 `get_captures`，不是新表，也不是删除后的兼容视图：

1. 用只读 URL identity helper 解析原 URL，依次定位 canonical/有界 legacy 等价的 apex、full domain、
   scheme 和一个或多个 `get_urls` row；
2. 使用现有 `get_captures.url_id` 索引取得这些等价 URL row 的 capture 候选；
3. 只保留未软删除、`finished_at` 非空、响应 artifact 引用有效的已结算 capture；HTTP 4xx/5xx
   只要确有归档响应也可回放，不能只保留 2xx；
4. 定义 `capture_second = floor(epoch(finished_at))`；
5. 以如下 key 取最小值：

   ```text
   (abs(capture_second - target_second), capture_second, capture_id)
   ```

6. 读取选中 capture 的 `artifact_id`，再次校验 Artifact row 和 pack bytes；
7. 没有候选返回本站 `404`。选中事实存在但 pack bytes 损坏/缺失时返回明确的本站存储错误，不能悄悄
   改选更远 capture，更不能回源。

`capture_id` 只用于数据库主键、内部 dossier 和同秒确定性 tie-break，不进入公共 replay URL。

### 6.2 性能边界

设 capture 总数为 `N`，某一 URL 的历史数为 `k`。现有 URL identity 唯一索引和
`get_captures.url_id` 索引把查询从 `N` 缩到 `k`，但没有 `(url_id, finished_at)` 或
`(url_id, id)` 复合索引，因此任意目标时间选择仍是最坏 `O(k)`。

即使先验保证 `finished_at` 随全局 ID 单调增长，也不能凭主键对“某个 URL 的历史”做有保证的
`O(log k)` 查找，因为不同 URL 的 ID 交错，单列 `url_id` 索引也不提供 capture ID/时间顺序。
`get_urls.last_capture_id` 只能加速 latest，不能解决任意时间查询。

这是本方案明确接受的极简取舍。实现记录 `candidate_count` 和 lookup latency 以便观察，但本执行方案
不会在超过阈值时自动创建索引；任何未来索引都必须另行讨论和批准。

### 6.3 POST 查询

POST 只由归档页面的 POST fetch/XHR/form/beacon 进入：

1. 解析 raw URL 和请求 Content-Type；
2. 按第 7 节规范化 Content-Type 和 multipart body；非 multipart body 保持精确 bytes；
3. 通过 URL identity 加规范化 Content-Type 只读定位一个或多个等价 `post_urls`；
4. 用现有 XXH3-128 和 size 定位 request `artifacts`，读取候选 artifact bytes 与规范化入站 body
   逐字节比较；只有完全相同才继续，再以
   `(artifact_id, request_content_type_code)` 定位 `request_bodies`；
5. 使用现有 `post_captures(request_body_id, url_id)` 索引取得匹配请求的历史；
6. 对有效 `response_artifact_id` 按与 GET 相同的最近、旧侧、较小 ID 规则选择；
7. 返回归档 response status、Content-Type 和 body。找不到完全匹配的请求身份就返回本站错误。

hash 加 size 只是候选定位，不是最终相等证明；发生 content-hash collision 时必须本地不匹配，不能重放
错误 POST。JSON 空白、form field 顺序和普通二进制 body 的差异仍是不同请求；本阶段不做更深的语义等价。
所有 lookup helper 都必须是 read-only，回放不得调用 `get_or_create_*` 写入 URL、codebook 或 artifact。

### 6.4 Timemap 与 Timegate

- Timemap 只读取有效 GET captures，并按 `(capture_second, id)` 稳定分页；
- Timegate 也只在 GET captures 中按相同最近规则选择；
- POST 可以出现在 Archive 的历史视图，但绝不出现在普通 Timemap/Timegate；
- 删除 index-first/fallback 双路径，source 明确写为 `get_captures`；
- `/api/replay/urlkey-index-coverage-profile` 直接删除，不改名保留；
- Timegate 生成的 memento 地址使用 `APP_ORIGIN /render/{timestamp}/{raw-url}` wrapper，不暴露 payload
  origin 的裸 HTML 地址。

这里的“POST 不进入 Timemap”不等于不保存 POST。POST capture 仍是包含 endpoint、规范化
Content-Type、request body、时间、HTTP status 和 response artifact 的一等存档/审计事实，也仍显示在
Archive 历史中。区别在于 URL 本身不足以标识 POST representation：同一个 URL 可以有许多不同 body。
如果把它放入普通 Timemap，Timegate 只凭 URL 和时间就可能选出错误 body 的响应。因此 POST 只作为
“归档页面发出了相同 method + URL + Content-Type + body”时的精确回放候选。

## 7. Multipart 规范化契约

### 7.1 Content-Type 事实

浏览器通过 `FormData` 发送时通常生成：

```text
multipart/form-data; boundary=----abc123
```

但实现不能假设字符串永远完全相同：参数名不区分大小写，boundary 可以带引号或伴随其他参数，
并且 MIME 还有 `multipart/mixed`、`multipart/related` 等 subtype。`boundary` 参数的标准语义属于
`multipart/*`，但不能反过来用“出现了名为 boundary 的任意参数”判断 media type；必须先解析
type/subtype，再决定是否执行 multipart 规范化。

### 7.2 固定 boundary

项目初始化时生成一次高熵 ASCII boundary，作为部署配置在所有 API、CLI 和 worker 进程间共享。
它不写入新表或新字段，也不允许通过普通 Settings 页面随意修改。改变它会改变 request artifact
身份，因此属于需要显式离线迁移的 restart-required 配置。

规范化步骤：

1. 用结构化 Content-Type parser 解析 media type 和参数；
2. 非 `multipart/*` 不执行 boundary 特殊处理；
3. `multipart/*` 必须有合法 boundary，否则拒绝该 request identity；
4. 从持久化 Content-Type 身份中删除 boundary；其他有语义的参数按确定性格式保留；
5. 只替换 body 中作为 MIME delimiter line 的 boundary，包括 closing delimiter；
6. part 顺序、part headers、换行和 part payload bytes 保持原样；
7. 用规范化后的 bytes 进入现有 artifact `(size_bytes, content_hash)` 去重和 RequestBody 身份。

这只消除随机 boundary 引起的差异，不宣称实现 multipart 完整语义等价。项目已经接受固定 boundary
碰巧出现在上传文件 bytes 中的碰撞风险；实现仍需用测试固定这一已接受行为，避免以后悄悄改变 hash
语义。

### 7.3 既有数据

部署新匹配逻辑前执行一次幂等离线规范化。Content-Type 身份同时存在于
`post_urls.request_content_type_code` 和 `request_bodies.request_content_type_code`，两侧必须作为一个事务
共同迁移：

1. 读取已有 multipart RequestBody artifact，按其原 boundary 生成 fixed-boundary artifact 和
   no-boundary Content-Type code；
2. 复用或创建已有模型允许的 Artifact / RequestBody；
3. 为原 PostUrl 的 exact URL identity 复用或创建使用同一 no-boundary Content-Type code 的 PostUrl；
4. 同时把 `post_captures.request_body_id` 和 `post_captures.url_id` 指向新的配对，并校验 PostUrl 与
   RequestBody 的 Content-Type code 相同；
5. 处理唯一约束冲突和多行合并后，只删除/软删除完全无引用的旧 RequestBody/PostUrl；共享 artifact
   不做激进清理。

无法解析的历史 multipart 记录生成迁移报告并保持不可匹配，不能在在线 lookup 中增加长期 legacy
分支。该迁移不增加表、字段或索引。

## 8. 浏览器端回放方案

最终方案由三层共同完成，缺一不可：

```text
server-side HTML/CSS static rewriting
          +
injected client replay runtime
          +
fail-closed CSP/network policy
```

服务端没有 Chromium。远程用户只需通过 HTTPS 打开 `APP_ORIGIN` 的 `/render/...` wrapper；iframe
中的所有转换请求都回到同一部署的 `REPLAY_ORIGIN`。

只在返回 HTML 时改 URL 无法处理之后由 JavaScript 构造的请求；只在浏览器 runtime 中 hook 请求又来不及
阻止 parser/preload scanner 发出的早期静态请求，也无法覆盖全部不可重定义 API。因此两种思路不是二选一：
静态重写负责早期、可解析请求，runtime 负责动态请求，CSP 负责让遗漏项本地失败。

### 8.1 服务端静态重写

在浏览器解析前处理能够静态发现的 URL：

- HTML：`href`、`src`、`srcset`、`action`、`formaction`、`poster`、`data`、SVG href、meta refresh、
  `<base>`、inline style；
- CSS：`url()` 和 `@import`，包括 style attribute 和外部 stylesheet；
- 删除或本站化 `dns-prefetch`、`preconnect`、`prefetch`、`prerender`、`ping` 等网络 hint，并设置
  `X-DNS-Prefetch-Control: off`；
- navigation 和 subresource 都生成 Wayback 风格 URL；
- 移除会阻止本站 runtime 的归档 meta CSP；由 replay response 设置唯一的本站 CSP；
- 对经过内容重写的资源移除不再成立的 SRI `integrity`；
- HTML runtime 必须注入在归档脚本执行之前。

必须用 HTML/CSS parser 或 tokenizer，不用一组无法处理 quoting、escaping 和 `srcset` 的正则表达式。
普通相对模块 import 会因 Wayback 路径结构自然留在 `/render/{timestamp}/https://host/path/` 下；绝对或
root-relative module specifier 需要静态 JS module specifier 重写，无法可靠解析时本地失败而不是回源。

### 8.2 注入的 client runtime

runtime 只做 URL 转换和本地失败，不抓取 live site。至少覆盖：

- `window.fetch` 和 `Request`，保留 method、headers 和可重放 body；
- `XMLHttpRequest.open`；
- GET/POST form submit，包括动态 action、`formaction` 和 GET form query 合并；
- `navigator.sendBeacon`；
- 动态设置的 URL attributes/properties、`setAttribute` 和新增 DOM node；
- `Image`、`Audio`、Worker/SharedWorker URL 和 `importScripts` 中可转换的普通 HTTP(S) URL；
- click/navigation 和 `window.open` 的可拦截路径；
- 相对 URL 始终相对于归档文档的 original base，而不是 WebArchiver 自身 URL。

MutationObserver 是补充，不是唯一方案，因为浏览器可能在异步 observer 回调前就开始加载动态 `src`。
常见 URL property setter 必须同步转换。

WebSocket、EventSource、WebTransport、WebRTC/STUN、归档页面注册 Service Worker、不可解析的动态
module import 和非 GET/POST method 返回明确的本地 unsupported error。它们不能绕过到 live site。

### 8.3 不可逃逸 wrapper、sandbox 和 CSP

仅给裸 HTML 加 CSP 无法阻止所有顶层 `location` navigation；同源 iframe 如果同时允许 scripts 和
same-origin，还可能访问父页面并移除自己的 sandbox。因此严格离线回放不能把归档 HTML 作为
`APP_ORIGIN` 的顶层文档直接打开。

`APP_ORIGIN /render/...` 永远返回由项目控制、且不包含归档 JavaScript 的 wrapper。wrapper 只嵌入：

```html
<iframe
  sandbox="allow-scripts allow-forms allow-same-origin"
  src="https://replay.archive.example/render/{timestamp}/{original_url}">
</iframe>
```

这里允许 `allow-same-origin` 是为了让 fetch、module 和表单保持普通浏览器语义；安全边界来自 iframe 的
document origin 与父 wrapper **必须不同**。归档页面受同源策略限制，不能读取父 DOM 或移除 iframe
sandbox。sandbox 不给 `allow-top-navigation`、`allow-popups` 或下载能力。

wrapper CSP 的 `frame-src` 只允许配置的 `REPLAY_ORIGIN`，所以 iframe 把自身导航到原站也会被父 policy
阻止；payload response 的 CSP 再把 default/connect/img/media/font/frame/form-action 限制为
`REPLAY_ORIGIN`、`data:` 和确有需要的 `blob:`。payload 可以保留 inline script/style 和 eval 能力，
但归档页面自己的 meta CSP 要由服务端移除。

`REPLAY_ORIGIN` 的 HTML payload 只允许以 iframe navigation 使用；普通顶层 `Sec-Fetch-Dest: document`
请求重定向回对应 `APP_ORIGIN` wrapper 或直接拒绝。控制台内预览和“Open full page”都打开 wrapper，绝不
提供绕过 wrapper 的裸 HTML 链接。两个 origin 缺一、被反向代理合并，或无法保持跨 origin 时，就不能满足
严格离线要求，必须停止发布而不是退回同源 iframe。

发布验收仍需记录支持浏览器的全部 network request，用包含早期静态资源、动态 property、fetch/XHR/form、
worker、popup 和 location navigation 的 fixture 证明外部测试服务器收到 0 个请求。网络测试用于验证强制
边界的实现，不是用有限 fixture 代替该边界。

### 8.4 已接受的回放限制

- 当前存档没有的 CSS、图片、字体、脚本或 API response 会本地 404；本阶段不扩大 Playwright 子资源
  持久化。
- 现有 schema 没有保存的完整 response headers、cookie、redirect chain、流式时序和连接状态无法恢复。
- WebSocket/SSE、浏览器扩展 API、DRM、跨页面共享存储和原站 Service Worker 不做历史仿真。
- 全部资源变为同源后，CORS、`Response.url`、cookie/localStorage origin 等行为与原站不完全一致。
- HTML/CSS 重写后的 bytes 与原 artifact 不同；原 artifact 保持不变，响应时派生内容不反写存档。
- 允许执行归档 JavaScript 且不做认证，是已经接受的自用部署风险；独立 `REPLAY_ORIGIN` 仍必须只挂载
  replay payload surface，不能同时暴露 settings、scripts 或其他 operator API。

### 8.5 已讨论但不采用的拦截技术

| Technology | 原理 | 能力 | 本方案不采用的原因 |
| --- | --- | --- | --- |
| Service Worker | 在 HTTPS origin 和 scope 下注册 worker，通过 `fetch` event 处理受控页面发起的 request | 能在浏览器内统一响应许多同源/跨源 subresource request，并可返回本地 archive response | 首次导航安装前不受控，有 install/activate/update/持久状态和 scope 问题，不能可靠接管离开 scope 的顶层导航，还会与归档页面自己的 Service Worker 冲突 |
| Browser extension | 使用扩展的 webRequest/declarativeNetRequest 等权限观察或改写浏览器请求 | 覆盖面比页面 monkey patch 大，可在请求层工作 | 每台客户机、每个浏览器都要安装和授权，API/商店策略不同，不满足“发一个普通网页 URL 给其他机器即可打开” |
| Forward proxy | 把浏览器 HTTP(S) 流量先送到代理，代理把原站请求映射为 archive response | 理论上覆盖页面脚本之外的大多数网络流量 | HTTPS 需要客户端信任 MITM CA 或特殊浏览器配置；所有远端用户都要改代理设置，部署和故障边界远超自用 Web 页面 |
| CDP | 控制一个 Chromium 实例，通过 DevTools Network/Fetch domain 暂停 request 并 `fulfillRequest` | 对受控 Chromium 的 request、frame 和 navigation 覆盖强，便于录制和自动测试 | 只能控制由服务端或用户显式连接的浏览器，不会自动控制其他机器上的普通浏览器；需要浏览器进程和会话生命周期，已明确排除 |
| CSP | 浏览器在解析 response policy 后按 resource type 和 destination 判断是否允许请求 | 无需安装，能把漏掉的外站 subresource/connect/form 请求 fail closed | CSP 只能允许/阻止，不能把原 URL 映射为 archive URL；各浏览器对顶层 navigation 等边界不完全一致，所以只能作为静态重写和 runtime 的最后一层 |

最终选择不是声称 client runtime 比这些技术覆盖更广，而是它唯一满足“普通远程浏览器、无安装、无服务端
浏览器”的产品约束；覆盖不足由静态重写、CSP 和真实网络泄漏测试共同约束。

## 9. 时间表示契约

### 9.1 数据库

`get_captures.finished_at`、`post_captures.finished_at` 及其他现有时间列继续使用 SQLAlchemy
`DateTime(timezone=True)`，PostgreSQL 对应 `TIMESTAMPTZ`。

`TIMESTAMPTZ` 表示全球时间轴上的一个 instant。PostgreSQL 内部按 UTC 基准存储，不保留原输入的时区
名称；同一 instant 在上海、伦敦或纽约写入后是同一个值，只会根据 session timezone 显示成不同本地
钟表时间。因此它比“无时区标准时间”更适合持久化事实。

当前绝大多数持久化时间并不是字符串：capture 的 `started_at` / `finished_at`、mixin 的
`created_at` / `updated_at` 等都是 timezone-aware datetime。旧 `replay_urlkey_capture_index.timestamp`
才是 14 位字符串，同时另有一列 `capture_datetime TIMESTAMPTZ`；该整张表会按第 10 节删除。当前部分
HTTP JSON 使用 `.isoformat()` 字符串只是序列化方式，不是数据库存储类型。

### 9.2 外部边界

- replay path、API query/body 和普通 JSON response 中的时间统一为 Unix 秒整数；
- UI 可以按浏览器 locale 显示，但提交时仍发送原整数；
- duration 配置继续明确以 seconds 命名，不与 absolute timestamp 混用；
- 数据库保留微秒，外部边界统一 `floor(epoch)`；同秒冲突由 ID 稳定解决；
- 不再让同一产品 API 同时接受 Unix、ISO、`YYYYMMDDhhmmss` 三种输入。

Memento HTTP header 和 CDXJ 是协议格式适配器：如果保留标准 `Memento-Datetime` / `Accept-Datetime`，
它们必须继续使用 HTTP-date；CDXJ 输出也必须继续使用其 14 位格式。核心 Timegate query 使用整数
`timestamp`，Timemap JSON 使用整数。协议输出格式不是数据库时间模型，也不能为了表面统一而产出
不符合标准的“Unix CDXJ”。

## 10. 彻底删除 `replay_urlkey_capture_index`

### 10.1 为什么可以删除

该表是 capture 派生投影，没有指向 GET/POST capture、URL 或 artifact 的外键。它重复保存 SURT
urlkey、14 位 timestamp、capture datetime、kind/id、status、MIME 和 digest。当前 urlkey 还会排序
query 并丢弃部分 tracking 参数，与本项目精确保存 path/query 的 URL 身份不一致。

删除它不会删除 canonical capture 或 artifact，但当前代码把它用于查询和“Capture+Replay”持久化证明，
所以不能只执行 `DROP TABLE`。

### 10.2 完整替换清单

1. 从 `model_captures.py` 和 `db/models.py` 删除 ORM 与导出；
2. 删除 `replay/urlkey_index.py` 的表读写、coverage、nearest 和 Timemap 实现；仍需的纯格式函数移到
   memento/url identity 模块，不保留同名 facade；
3. capture 创建路径删除 upsert，包括 baseline script、Site-AI live fetch 和 benchmark seed；
4. 将 `CaptureReplayPersistenceIdentity` 改成纯 `CapturePersistenceIdentity`；receipt fingerprint 直接覆盖
   capture、URL identity chain、response artifact/content type，以及 POST 的 RequestBody/request artifact；
5. worker、script execution 和 Site-AI live gate 直接验证并锁定上述事实，不再要求 replay row；
6. live supersession 只锁定和软删除 capture，不删除 replay row；
7. trial schema clone 清单移除该表；
8. Memento/Timegate/coverage/profile 全部改为 direct GET capture 查询；
9. 删除 `/api/replay/urlkey-index-coverage-profile`；
10. 重命名 `ReplayUrlkeyIndexPersistenceError` 等泄漏旧概念的异常；
11. 更新 schema head、架构文档、持久化原则、route inventory 和所有相关测试；
12. 不保留 index-first/fallback、空 API、兼容 dataclass 或“以后可能用”的表名。

### 10.3 数据库迁移

新增下一版 Alembic revision 只做条件删除：

```sql
DROP TABLE IF EXISTS replay_urlkey_capture_index;
```

这次 revision 不创建表、列或索引。由于 `0099_final_schema` 使用当前 ORM metadata 创建新库，从 ORM
删除模型后 fresh database 本身可能没有旧表，所以 migration 必须支持表不存在。

单实例采用 stop-the-world 发布：停止 API/worker/CLI，备份数据库，部署不再读写旧表的代码，执行 migration，
校验 schema head 后再启动。旧表是派生数据，不需要 backfill；downgrade 不承诺恢复历史投影，如必须回退，
应从 capture 事实离线重建旧版本所需内容，而不是保留双写。

## 11. Settings 目标语义

### 11.1 API 返回模型

现有 `runtime_settings` 继续作为白名单 DB overlay，不新增字段。`SettingSpec` 在代码中增加以下 metadata，
由 `GET /api/settings` 派生返回：

- `category`；
- `apply_mode`: `live`、`next-run` 或 `restart-required`；
- `default_value`、`override_value`、`active_value`、`pending_value`；
- type、minimum、maximum、description；
- `restart_targets` 和最近更新时间。

写入 restart-required 参数时只更新 pending value，不伪装成当前进程已经生效。Reset 删除 DB override，
恢复环境 baseline；正在执行的 capture/plan 始终使用启动时取得的一致配置 snapshot。

### 11.2 当前 15 个白名单参数的目标分类

| Apply mode | Parameters | 生效边界 |
| --- | --- | --- |
| `restart-required` | `crawl_workers`, `plan_workers`, `worker_max_processes`, `sweep_min_round_interval_seconds` | 重建 crawl pool、plan pool、worker executor 或 runner 后 |
| `next-run` | `plan_max_fetches`, `plan_max_seconds`, `default_request_timeout_seconds`, `default_playwright_timeout_seconds`, `max_link_candidates_per_page`, `frontier_model_save_every_updates`, `escalation_enabled`, `escalation_max_tiers`, `proxy_pool_enabled`, `proxy_cooldown_seconds`, `worker_capture_timeout_seconds` | 下一 capture、page、plan slice 或模型更新边界 |

`host`、`port`、database URL、artifact/scripts roots、pack layout、process isolation、worker memory limit、
credential 和 solver keys 保持环境配置、只读/脱敏并标记 restart-required。数据库连接本身不能依赖尚未连接
的 DB overlay。

实现前必须处理两个现状：spawn worker 打开 DB 后要加载 override snapshot；长驻 scheduler/CLI 要在明确
round/slice 边界刷新。`max_link_candidates_per_page` 必须接入真实消费者或从可编辑列表删除，不能保留
无效旋钮。真正共享的 worker executor 应在 composition root 构造，池大小才有单实例一致语义。

## 12. 脚本、笔记与 LLM 修改

### 12.1 文件边界

允许的 target 明确列举，不接受任意服务器路径：

- `scripts/domain/*.py`：可人工编辑、可提交 LLM rewrite；
- `scripts/generated/`：默认只读，通过生成/治理流程产生；
- Site-AI package 文件：复用 package generation/rewrite 和 promotion gate；
- approved global knowledge：受控 `site_packages/knowledge/**/*.md`；
- legacy review notes/prompt：可以人工编辑，但 UI 必须标明不会自动进入 agent knowledge。

所有路径先 resolve 到允许 root，拒绝 traversal、symlink、非 regular file、超限文件和错误 extension。

### 12.2 统一工作流

```text
read target + base SHA-256
        -> submit llm_jobs row
        -> worker claims job
        -> isolated draft
        -> compile/static validation/contract checks
        -> script trial or note knowledge checks
        -> unified diff + evidence
        -> human Apply / Reject
        -> SHA-256 CAS + atomic replace
```

- LLM 永远只写受控 draft directory；
- Apply 比对目标当前 SHA-256 与 job 的 base digest，不同则 `409`，禁止覆盖并要求重新生成/rebase；
- Python 脚本至少通过 compile、import/capability policy、contract validation 和选定 trial；
- knowledge Markdown 通过 path、大小、noise、apex scope 和 approved/candidate 规则；
- Apply 只能成功一次，使用临时文件加原子 rename；
- 人工直接编辑也使用相同 base digest/CAS 和 atomic write，只是没有 LLM 阶段；
- Site-AI candidate 继续产生新 package，不原地篡改已批准 package。

### 12.3 极简复用 `llm_jobs`

不增加 job 表、字段或索引。现有 `kind=generate|rewrite` 足够：具体 target kind 放入有版本的
`result_json` lifecycle envelope。queued 时 envelope 保存 target descriptor、base digest 和受限 options；
完成后追加 draft path/digest、diff summary、validation/trial 和 apply result。大源码和完整 patch 放受控
draft 文件，不塞入 JSONB。

worker 使用现有 `(status, id)` 索引和 `FOR UPDATE SKIP LOCKED` 认领，写 `worker_token`、started/finished
和 heartbeat 时间；超时 running job 可由单实例恢复。API 支持 submit、list/detail、retry failed、apply
completed 和 reject。为保持现有 enum 不变，取消 queued job 记录为 `failed` 加结构化
`cancelled_by_operator` reason；不能把同步 HTTP rewrite 冒充可恢复 job。

## 13. 后端 API 工作

下表是目标 surface。优先扩展已有路由；只有当前资源边界明显不匹配时新增路由。

| Area | Work |
| --- | --- |
| Replay | `APP_ORIGIN` 新增 GET wrapper，`REPLAY_ORIGIN` 新增 `GET/POST /render/{timestamp}/{original_url:path}` payload；Timemap/Timegate 改为 GET-only、整数 timestamp、direct capture lookup；删除 capture-ID 公共回放入口和 URL-key coverage API |
| Archive history | 将 capture 列表改为 GET/POST 统一 keyset page；增加按精确 URL 的完整历史和 URL identity 搜索，不再各取 100 条后拼接 |
| Capture dossier | 复用 detail/manifest/dependency/debug/revisit endpoints，统一时间整数和 artifact availability |
| Crawl | 前端接通 frontier page/run-next/retry/suppress、domain、runtime queue 和 execution trace；补充缺失的稳定 cursor/filter contract |
| Scripts/files | 接通 generated preview/diff 和 package files；增加受控 domain/knowledge file list/read、CAS manual save |
| LLM jobs | 激活现有 `llm_jobs` 的 submit/list/detail/cancel/retry/apply/reject API 和 worker |
| Review | Topic Relevance 保留现有 API；为四类 `human_labels` 增加 queue、append label、subject history/latest API，并校验 subject 和 vocabulary |
| Settings | 扩展现有 API 的 category/apply metadata、active/pending/restart target；接通 worker/CLI overlay |
| Tables | 扩展 stats 及受控 schema-driven page/filter/sort；保持 estimate-first 和敏感列遮蔽 |
| Shell | 增加 SPA fallback 和双 origin dispatch，但 `/api/*`、两个 origin 的 `/render/*`、health 和 static asset 不能被 fallback 吞掉；`REPLAY_ORIGIN` 不挂载 operator API |
| Auth | 删除或隐藏误导性的 `local-password` 状态；不新增登录 middleware |

所有列表接口使用稳定 keyset cursor；limit 有上下界。错误响应统一包含 machine-readable reason 和可显示的
English detail。回放的 missing URL、missing request identity、missing capture、missing artifact 和 corrupt pack
必须可区分，但状态码绝不能触发回源。

## 14. 前端实施工作

1. 引入客户端路由和七个页面，保留 React Query、集中 API client 和当前 toast/theme 基础；
2. 将手工维护的 response types 补齐，优先从 OpenAPI 生成或至少增加契约测试，避免接口漂移；
3. Archive 实现 URL search、完整 history、timeline、dossier、timestamp selector、share link 和 JS replay；
4. Crawl 接通现有 frontier/domain/execution endpoints；
5. Scripts 实现文件树、editor、unified diff、job status、validation/trial 和人工 apply；
6. Data 接通 table stats 和后端分页表浏览，移除浏览器内仅对当前 50 行排序的假象；
7. Review 聚合 topic 与 generic label queues，提交后预取下一项，并能查看标签历史；
8. Settings 根据 value type 使用 checkbox、number input/stepper 等合适控件，显示 apply mode 和 pending restart；
9. replay preview 允许 JavaScript/forms，并提供全页打开；不能继续使用阻止所有脚本的空 sandbox；
10. 为所有 mutation 做 button pending/disabled、重复提交保护、成功后的精确 query invalidation；
11. 支持 desktop 和 mobile，无文字溢出、工具栏跳动或 iframe 覆盖其他内容；
12. Vite dev proxy、生产 static mount、双 origin 开发配置和 SPA fallback 同时覆盖 `/render`。

## 15. 执行阶段与完成门

### Phase 0：冻结契约与基线

- 将本文作为实现基线；
- 为当前 schema、API inventory、frontend build/test 和 capture persistence 建立可重复基线；
- 添加公共时间、raw URL、错误 reason 和 cursor 的契约测试骨架；
- 记录迁移前 replay index 行数、orphan 情况和 multipart request 数，仅作诊断，不保留新表。

完成门：当前测试基线可重复；所有后续阶段有明确失败测试；没有修改用户现有未相关变更。

### Phase 1：移除 replay index，建立 direct GET truth

- 实现只读精确 URL -> `get_urls` -> `get_captures` lookup；
- 将 capture settlement/persistence proof 改为直接验证 capture/URL/artifact graph；
- 移除所有 replay index upsert、lock、delete、fallback 和 trial clone；
- Timemap/Timegate 改为 GET-only direct scan；
- 删除 coverage API、ORM、异常名和旧测试语义；
- 增加只 DROP TABLE 的 Alembic revision，并更新 schema head/docs。

完成门：生产代码和测试不再依赖旧表；除删除迁移及本决策记录外，现行架构文档不再把旧表写成有效
事实；fresh DB 不创建旧表；升级 DB 表被删除；schema 没有新增 table/column/index；GET
nearest/tie/missing artifact 全部通过。

### Phase 2：统一时间和 Wayback GET 回放

- 实现 raw request-target parser、canonical/legacy-bounded identity resolver 和 serializer；
- 将产品 API 时间输入/输出迁移到 Unix 秒；
- 实现 `APP_ORIGIN` wrapper 和 `REPLAY_ORIGIN /render/{timestamp}/{raw-url}` GET payload；
- 完成 HTML/CSS 静态重写、parent timestamp 传播、runtime 和 replay CSP；
- 将 Memento 标准输出隔离为格式 adapter；
- 当前 capture-ID render 只在内部 dossier 临时使用，完成迁移后删除公共依赖。

完成门：Unicode、IDNA、legacy/canonical duplicate URL rows、`%2F`、`%23`、query order、
default/non-default port、fragment、双 origin 和反向代理路径测试通过；任意时间选择确定；没有网络回源；
归档 JavaScript 在支持浏览器执行。

### Phase 3：POST 与 multipart

- 实现固定 boundary 配置和两侧规范化；
- 执行既有 multipart RequestBody 幂等迁移；
- 实现 POST URL/body/content-type direct lookup 和 nearest selection；
- runtime 覆盖 POST fetch/XHR/form/beacon；
- Timemap 测试明确排除全部 POST。

完成门：除 boundary token 外其余 bytes 完全相同的 multipart 匹配同一 request identity；普通 body
差异和 hash+size collision 均不匹配；GET 永不使用 POST response；缺失 POST 返回本站错误；旧数据迁移
报告为零未解释失败或有明确人工清单。

### Phase 4：控制台后端工作流

- 完成 capture/history cursor API；
- 修复 settings 的跨进程/构造期语义并扩展 metadata；
- 激活 `llm_jobs` worker/API 和受控 file CAS；
- 激活四类 `human_labels` API，复用 Topic Relevance；
- 扩展 table stats/browser，补齐 scripts/diff/package files contract；
- 统一 API timestamp 和错误 envelope。

完成门：每个目标页面都有可工作的后端路径；worker restart/recovery、file conflict、append-only label 和设置
生效边界均有集成测试；仍无新增表、列或索引。

### Phase 5：七页前端

- 建立 routed shell；
- 按 Overview -> Archive -> Crawl -> Scripts -> Data -> Review -> Settings 顺序接入；
- 删除被新页面替代的长页重复 panel；
- 完成 loading/empty/error、cursor、mutation 和 responsive behavior；
- 让 replay preview 执行 JavaScript，并提供稳定分享地址。

完成门：全部页面可从 URL 直接打开和刷新；浏览器前进/后退正确；所有核心工作流不需要 Swagger 或 CLI；
英文文案完整；desktop/mobile Playwright 截图无重叠和溢出。

### Phase 6：离线保证、迁移与收尾

- 运行双服务器网络泄漏测试，外部服务器计数必须为 0；
- 检查全部响应与 console error，修复 CSP/runtime 漏口；
- 执行单实例停机迁移演练、备份恢复演练和 multipart 数据演练；
- 更新 route inventory、architecture、persistence principles、setup 和 operator 文档；
- 删除旧 endpoint、旧 frontend dead code 和兼容测试，不留下两套回放身份。

完成门：第 16 节验收标准全部满足后，才把新控制台和 replay 标记为完成。

## 16. 测试与最终验收标准

### 16.1 后端与数据库

- schema 中不存在 `replay_urlkey_capture_index`，且本变更没有新增索引；
- `EXPLAIN`/SQL 证据表明 GET 先按 `url_id` 缩小范围，POST 使用现有 request-body/url 索引；
- nearest 覆盖 before、after、等距旧侧、同秒小 ID、soft delete、HTTP error response 和坏 artifact；
- Timemap/Timegate 只有 GET；POST 只能通过真实 POST request identity 命中；
- raw URL parser 对所有保留字符只解析一次，不改变 exact query identity；
- Unicode canonical/legacy URL rows 会聚合其 capture 历史，且不会把 ASCII reserved escape 错误解码；
- capture persistence 在没有 replay row 时仍能完成严格 settlement 和重启后验证；
- multipart capture/replay normalization 产生稳定 hash，PostUrl/RequestBody 同步迁移可重复执行，POST
  hash 候选还会通过真实 bytes 校验；
- API 普通时间均为整数秒，数据库仍是 timezone-aware datetime。

### 16.2 浏览器回放

- archived inline/classic/module JavaScript 的支持范围有明确 fixture；
- HTML attribute、CSS、fetch、XHR、GET/POST form、beacon、dynamic property、worker、network hint、WebRTC
  和 navigation fixture 全部只访问 archive origins；
- 外部测试 server 收到 0 请求；CSP violation 可诊断；
- 可分享 URL 永远打开 `APP_ORIGIN` wrapper，`REPLAY_ORIGIN` HTML 不能作为顶层裸页面执行；
- missing capture/artifact 产生本站错误页面或 response，不触发 live request；
- parent timestamp 在 HTML -> CSS -> image 和 HTML -> fetch 链路逐层正确传播；
- 页面在其他机器的 Chrome/Chromium 和 Firefox 当前支持版本可直接通过 HTTPS 打开；
- 未持久化子资源缺失被正确展示，不误报为已完整回放。

### 16.3 控制台

- URL 历史不是固定最近窗口，cursor 翻页无重复/遗漏；
- settings 修改显示准确的 active/pending/apply mode，spawn worker 和 restart 行为与文案一致；
- generated/domain/package/knowledge 文件可查看，允许的文件可人工 CAS 保存；
- LLM job 可恢复，diff/trial 可见，未经人工 Apply 不改变生产文件；
- 五类 Review queue 可用，Topic Relevance 继续影响现有主题链路，其他标签 append-only；
- table stats 不对 PostgreSQL 大表自动做精确 count；
- 七个页面均可直接链接、刷新、前进/后退，desktop/mobile 无布局重叠；
- 前端 build、unit tests、API contract tests 和 Playwright E2E 全部通过。

## 17. 风险与已接受取舍

| Risk | 处理/接受方式 |
| --- | --- |
| 单 URL capture 历史很大时 `O(k)` 变慢 | 记录 candidate count/latency；当前明确接受，不自动加索引 |
| 反向代理规范化 raw path | 部署配置和端到端 `%2F`、`//` 测试作为发布门 |
| 双 origin 被错误合并或裸 payload 被顶层打开 | 启动时校验 origin 不同，wrapper/Fetch Metadata/CSP/sandbox 联合强制，失败即拒绝启动严格回放 |
| 旧 Unicode URL 与浏览器 wire form 不同 | 有界 A/U-label 和非 ASCII UTF-8 等价 lookup，聚合现有 url_id，不做全表扫描 |
| 注入 runtime 不可能可靠 monkey-patch 每个浏览器 surface | 静态重写在前、runtime 补动态、CSP fail-closed，并以真实 network trace 验收 |
| 现有 capture 未保存子资源 | 本地失败并显示诊断；本阶段不改变捕获范围 |
| 固定 multipart boundary 发生 payload collision | 用户已接受；固定测试并禁止无迁移更改 boundary |
| 删除派生表后旧版本不能直接运行 | 单实例停机迁移；回退需要离线重建，不双写 |
| API 时间从 ISO 改整数造成前端断裂 | 后端和新 routed frontend 同一阶段升级，不保留长期双格式 |
| LLM 或人工编辑覆盖并发变化 | base SHA-256 CAS、atomic replace、一次性 apply |
| no-auth 加上可执行归档 JS | 仅部署在用户认可的可信环境；不在本阶段假装已有安全隔离 |

## 18. 完成定义

本任务不是“做出几个新 panel”，而是让自用控制台覆盖日常完整闭环：查看运行状态 -> 找到 URL 和历史 ->
严格离线回放 -> 调整项目参数 -> 检查并修改脚本/知识 -> 运行 LLM draft/trial/apply -> 查看数据规模 ->
完成需要人工判断的标签 -> 回到抓取结果验证。

只有当这些流程都有实际前端、实际后端契约、真实持久化消费者和端到端测试，并且 replay index 已彻底
删除、schema 未增加替代索引、浏览器外部请求计数为零时，才算完成本文的执行方案。
