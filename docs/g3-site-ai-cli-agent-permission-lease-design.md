# G3 - site-ai CLI Agent 设计(精简版)

最后更新:2026-06-06

本文件取代 2026-06-05 旧版。旧版中以下设计**已废弃**(理由见对应小节):
MCP 控制面、per-run Postgres role + scratch schema、外层容器/bubblewrap 沙箱(改为可选)、
表 `SET SCHEMA` as-is promote、agent 自写 migration 文件、独立的"表写权限租约"。
(**保留** CLI session 并用 resume —— 见 §4.2。)

---

## 1. 目标与边界

把 `site_ai` 的 LLM 调用从"直接请求模型 API"改成"调用本机 CLI agent"(默认 Codex CLI,可选 Claude Code)。
WebArchiver 不再负责 provider token / base URL / Responses tool loop;交给本机 CLI 配置。

硬规则(唯一的程序硬控制点):

> agent 可以自由探索和修改,但只能在程序授予的 **draft 文件夹** 内写;
> 程序只负责:**重启时授予文件夹写权限**、以及最终 **approve / discard** 文件与表的修改。
> 其它一切(agent 在授权范围内怎么改)都任由 agent 自由发挥。

满足:
1. 初始 agent 只读探索,不能写任何文件夹。
2. agent 选择已有脚本文件夹 / 新文件夹 / 不写。
3. 选定后程序重启 agent,只给对应 draft 文件夹写权限。
4. agent 可读所有表,可建临时表实验,**不能写/改现有表**。
5. agent 中途可请求切换文件夹;硬权限切换由程序杀停并重启完成。
6. 文件与表修改都必须经过**人工审查**;通过才落地,不通过则回撤。
7. 授权范围内 agent 自由发挥,程序不逐条代理文件或表操作。

## 2. 核心原则:agent 提案,程序落地

agent 的输出永远只是**请求 / 草案**,从不直接改生产。真正改生产的动作 100% 由程序在人审后执行。
这条原则与权限是否用 MCP、是否结构化输出**无关** —— 安全来自下面两道硬边界:

- **OS 沙箱**:agent 只能写它的 draft 目录(codex `--sandbox` 启动时锁定)。
- **DB 角色**:agent 的连接只能 `SELECT` + 建临时表,写不了任何现有表(Postgres 权限强制)。

## 3. 不交给 agent 直接落地的(始终程序执行)

- 写生产脚本目录、写生产业务表、执行生产 DDL/migration;
- **设置/更新 `apex_domains.route_script_id`(路由编号)—— 硬程序控制:仅程序在审批落地时设(`governance.approve_candidate_package`),agent 永不触碰;运行期 dispatch 据它选脚本(`routing.route_script_id_for_apex`)**;
- approve / freeze / rewrite / promote package;
- 删除生产 artifact / capture / URL / package / script;
- template-tree 归纳、render/extract、g5 anti-bot、routing、capture pipeline、diff/trial/render-assert 闸门。

agent 可以产候选文件、候选 spec、测试数据、change plan 和解释;落地由程序执行。

## 4. LLM 执行层(CLI)

### 4.1 默认 codex,本机配置可覆盖

默认用本机 `~/.codex/config.toml`(model / provider / token 全由它决定)。需要覆盖时显式传 flag/env:
`-m/--model`、`-p/--profile`、`-c key=value`(见 §14)。Claude Code 作为后续薄适配,非 v1 重点。

已验证可用 flag(codex-cli 0.137.0):
`codex exec [PROMPT|-]`、`--cd <dir>`、`--sandbox read-only|workspace-write`、`--add-dir <dir>`、
`--output-schema <FILE>`、`-o/--output-last-message <FILE>`、`--json`、`-c/-m/-p`。
`--ephemeral` 可用,但本设计不用,因为需要保留 session 并 resume。

### 4.2 保留 session,重启用 resume

保留 CLI 会话:codex 用 `codex exec resume <session_id>`,claude 用 `claude --resume <session_id>`。
权限变更仍需重启进程(沙箱/cwd 启动时锁定),但用 resume **保留 agent 的探索上下文**,不必每次从零开始。
程序持久化 session id(§11),并在 resume 的 prompt 里附一条紧凑的"新可写范围 + 当前 lease"说明(handoff 退化为补充)。不使用 `--ephemeral`。

实现把 `--cd`/`--sandbox` 放在 `resume` 前作为 top-level exec 选项;如果 resume 回合没有产出控制信封,
程序用同一 `cwd`/sandbox fresh 重试一次,等价于"提权重启 fresh + handoff"。

### 4.3 结构化输出 = 唯一控制信道(不用 MCP)

agent 的每个回合以 `--output-schema` 强制的 **JSON 控制信封**(§8)结束 —— 这是 schema 校验的结构化数据,
**不是自由文本**,结构化程度与 MCP tool-call 等同。程序读信封 → 语义校验 → 执行硬动作 → 重启下一回合。

为什么不用 MCP:权限授予永远由程序做,信封只是"请求";MCP tool 也只是"请求",在权限安全上**不提供任何额外保障**。
而每个硬转换本来就是重启边界,所以"回合末一个结构化决定"天然契合,无需常驻 server。
(MCP 唯一略优处是"会话内协商被拒不重启",但本设计变更即重启,用不上。)

### 4.4 只读证据信道(与控制信道分离)

agent 探索所需的只读证据(apex URL/capture/artifact 计数、capture 摘要、template 归纳等)由程序**预算成文件**
放进 `input/evidence.json`,或允许 agent 在沙箱内跑只读命令 / 直连只读 DB(§6)。**只读,无权限含义**,
将来若需更灵活可加一个只读 MCP,不动安全模型。

## 5. 文件边界:repo 外 draft

codex 的 `workspace-write` 会把可写根扩到所在 git 仓库根。要把写限制在**单个文件夹**,draft 必须放在 **repo 外**;
程序在生产入口用 `repo_root` 校验 run root,如果 `WEBARCHIVER_SITE_AI_RUN_ROOT` 指到 repo 内则 fail closed:

```text
只读阶段:  codex exec --cd <repo>            --sandbox read-only
授权之后:  codex exec --cd <draft 目录>       --sandbox workspace-write      # 仅 draft 可写,全 repo 仍可读
```

```text
host repo                                          只读
<repo-parent>/.webarchiver-site-ai/runs/<run>/drafts/<folder_key>/  唯一可写
```

选已有文件夹时不直接写原目录,而是复制/overlay 到 draft:

```text
scripts/123/                                        production, 只读
<repo-parent>/.webarchiver-site-ai/runs/<run>/drafts/existing-123/  draft, 可写
```

`folder_key` ∈ `new` | `existing-<script_id>` | `package-<site_package_id>` | `apex-<apex_domain_id>`。

- **approve**:draft → 校验(contracts / GeneratedSpecV1 / import / 静态)→ promote 到 `scripts/site_packages/<apex_id>/`(git commit,可回退)。
- **discard**:`rm -rf` draft。生产从未被写,无需 revert。
- **switch**:撤旧 draft + 建新 draft + 重启(§9.4)。

draft 写入路径用 `realpath` 校验,禁 symlink 逃逸;draft / review package / promote 源树中出现 symlink 直接拒绝。

## 6. DB 访问:agent 读全部 + 临时表实验

给 CLI agent 进程一个**固定复用**的低权限角色(非 per-run),整个 run 不变:

```sql
CREATE ROLE site_ai_agent LOGIN PASSWORD '...' NOSUPERUSER NOCREATEDB NOCREATEROLE;
GRANT USAGE ON SCHEMA public TO site_ai_agent;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO site_ai_agent;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO site_ai_agent;  -- 新表也可读
GRANT TEMPORARY ON DATABASE webarchiver TO site_ai_agent;                            -- 可建临时表实验
REVOKE CREATE ON SCHEMA public FROM site_ai_agent;                                   -- 不能建永久表
-- 不授 INSERT/UPDATE/DELETE;非 owner、非 superuser → 碰不了现有表
```

| 要求 | 机制 | 强制者 |
|---|---|---|
| 读所有表 | `GRANT SELECT ON ALL TABLES` | Postgres |
| 不能写/改现有表 | 不授写权限 + 非 owner/superuser | Postgres(硬) |
| 能建临时表实验 | `GRANT TEMPORARY` + `CREATE TEMP TABLE` | Postgres |
| 不能建永久表污染 | `REVOKE CREATE ON SCHEMA` | Postgres |
| 程序清理临时表 | **无需手动**:连接关闭时 Postgres 自动 drop(per-session pg_temp) | Postgres |

注意:临时表是 per-session 的,多步实验要在**一个连接**里做完。需要跨连接持久才退回 per-run scratch schema(本设计默认不需要)。
硬化:`statement_timeout`、限连接数;有敏感表则从 `SELECT ON ALL` 排除。

**这是 agent 进程(设计期)的能力。** 它本身不写 DB —— 真正的业务表创建是它**写出来的脚本**在运行期做的,见 §7。

## 7. 表 / DDL:复用已有 pipeline(不引入 .py migration)

仓库**已有**完整的"脚本自建表"受限流水线,直接复用,不另造:

1. **声明而非裸 SQL**:脚本调用 `script_runtime/custom_tables.py::ensure_custom_table(name, {col: 逻辑类型})` /
   `write_custom_rows(...)`。逻辑类型只能取白名单(`text/int/float/bool/json/timestamp` → 固定 PG 类型),
   平台生成固定形状 `CREATE TABLE IF NOT EXISTS "<名>"(id BIGSERIAL PRIMARY KEY, ...)`。
   **脚本无法写裸 SQL,也无法注入任意类型文本。** GeneratedSpecV1 同时声明 `custom_tables / migration_policy /
   rollback_plan / script_tables`(`script_tables` 经 `generated_policy.py` 安全标识符校验)。
2. **两道执行授权**(`custom_tables.py::_authorize_ddl`):
   - trial sandbox 内(`current_trial_schema() ≠ None`):无条件允许 —— `db/session.py` 引擎监听器把 `search_path`
     锁在 trial schema,写 `public.*` 直接抛错。
   - 生产:需同时满足 env flag `WEBARCHIVER_SITE_AI_APPLY_SCRIPT_DDL` 且 `can_enable_real_ddl()`,否则模拟(skip)。
3. **审查门**(`script_runtime/helpers.py::can_enable_real_ddl`):
   `成功验证试跑数 ≥ 阈值` **且** `script.reviewed_at 非空`(= 人工批准盖章)。即**自动阈值 + 人工审查 + env flag** 三重。
4. **试跑沙箱与 promote/rollback**(`route_packages/service.py` + `trial_staging.py`):
   trial schema 克隆核心表 → 脚本在其中跑 → `promote_trial_run`(`ALTER SCHEMA ... RENAME`)/ `reject_trial_run`(`DROP SCHEMA CASCADE`)。
   site_ai 侧:`governance.approve_candidate_package`(promote staging records + git commit + 设 `reviewed_at` + `route_script_id`)/ `reject_candidate_package`。

**为什么不用 Django/Alembic 风格的 agent 自写 .py migration**:它会复制上面 4 套机制,并把"受限声明"退化成
"任意 Python + 任意 SQL"(`RunPython`/`op.execute`),严格更危险。**禁止 agent 自写可执行 migration。**

**可选**:若需要人类可读的 migration 工件供审查,由**程序**从受限声明 render 一份 `migration.sql`(将执行的 `CREATE TABLE` +
对应 `DROP` 回滚),程序生成、只读、可审 —— 不是 agent 写的代码。

> 结论:表这块基本已解决。agent 设计期能力 = §6 的"读全部 + 临时表";脚本运行期建表 = 本节已有受限流水线。

## 8. 控制信封 schema(`--output-schema`)

每回合最终消息强制成下面的信封(示意,实际以程序内 schema 为准):

```jsonc
{
  "type": "object",
  "additionalProperties": false,
  "required": ["phase", "action", "reason"],
  "properties": {
    "phase":  { "enum": ["select", "write"] },
    "action": { "enum": ["request_folder", "no_write", "finish", "request_switch"] },
    "folder": {                                  // action=request_folder 时
      "type": "object",
      "properties": {
        "choice": { "enum": ["existing", "new", "package", "apex"] },
        "folder_id": { "type": "integer" },
        "new_folder_name": { "type": "string" },
        "package_id": { "type": "integer" },
        "apex_domain_id": { "type": "integer" }
      }
    },
    "switch_target": { "type": "object" },        // action=request_switch 时
    "generated_spec_path": { "type": "string" },  // write 阶段:draft 内 GeneratedSpecV1 路径
    "migration_preview_path": { "type": "string" },// 可选:程序 render 的 migration.sql
    "draft_summary": { "type": "string" },
    "risks": { "type": "array", "items": { "type": "string" } },
    "reason": { "type": "string" }
  }
}
```

`GeneratedSpecV1` 本身仍由既有机制单独校验(含 repair loop)。信封只承载"转换"控制。

## 9. 运行流程

### 9.1 初始只读
1. 程序收集 compact evidence → `input/evidence.json`,建 run 目录,记 lease=requested。
2. `codex exec --cd <repo> --sandbox read-only --output-schema control.json -o output/final.json`。
3. agent 读 evidence(可只读查 DB / 建临时表实验),输出 `request_folder` 或 `no_write`。

### 9.2 授权写文件夹
1. 程序语义校验:folder 是否存在、属于当前 apex、未被别的 run 锁、配额内。**校验失败 → 不授权,带原因重启重选。**
2. 建 draft folder(已有脚本则复制/overlay)。
3. 记 active lease,重启 agent:`--cd <draft> --sandbox workspace-write`,handoff 带决定 + 可写范围 + lease 摘要。

### 9.3 agent 自由修改(active lease 内)
编辑 draft 文件、跑测试、读只读证据、建临时表实验、产 GeneratedSpec、起草 change_plan —— 程序不逐条代理,外层硬边界兜底。

### 9.4 中途切换
agent 输出 `request_switch`。程序:标记旧 lease revoked → 杀旧 agent 进程及子进程 → 按策略保留或 discard 旧 draft →
建/激活新 lease → fresh 重启(带 handoff)。**不在同进程内动态改沙箱。**

### 9.5 完成
agent 输出 `finish` + draft 内 `generated_spec_path` / `draft_summary` / `risks`。程序:
解析 → 校验 GeneratedSpecV1 / contracts / manifest → 对 draft 跑静态与 import 检查 →
在 trial schema 跑 trial(含脚本的 `ensure_custom_table` DDL)→ 生成文件 diff + (可选)render `migration.sql` + trial 报告
→ 进入 §12 人工审查。

## 10. 租约模型(单一 draft 租约)

**只有文件夹 draft 租约**(表权限不再单独成租约:agent 的 DB 访问是固定的"读 + 临时表",写不了现有表;
业务表改动是脚本经 §7 受限流水线落地)。

```text
requested → active → finished → approved
                         \-> discarded
active → revoked        # 切换/撤回
```

字段(精简):`lease_id, run_id, agent_provider, apex_domain_id, apex_hostname, folder_key, draft_root, state, created_at, revoked_at`。
`active` 同时仅一个;切换前旧 lease 必须先 revoked/finished。

## 11. 数据目录与 session 命名

```text
<repo-parent>/.webarchiver-site-ai/runs/<run_id>/
  input/    evidence.json  prompt.md  control_schema.json
  sessions/ codex_session.json   claude_session.json     # 持久化 session id,供 resume
  drafts/<folder_key>/    files...
  output/   final.json  events.jsonl  decision.json  migration_preview.sql(可选)
  audit/    leases.jsonl  supervisor_events.jsonl
```

- **session 保留**:程序把 codex/claude 返回的 session id 存进 `sessions/`,重启用 resume(§4.2);`~/.codex/sessions` 正常落盘(不 `--ephemeral`)。run 目录仍是程序侧真源(lease/draft/审计)。
- **命名**:`wa-siteai-<apex-slug>-<stage>-<yyyymmddThhmmssZ>-<run8>`,作为 **run 目录名 + prompt 首行 label**
  (codex 无 `--name`,会话主键用它返回的 session id;claude 可 `--name` / `--session-id`)。例:`wa-siteai-example-com-select-20260606T120000Z-a1b2c3d4`。

## 12. 人工审查门(强制)

**任何修改在人审通过前都不落地;不通过则回撤。** 审查者看:脚本代码 diff + (可选)`migration.sql` + trial 报告。

- **通过**:程序执行 —— review package promote 到正式 `scripts/site_packages/<apex_id>/` 后 git commit;表走既有 `approve_candidate_package` /
  trial promote / `enable-ddl`(满足 `reviewed_at` + 阈值 + env flag 后真 DDL)。
- **不通过**:`rm` draft + 清 staging records + drop trial schema。生产从未被写,回撤是 no-op。

### 12.1 上线生命周期(两道人审,一次定稿,**非循环**)

LLM 改完后是一条**线性**流程:

1. **LLM 产出修改**(draft 内:脚本 + 可选 migration)。
2. **人工审核 #1**:审 code diff + rendered `migration.sql` + trial 证据 → approve → 脚本成为该 apex 暂定正式脚本,`route_script_id` 指向它,DDL enable。
3. **真实自然调度 10 次**:脚本在生产管线被正常调度抓取 10 次,**不人工干预**。
4. **LLM 审核**:`run_due_production_review` 用这 10 次真实结果的 compact evidence 给出判断。
5. **人工审核 #2**:approve → **正式完成(`finalized` 终态)**。
6. **此后不再自动审核**(失败/重写仍可人工手动触发,正常路径到此结束)。

实现:**移除** `PRODUCTION_REVIEW_MILESTONES` 的循环机制,改为**单次 @10 真实抓取的定稿门 + `finalized` 终态**。

## 13. 安全约束

1. CLI agent 及其子进程共用同一沙箱;draft 是唯一 rw 路径,`realpath` 防 symlink 逃逸。
2. agent DB 角色只读 + 临时表(§6);生产表写不动。
3. 生产 DDL 由程序在 trial → `reviewed_at` 门后执行(§7),agent 从不直接执行。
4. 切换租约必须杀旧 agent 进程及子进程。
5. 不给 agent docker socket / 宿主 `/` / SSH key / 云凭据写权限 / sudo。
6. 最终 promote 前必须:diff + schema validate + trial + render/assert。
7. 外层 OS 沙箱(容器/bubblewrap)**v1 不启用**(信任本机):codex 自带沙箱已限"写";外层仅用于额外限"读"(host secrets),
   而本机本就以 danger-full-access 跑 codex,读限制不在 v1 威胁模型内。需要时作为后续加固项。

## 14. 配置项

```text
WEBARCHIVER_LLM_BACKEND=cli
WEBARCHIVER_LLM_CLI_PROVIDER=codex            # 后续可 claude
WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS=120
WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER=none     # v1 默认 none(信任);可选 container/bubblewrap
WEBARCHIVER_SITE_AI_RUN_ROOT=                 # 默认 <repo-parent>/.webarchiver-site-ai/runs;显式值必须在 repo 外
WEBARCHIVER_SITE_AI_AGENT_MAX_SWITCHES=3
WEBARCHIVER_SITE_AI_AGENT_MAX_DRAFT_BYTES=10485760
WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL=      # site_ai_agent 低权限连接;未设时 CLI 子进程拿 fail-closed DSN
WEBARCHIVER_SITE_AI_APPLY_SCRIPT_DDL=         # 既有:生产 DDL 二次开关(默认空=不真跑)

# provider 覆盖(默认全空 = 用本机 codex 配置)
WEBARCHIVER_CODEX_PROFILE=
WEBARCHIVER_CODEX_MODEL=
WEBARCHIVER_CODEX_CONFIG_OVERRIDES_JSON=
```

## 15. fail-closed 行为

| 故障 | 结果 |
|---|---|
| 信封畸形 / 缺字段 | 解析失败 → 当作无决定,**不授权** |
| 本地 provider 未强制 schema | 程序自行 parse+validate → 不合法即拒 |
| agent 幻觉请求越权 folder | 语义校验拒绝 |
| agent 试图写 draft 外 / 现有表 | 沙箱 / DB 角色直接拦截(与输出无关) |
| 进程残留 | supervisor 杀净 |

## 16. 实现阶段

顺序:**先**融合两套系统、重构生命周期,**再**上 CLI agent。大幅重构,不为兼容留垃圾。

**实现状态(2026-06-06)**:P1–P8 已实现。`WEBARCHIVER_LLM_BACKEND=cli` 时,site-ai 自动生成与 rewrite 走 supervisor 驱动的本机 agent,production review 走 `ai/cli_provider.CliProvider`。agent 生成的 spec、临时脚本和 review package 先留在 repo 外 draft;生产入口和 supervisor 都会拒绝 repo 内 run root,`generated_spec_path` / 生成脚本输出 / review package root 都必须解析在 draft 内,且 draft / review package / promote 源树禁止 symlink。staging 创建只记录 git baseline,不提交;人工 approve 时程序才 promote 到 `scripts/site_packages/<apex_id>/`、提交快照并设置 `route_script_id`;reject 只清 staging、drop trial schema 与删除 repo 外 review 文件。CLI 子进程强制使用 `WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL` 作为 `WEBARCHIVER_DATABASE_URL`,未配置时注入不可用 DSN 以 fail closed,不继承主库 URL。CLI 进程用独立 process group 启动,结束/超时都会清理进程组。staging 执行接入 `RoutePackageTrialStaging` 的 trial schema context,用于脚本运行期 DDL/临时写隔离;平台 record_view 仍作为 review staging rows 存储并在人审通过时 promote。

- **P1 trial/promote 融合**(§20)— ✅ 已实现:删除 `DomainRoutePackage`/`RoutePackageTrialRun`/registry/repository/service/routes_route_packages + 调度分支;统一 dispatch 到 `apex.route_script_id`;schema 由 `Base.metadata.create_all` 自动收敛。
- **P2 上线生命周期**(§12.1)— ✅ 已实现:移除 `PRODUCTION_REVIEW_MILESTONES` 循环,改 `PRODUCTION_FINALIZE_THRESHOLD=10` 单次定稿 + `finalized` 终态 + 人审 `finalize` 决定。
- **P3 CLI provider**(`ai/cli_provider`)— ✅ 已实现:`codex exec` + `--output-schema` + GeneratedSpecV1 校验/repair;`ai/spec_result` 共享装配;`ai/provider_factory`(`WEBARCHIVER_LLM_BACKEND=cli`)接入 production_review;完整生成/rewrite workflow 走 supervisor CLI agent。
- **P4 run supervisor + session**(`site_ai/agent_run`, `agent_supervisor`)— ✅ 已实现:run 目录、session/lease audit 持久化 + resume、紧凑 handoff、`drive_agent_session` 驱动;supervisor 启动会从 run 目录读回 session 与 active/finished lease。
- **P5 文件租约**(`site_ai/agent_lease`, `agent_supervisor`, `agent_targets`, `agent_codex`)— ✅ 已实现:只读启动 → 控制信封选 target(`new`/`existing`/`package`/`apex`) → DB fail-closed 校验 → repo 外 draft(realpath + symlink 拒绝)→ 跨 run folder lock → draft 字节配额 → resume 授权写 → discard/switch;lease 状态机。
- **P6 DB 角色**(`site_ai/agent_db_role`, `ai/cli_runtime`)— ✅ 已实现:`site_ai_agent` grants + CLI 子进程低权限 DB env;未配置低权限 URL 时 fail closed,不继承主库 URL。
- **P7 表接线**:✅ 已实现:复用 `ensure_custom_table` / `can_enable_real_ddl`;staging 脚本执行包在 `RoutePackageTrialStaging.execution_context`,trial 内 DDL 走 trial schema,生产 DDL 仍需 `reviewed_at` + 试跑阈值 + env flag。
- **P8 审查与落地**:✅ 已实现:agent draft/review package → staging trial/review → approve 时 promote 到正式 package path + git snapshot + staging records promote + `route_script_id`;reject 清 staging、drop trial schema、删除 repo 外 review package。

## 17. 测试矩阵

| 测试 | 期望 |
|---|---|
| 初始 agent 写 repo / draft | 失败 |
| 授权后写当前 draft | 成功 |
| 授权后写其他 folder / symlink 逃逸 | 失败 |
| agent 角色 SELECT 现有表 | 成功 |
| agent 角色 INSERT/UPDATE/DDL 现有表 | 失败(权限) |
| agent 角色建临时表、连接关闭后 | 成功;临时表自动消失 |
| 信封畸形 / 越权请求 | 不授权 / 拒绝 |
| switch 后旧 draft 写入 | 失败 |
| discard 文件 / 拒绝表 | 生产无变化 / staging 清空 |
| 生产 DDL 未过 `reviewed_at` 门 | skip(模拟) |
| approve 前 schema 不合法 / trial 失败 | 阻止 promote 或进入 review |
| agent 试图设/改 `route_script_id` | 不可能(无此能力/接口);仅程序审批时设 |
| 暂定脚本完成 10 次真实抓取 | 触发 LLM 审核 + 人审 #2 → `finalized`,之后不再自动审核 |

## 18. 与已有实现的对接点(关键文件)

| 关注 | 文件 |
|---|---|
| 本机配置解析(model/base_url/key) | `ai/codex_config.py` |
| 现 LLM tool-loop / 结构化输出(待 CLI 替换) | `ai/providers/claude.py`、`ai/generated_spec.py`、`ai/prompts.py` |
| 只读证据工具(可预算成 evidence) | `site_ai/tools.py` |
| 文件落地 | `site_ai/site_packages.py::materialize_site_package/promote_site_package_files` |
| 自定义表受限 DDL | `script_runtime/custom_tables.py` |
| trial 沙箱 / promote / drop | `route_packages/trial_staging.py`、`route_packages/service.py` |
| DDL 引擎边界(锁 public 写) | `db/session.py` |
| DDL 审查门 | `script_runtime/helpers.py::can_enable_real_ddl`、`api/routes_scripts.py` enable-ddl |
| package 审查 / 落地 | `site_ai/governance.py`(approve/reject/promote staging records) |
| 模式枚举 | `db/enums.py::DdlMode / ScriptStatus` |

## 19. 决策汇总

采用:

```text
CLI agent(默认 codex,本机配置;codex/claude 均保留 session,重启用 resume)
+ codex 自带沙箱(写边界,repo 外 draft)
+ site_ai_agent 只读角色 + 临时表(agent 设计期 DB 能力)
+ 复用已有自定义表 DDL 流水线(ensure_custom_table + trial schema + reviewed_at 门)
+ 结构化输出控制信封(替代 MCP 控制面)
+ 强制人工审查门 + 上线两道人审(改完→人审#1→10 次真实抓取→LLM 审核→人审#2→finalized,**非循环**)
+ route_script_id 仅程序在审批时设置(硬控制),agent 永不触碰
+ trial/promote 融合为单一 package/trial 路径
```

不采用:

```text
直接 API provider tool loop
MCP 控制面 / MCP 代理写操作
per-run Postgres role + scratch schema
外层容器/bubblewrap 沙箱(v1)
表 SET SCHEMA as-is promote
agent 自写 .py / 裸 SQL migration
独立的"表写权限租约"
prompt-only 权限约束
```

## 20. trial/promote 融合(历史背景,已完成)

旧实现曾有**两套并行 trial/promote**,操作同一件事(某 apex 的生成爬虫)的不同侧面:

| | `DomainRoutePackage` + `RoutePackageTrialRun` | `SiteAiPackage` + `SiteAiTrialRun` |
|---|---|---|
| 键 | `folder_id` | `script_id`(= folder_id,见 `script_identity.py`) |
| trial | 克隆核心表的 trial schema 沙箱 | staging records |
| promote | `ALTER SCHEMA RENAME` | promote staging records + git commit + 设 `route_script_id` |
| 额外 | status draft/validated/trial/active/disabled | status staging/candidate/approved/frozen/autonomous;git 快照;**生产复审 milestone**;LLM 重写 |

**已完成融合**:当前保留**一个 package 模型 + 一个 trial-run 模型**,一条 trial→promote/reject 路径:
- trial 期:在 trial schema 沙箱里跑(保留 `db/session.py` 引擎边界 + `ensure_custom_table`),记录写 staging。
- promote(人审通过):一次完成 schema 改名 + staging records promote + git commit + **设 `route_script_id`** + apex active。
- reject:drop trial schema + 清 staging records。
- package 上保留生产复审字段(§12.1)与 git 快照、change_plan、rewrite。
- 统一 status 词表(staging→candidate→approved / finalized / frozen / refused / autonomous)。

## 21. 其它未决

无。
