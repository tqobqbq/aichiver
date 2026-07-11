# G3 渲染统一与类型化路由设计

最后更新：2026-06-03
状态：Part A 已实现并全量单测通过；Part B 已按本文方案实现（用户修订：`N.py` 也进 git）

本文记录"render 整体重构"这一阶段讨论的全部修改：已完成的 capture/render 统一（Part A），以及在其上确定的"类型化路由 + 不可变追加脚本 + 溯源、去除一切 hash/不可变强制"的方案（Part B）。

---

## 1. 背景

重构前 render 有三条互不相干的代码路径，由分散的 if/else 选择：

- 按 capture 回放：`render_capture(capture_kind, capture_id)` → `module.render_capture(capture_kind, capture_id)` → `build_render_context`（读 artifact 字节）；仅旧 GET 脚本回退到 `module.render_view(capture_id)`。
- 按 URL 的 site-AI：`render_site_ai_url(url)` → 包内 `render.py` 的 `render_url`（查 `SiteAiRecordView`）。
- 通用：`render_records(record_dicts)`（纯 HTML，无 DB），仅审查预览用。

且 capture 是多态的（脚本 `capture_url`），render 不是；`api/runtime._render_preview` 同时调"包内 render"和"render_records"两套后端——这是最纠结的"结"。capture 本身也是一个大而全的 `capture_url`（fetch+save+discover+record 揉在一起）。

## 2. 目标

> capture 与 render 都变成"解析谁负责这个 URL → 调它的方法"，跑在同一个多态接口上。无脚本 URL 用默认（baseline）实现；有脚本站点是 apex 文件夹下、**按 URL 类型分文件**的脚本集合，由 `router.py` 同时为 capture 和 render 做类型级路由。每条 capture 记录"哪段代码把 raw HTML 变成了 artifact"。不引入运行时 hash 校验——运行内容靠 `router.py`（git 管理、可审查）决定，类型脚本 `N.py` 也进入 git 作为可审查代码，数据产出靠 capture 上的脚本号溯源。（后注：codec v4 已把不可变性强制到 promote 时——拒绝覆盖已存在编号产物，`package_promotion.py`；运行时仍无 hash 校验。）

---

## 3. Part A — capture/render 统一多态接口（已实现）

分 9 个阶段落地，每阶段后全量单测保持绿色。关键改动：

| 阶段 | 改动 | 关键文件 |
|---|---|---|
| 1 | `capture_url` 拆成可覆盖的 `fetch()` → `save_data()` → `discover_urls()`；新增 `SaveResult` 数据类；`capture_url` 变为编排器，返回 dict 逐字节不变 | `scripts/system/baseline_script_base.py` |
| 2 | 新增 `BaselineCrawlerScript.render(url)`：无脚本默认 = 最近 capture → `build_render_context` → `RenderResult` | 同上 |
| 3 | 新增 `SiteScript(BaselineCrawlerScript)`（`scripts/system/site_script_base.py`）：覆盖 `save_data`/`render`，render 走 `records_for_url` + `records.render_records`；模板基类改为 `SiteScript`，导出 `render`/`render_url`/`get_record_by_url`/`render_record` | `site_script_base.py`、`script_runtime/templates.py`、`site_ai/records.py` |
| 4 | 平台 `ScriptExecutionService.render(db, url=)` 派发器：approved 包 → 包内 render；否则 → baseline render。`render_site_ai_url` 收敛为内部复用同一 helper | `application/script_execution.py` |
| 5 | 解开 `_render_preview` 的"双后端结"：`records.render_records` 定为唯一 record→HTML 函数，生成的 `render.py` 委托给它（**保留** `render_records`，未删） | `api/runtime.py`、`site_ai/site_packages.py`、`site_ai/records.py` |
| 6 | 物化时把 manifest `entrypoints.render` 指向 `SiteScript` 抽取脚本（新包）；旧包仍加载各自 `render.py`（运行时兼容，无磁盘迁移） | `site_ai/site_packages.py`、`site_ai/package_runtime.py` |
| 7 | `ScriptContext` 受门控的自建表 DDL：`ensure_custom_table`/`write_custom_rows`（postgres 方言守卫 + trial 沙箱授权 / 生产 `can_enable_real_ddl`+env 门） | `script_runtime/custom_tables.py`（新）、`script_runtime/context.py`、`db/session.py` |
| 8 | `save_data` 的 `custom_table` / `artifact_only` 存储策略；平台 `_store_site_ai_result` 对自存储类型跳过 `SiteAiRecordView`，仍做 render-assert | `site_script_base.py`、`application/script_execution.py` |
| 9 | 清理（无 shim 可删，render 契约名仍被 7 个模块使用，属载荷） | — |

Part A 偏离计划的两处（已在实现时说明）：① `render_records` 保留为唯一 record→HTML 函数（计划文字自相矛盾，"删"被否决）；② `apply_schema` 不强行执行 DDL（它没有列定义，建不了表），DDL 执行落在 `ensure_custom_table`。

**Part A 当时留下的两个点已被 Part B 改写**：git-tag/tree-hash 的 approved guard（`runtime_guard.assert_approved_package_runtime` + `gitops.approved_package_runtime_status`）已删除，固定 `entrypoints.render` 渲染入口已改为 `router.py → N.py` 分发。

---

## 4. Part B — 类型化路由 + 不可变追加脚本 + 溯源（已实现）

### 4.1 包结构：文件夹编号化

```
site_packages/<apex_domain_id>/        # 文件夹用编号命名，编号 = apex_domain_id
  router.py        # 可变、git 管理：URL 类型 → 当前文件编号；capture 与 render 都经它
  0.py 1.py 2.py … # 每个对应一种 URL 类型；编号命名；追加式（仅约定，无强制）
  contracts/…  manifest.json  notes/…   # 仍 git 管理（审查、历史）
```

- 文件夹名 = `apex_domain_id`（数字、稳定、唯一），直接充当溯源编码里的"文件夹编号"。取代现有的 apex-命名作为目录名（`safe_apex_folder` 仍保留在 `package_paths.py`，仅用于 manifest 里的 hostname 清洗，不再决定目录名）。
- `N.py`（`0.py`/`1.py`/…）每个承载一种 URL 类型的 `fetch()`/`render()`/`save_data()`/抽取/模板；是 `SiteScript` 子类，只覆盖该类型特有的部分，公共逻辑继承自 `SiteScript`。
- `N.py` 知道自己的 `(文件夹编号, 文件编号)`：文件夹编号 = 数字父目录名，文件编号 = 文件名 `N`（可由 `__file__` 推出，类似现有 `package_dir`）。

### 4.2 router.py：capture 与 render 都按类型路由

- `router.py` 持有"URL 类型 → 当前批准的文件编号"映射，并暴露 `route_url(url) -> N.py 路径`。
- **capture**：`url → router → N.py → N.capture_url`（现已如此，经 `_route_site_ai_package_script`）。
- **render**（新）：`url → router → N.py → N.render_url`。即 `package_runtime` 不再加载固定 `entrypoints["render"]`，而是经 `router.route_url(url)` 找到类型文件再调其 `render_url`/`get_record_by_url`。这补上当前 capture/render 的不对称（Part A 的"固定 render 入口"被取代）。
- `router.py` 可变 + git 管理：它是**唯一可变治理面**。改路由（升级/回滚）= 改 `router.py` 并 commit；它的内容是审查对象。

### 4.3 不可变追加脚本（写作时为纯约定；后被 v4 部分强制）

- 改某类型逻辑的方式 = **追加新文件**（如 `5.py`）并在 `router.py` 把该类型指过去；**绝不就地修改**已有 `N.py`。
- 写作时的决定：**不引入任何 hash、不引入任何保证不可变的机制**。**2026-06-21 起已被 codec v4 §1.1 部分取代**：promote 遇到已存在的编号产物会**拒绝覆盖**（`site_ai/package_promotion.py:169-171`），materialize 有 N.py↔N.codec.html 双射门；仍然成立的部分是——运行时不做已部署代码的 hash 校验。
- `N.py` **进 git**：追加序列本身是历史，git diff/commit 负责审查可见性；但仍不引入 hash 或不可变强制，追加不可改只靠约定。

### 4.4 capture 溯源字段：`65536 * 文件夹编号 + 文件编号`

- **复用现有字段**，不新增列：`GetCapture.artifact_processor_script_id` 与 `PostCapture.artifact_processor_script_id`（`db/model_captures.py`）。今天它存 DB `script_id`；改为存 `65536*文件夹编号 + 文件编号`。
- 编码：`value = 65536*folder + file`；解码 `folder = value // 65536`、`file = value % 65536`。`file < 65536`。`value = 0` 保留给"无脚本/原始 capture"。
- 由处理该 URL 的 `N.py` 在 `save_data` 时写入（它从 `__file__` 自知 folder/file）。
- **字段类型迁移**：现为 32 位 `Integer`，`65536*folder` 在 `folder > ~32767` 时溢出；10⁹ apex 目标下需改 **`BigInteger`**。
- 含义：每个 artifact 永久记录"raw HTML 经哪段不可变代码处理而来"，作为数据溯源。

### 4.5 治理模型：删除 git-tag / hash guard

- **删除** `runtime_guard.assert_approved_package_runtime` 的全部调用（生产执行、生产渲染、`render_site_ai_url`），并退役 `gitops.approved_package_runtime_status`（tree-hash 比对）。**运行时不再做任何 hash 校验**。
- "跑的代码 == 审查过的代码"的保证改为：① `router.py`（git、被审查）决定跑哪个 `N.py`；② `N.py` 进 git 且按约定不可变；③ capture 的脚本号记录实际产出数据的文件。三者合起来取代原 guard 的职责，且消除"追加文件改变整树 hash → 误冻结"的问题（因为根本不再 hash）。
- 审批（candidate → approved）仍保留为 DB 状态 + 对 `router.py` / 当前 `N.py` 的 git commit（历史/审查），但**不再是运行时门禁**、不再打 tree-hash 校验的 approved tag。回滚 = 改 `router.py` 指回旧文件编号。

### 4.6 git 管理边界

| 进 git（可审查、可 diff） | 不通过机制强制 |
|---|---|
| `router.py`、`0.py 1.py 2.py …` 类型脚本、`contracts/`、`manifest.json`、`notes/`、`reviews/` | `N.py` 追加不可改约定、运行时 hash 校验、不可变文件锁 |

### 4.7 删除 `render_record`

- 平台无任何调用方（仅 `package_runtime` 的包装 + 一个测试用到；所有平台渲染走 `render_url`）。
- 连带删除只服务于它的死代码：`SiteScript._query_key`、`records.records_for_record_key`（均为 Part A Stage 3 为它新增）。

---

## 5. 本阶段决策记录（逐点）

1. **render 经 `router.py` 分发**，与 capture 对称（取代 Part A 的固定 `entrypoints.render`）。
2. **Site-AI 文件夹用编号命名**，编号 = `apex_domain_id`。
3. **`router.py` 可变 + git 管理**，作为唯一可变治理面与路由指针落点。
4. **类型脚本 `0.py/1.py/…` 编号命名**，每个一种 URL 类型，含该类型的 `fetch()/render()/save`。
5. **追加式演进**：改逻辑 = 追加新文件 + 改 router 指向；不就地修改。
6. **完全不要 hash、不要任何不可变强制机制**；不可变是约定，`N.py` 进 git。
7. **删除 git-tag / tree-hash approved guard**（运行时不再校验）。
8. **capture 记录脚本号** `artifact_processor_script_id = 65536*文件夹+文件`，字段升为 `BigInteger`。
9. **删除 `render_record`** 及其死代码。

---

## 6. 利弊

**利**
- 强溯源：每个 artifact 永久钉住产出它的具体文件（folder+file 整数），可复现、无歧义。
- 无运行时漂移之忧也无 hash 成本：不再比对整树，消除"追加候选文件→误冻结已上线包"的问题。
- capture/render 对称，按类型分发，分模板渲染天然成立。
- 追加式 = 内建历史/回滚（回滚 = 改 router 指回旧编号）。
- 类型文件小而专，LLM 易生成/审查/逐类型修复，单类型出错只追加一个文件。
- 治理面收敛到 `router.py`（+ contract/notes），审查对象更小、可 git diff。

**弊 / 风险**
- 运行时不做 hash 兜底：promote 层已拒绝覆盖编号产物（v4），但若有人绕过治理就地改了 `0.py`，旧 capture 的脚本号会指向"内容已变"的文件 → 溯源失真。`N.py` 进 git 可让改动可审查、可追责，但不作为运行时兜底。
- 失去 git-tag 运行时保护：生产不再校验"跑的=审查的"，完全依赖 `router.py` 审查 + 约定。
- 文件增殖：每次迭代追加文件，文件夹增长（代码体积相对 artifact 可忽略，但需 router 的"当前文件"指针，可能需要对从未批准的实验文件做清理策略）。
- 字段迁移与编码限制：`artifact_processor_script_id` 改 `BigInteger`；`file < 65536`；打包整数不可读，需解码。
- 编号命名不可读：`0.py/1.py` 单看不知其义，审查依赖 contract 路由名 + 脚本号溯源。
- "某类型的代码"成了一个序列而非单文件：不能就地热修，必须追加 + 改 router；工具/UI 需始终展示"该类型的当前文件"。

---

## 7. 实施阶段（TDD，建立在 Part A 之上）

1. **文件夹编号化**：`site_package_dir` 用 `apex_domain_id` 命名；物化与加载、`package_dir_from_script_path` 适配；迁移已有 apex-命名包或仅对新包生效。
2. **render 经 router 分发**：`package_runtime` 渲染解析改为 `router.route_url(url) → N.py → render_url`；`ScriptExecutionService.render` 随之调整；删除对固定 `entrypoints.render` 的依赖。
3. **类型脚本各异 + 追加式**：生成器产出各不相同的 `N.py`（每个 `SiteScript` 子类、只覆盖该类型）；`router.py` 持路由表；`N.py` 进 git。
4. **删除 hash/approved guard**：移除 `assert_approved_package_runtime` 调用与 `gitops` 的 tree-hash 函数；审批改为 DB 状态 + `router.py` git commit（非运行时门禁）。
5. **溯源字段**：`artifact_processor_script_id` 改 `BigInteger`；`save_data` 写 `65536*folder+file`；`N.py` 从 `__file__` 自知编号。
6. **删除 `render_record`**：移除 `package_runtime.render_record`、`SiteScript.render_record`/`_query_key`、`records.records_for_record_key` 及测试。

每阶段后跑 `python3 -m pytest -q` 保持全绿；postgres-only 的 DDL 执行路径仍走 `WEBARCHIVER_TEST_POSTGRES_URL` skipif。

---

## 8. 术语表

- **DDL（Data Definition Language）**：定义/修改数据库结构的 SQL（`CREATE/ALTER/DROP TABLE`、`CREATE SCHEMA/ROLE/INDEX`），区别于 DML（`INSERT/UPDATE/DELETE/SELECT`）。本项目"门控 DDL"特指脚本自建表时的 `CREATE TABLE`，受 trial 沙箱 / 生产 `can_enable_real_ddl`+env 门控，仅 postgres 执行。
- **`apply_schema`**：每个脚本模块的入口函数，**报告**该脚本现在能否真正建自己的表（`allowed` / `pending-trials-or-review`，由 `can_enable_real_ddl` 决定）。被 API 路由 `routes_scripts.py` 与 worker `run_apply_schema` 调用；它自己不执行 DDL（执行在 `ensure_custom_table`）。
- **Git-tag approved guard**：gap-10 的运行时治理——审批时对包"受管文件"打 git tag 并存 `approved_git_tag`；运行时 `assert_approved_package_runtime` 比对"approved tag 树 hash == 当前 HEAD 树 hash 且无未提交改动"，不符即冻结。**Part B 决定删除它**（改用 router.py-in-git + 不可变约定 + 脚本号溯源）。
