# G3 - site-ai CLI Agent 设计(精简版)

最后更新:2026-06-07(gap-closure:CLI 默认 + Claude Code 对等 + 生产不变式 + 锁/审计/复审修复)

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

### 4.1 默认 CLI agent(codex 或 Claude Code),本机配置可覆盖

**CLI agent backend 是唯一后端**(mainline-3 重构后 HTTP Responses provider 与通用 generated-scripts 写入路由已删除;`WEBARCHIVER_LLM_BACKEND` 不再被读取)。
`WEBARCHIVER_LLM_CLI_PROVIDER=codex|claude` 选择 transport,**两者都已实现为对等后端**(`site_ai/agent_codex.py` 与 `site_ai/agent_claude.py`),走同一 supervisor/lease/控制信封流程。
默认用本机 `~/.codex/config.toml`(model / provider / token 全由它决定)。需要覆盖时显式传 flag/env:
`-m/--model`、`-p/--profile`、`-c key=value`(见 §14)。

已验证可用 flag:codex-cli 0.137.0 —— `codex exec [PROMPT|-]`、`--cd <dir>`、`--sandbox read-only|workspace-write`、`--add-dir <dir>`、`--output-schema <FILE>`、`-o/--output-last-message <FILE>`、`--json`、`-c/-m/-p`、`resume <id>`;
Claude Code 2.1.162 —— `claude -p`、`--output-format json`、`--json-schema <FILE>`、`--add-dir <dir>`、`--model`、`-n/--name`、`--permission-mode`、`--resume <id>`/`--session-id`。codex 用 OS `--sandbox` 锁写;claude 无该 flag,改用 cwd + `--permission-mode`(read-only→`plan`,write→`acceptEdits`)+ `--add-dir`,**draft 写边界由程序侧 per-turn symlink/字节断言 + realpath 兜底**(§13.7)。

### 4.2 保留 session,重启用 resume

保留 CLI 会话:codex 用 `codex exec resume <session_id>`,claude 用 `claude --resume <session_id>`。
权限变更仍需重启进程(沙箱/cwd 启动时锁定),但用 resume **保留 agent 的探索上下文**,不必每次从零开始。
程序持久化 session id(§11),并在 resume(write 回合)的 prompt 里**已实际附上**一条紧凑的 handoff:绝对 draft 路径(= 唯一可写范围)+ 当前 lease(folder_key/apex/state)+ 只读 evidence 路径。**切换(§9.4)时重置 session 走 fresh 重启**。不使用 `--ephemeral`。

实现把 `--cd`/`--sandbox` 放在 `resume` 前作为 top-level exec 选项;如果 resume 回合没有产出控制信封,
程序用同一 `cwd`/sandbox fresh 重试一次,等价于"提权重启 fresh + handoff"。

### 4.3 结构化输出 = 唯一**控制**信道;MCP = 证据/工具信道

agent 的每个回合以 `--output-schema` 强制的 **JSON 控制信封**(§8)结束 —— 这是 schema 校验的结构化数据,
**不是自由文本**。程序读信封 → 语义校验 → 执行硬动作 → 重启下一回合。权限授予永远由程序做,信封只是"请求"。

**MCP 的现行角色(实现更新)**:§4.4 预留的"将来若需可加只读 MCP"已经发生——`site_ai/mcp_server.py`
以 stdio JSON-RPC 提供只读证据查询 + codec 计算工具(`tool_catalog.py`,含 induce/assert/render/merge/profile/scan 等)。
它承载**证据与计算**,不承载权限:所有硬动作(request_folder/finish/switch)仍只走控制信封。

### 4.4 只读证据信道(与控制信道分离)

agent 探索所需的只读证据(apex URL/capture/artifact 计数、capture 摘要、codec 归纳等)通过 **MCP 工具按需查询**
(`site_ai/mcp_server.py`;select prompt 直接指引 agent 调用工具,程序不再预算 `input/evidence.json` 文件,
`agent_supervisor.py`),或直连只读 DB(§6)。**只读,无权限含义**,不动安全模型。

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

- **approve**:draft → 校验(SiteScript AST 契约检查 + codec round-trip / import / 静态)→ promote 到 `scripts/site_packages/<apex_id>/`(git commit,可回退)。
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
   **脚本无法写裸 SQL,也无法注入任意类型文本。** 相关声明在 GeneratedSpecV1 里的位置:`custom_tables`(仅描述性名字列表)在 `change_plan.data_policy` 下,`migration_policy` / `rollback_plan` 在 `change_plan` 下;真正喂受限 DDL 标识符校验的是平台在 `compile_generated_spec_to_script_plan` 派生出的 `script_tables`(经 `generated_policy.py` 安全标识符校验),**非 LLM 在 spec 里直接声明**。
2. **两道执行授权**(`custom_tables.py::_authorize_ddl`):
   - trial sandbox 内(`current_trial_schema() ≠ None`):无条件允许 —— `db/session.py` 引擎监听器把 `search_path`
     锁在 trial schema(`after_begin` 每次事务开始从 ContextVar 重 pin,**跨 trial 内 commit 不回退**),并对显式写 `public.*` 直接抛错。
   - 生产:需同时满足 env flag `WEBARCHIVER_SITE_AI_APPLY_SCRIPT_DDL` 且 `can_enable_real_ddl()`,否则模拟(skip)。
3. **审查门**(`script_runtime/helpers.py::can_enable_real_ddl`):
   `成功验证试跑数 ≥ 阈值` **且** `script.reviewed_at 非空`(= 人工批准盖章)。即**自动阈值 + 人工审查 + env flag** 三重。
4. **试跑沙箱与 promote/reject**(`route_packages/trial_staging.py` + `site_ai/governance.py`):
   trial schema 克隆核心表(`CREATE TABLE ... LIKE`)→ 脚本在其中跑 DDL/临时写 → reject 时 `DROP SCHEMA CASCADE`。
   promote(人审通过)由 `governance.approve_candidate_package` 完成:**把 draft/staging 文件 promote 到生产 package path + promote staging records + git commit + 设 `reviewed_at` + `route_script_id`**(**不**做 `ALTER SCHEMA RENAME`;trial schema 只是 DDL/临时写沙箱,用完即弃)。`reject_candidate_package` 清 staging records + drop trial schema + 删 repo-外/staging review 文件。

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
        "script_id": { "type": "integer" },
        "new_folder_name": { "type": "string" },
        "package_id": { "type": "integer" },
        "apex_domain_id": { "type": "integer" }
      }
    },
    "switch_target": { "type": "object" },        // action=request_switch 时
    "artifacts": { "type": "object" },            // finish 必填:{scripts, codecs, router, supersedes}
                                                  // (agent_lease.py;直接指向 draft 内 N.py/N.codec.html/router.py)
    "draft_summary": { "type": "string" },
    "risks": { "type": "array", "items": { "type": "string" } },
    "reason": { "type": "string" }
  }
}
```

产物由程序侧校验:`_validate_site_script_contract` 的 AST 契约检查(`agent_generation.py`)+ codec round-trip 校验(`package_materialization.py`)。信封只承载"转换"控制。

## 9. 运行流程

### 9.1 初始只读
1. 程序建 run 目录,记 lease=requested(证据不预算成文件,select prompt 指引 agent 走 MCP 工具查询)。
2. `codex exec --cd <repo> --sandbox read-only --output-schema control.json -o output/final.json`。
3. agent 读 evidence(可只读查 DB / 建临时表实验),输出 `request_folder` 或 `no_write`。

### 9.2 授权写文件夹
1. 程序语义校验:folder 是否存在、属于当前 apex、未被别的 run 锁、配额内。**校验失败 → 不授权,带原因重启重选。**
2. 建 draft folder(已有脚本则复制/overlay)。
3. 记 active lease,重启 agent:`--cd <draft> --sandbox workspace-write`,handoff 带决定 + 可写范围 + lease 摘要。

### 9.3 agent 自由修改(active lease 内)
编辑 draft 文件、跑测试、读只读证据、建临时表实验、产 GeneratedSpec、起草 change_plan —— 程序不逐条代理,外层硬边界兜底。

### 9.4 中途切换
agent 输出 `request_switch`。程序:标记旧 lease revoked(记 `revoked_at`)→ 释放旧 folder 锁 → **discard 旧 draft(避免泄漏)** → **重置 session_id** → 建/激活新 lease → fresh 重启(带新 handoff)。**不在同进程内动态改沙箱。** 旧 agent 子进程无需单独 kill —— 每个回合都是一次性子进程,由 `run_process_tree` 在回合末按进程组清理(§13.4)。

### 9.5 完成
agent 输出 `finish` + `artifacts{scripts, codecs, router, supersedes}` / `draft_summary` / `risks`。程序:**finish 即释放 folder 锁**(等待人审期间由 DB pending-package 守卫挡住重复生成,§12),
解析 → 校验 SiteScript AST 契约 / codec round-trip / manifest → 对 draft 跑静态与 import 检查 →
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

字段:`lease_id, run_id, agent_provider, apex_domain_id, apex_hostname, folder_key, draft_root, state, created_at, revoked_at`(`created_at` 构造时盖章,`revoked_at` 在 revoked/discarded 时盖章;审计事件 `leases.jsonl` 每条带 `ts`+`run_id`)。
`active` 同时仅一个;切换前旧 lease 必须先 revoked/finished。folder 锁是跨 run 互斥(filesystem `.locks`),并受**配额**(`WEBARCHIVER_SITE_AI_AGENT_MAX_DRAFTS`)兜底;校验失败/越权/锁冲突 → 不授权,带原因重启**重选**(`WEBARCHIVER_SITE_AI_AGENT_MAX_REPICKS` 次,§9.2)。

## 11. 数据目录与 session 命名

```text
<repo-parent>/.webarchiver-site-ai/runs/<run_id>/
  input/    prompt.md  control_schema.json
  sessions/ <provider>.json                              # 持久化 session id,供 resume
  drafts/<folder_key>/    files...
  output/   decision.json  final.json                    # 最终控制信封 + 结果
  audit/    leases.jsonl  supervisor_events.jsonl          # 带 ts 的租约转换 + 回合事件
```

- **session 保留**:程序把 codex/claude 返回的 session id 存进 `sessions/<provider>.json`,重启用 resume(§4.2);`~/.codex/sessions` 正常落盘(不 `--ephemeral`)。run 目录仍是程序侧真源(lease/draft/审计)。
- HTTP backend(`=http`)的候选包改写到 repo 内非生产 staging(`<scripts>/.site_ai_staging/<run_id>/`,§12);CLI agent backend 用上面的 repo-外 draft。两者生产目录都只在人审 approve 时由程序 promote。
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
# WEBARCHIVER_LLM_BACKEND 已删除:CLI agent 是唯一后端,该变量不再被读取
WEBARCHIVER_LLM_CLI_PROVIDER=codex     # codex | claude —— 两者都已实现为对等 CLI agent
WEBARCHIVER_CLAUDE_MODEL=              # 可选:claude transport 的 --model
WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS=120
WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER=none     # v1 仅支持 none(信任,§13.7);container/bubblewrap 设了会 fail-closed 报错;未知值也报错
WEBARCHIVER_SITE_AI_RUN_ROOT=                 # 默认 <repo-parent>/.webarchiver-site-ai/runs;显式值必须在 repo 外
WEBARCHIVER_SITE_AI_AGENT_MAX_SWITCHES=3
WEBARCHIVER_SITE_AI_AGENT_MAX_REPICKS=2       # 被拒 folder 请求的重选次数(§9.2)
WEBARCHIVER_SITE_AI_AGENT_MAX_DRAFTS=32       # 全局并发 draft 配额(folder 校验兜底,§10)
WEBARCHIVER_SITE_AI_AGENT_MAX_DRAFT_BYTES=10485760
WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL=      # site_ai_agent 低权限连接;未设时 CLI 子进程拿 fail-closed DSN
WEBARCHIVER_SITE_AI_APPLY_SCRIPT_DDL=         # 既有:生产 DDL 二次开关(默认空=不真跑)
WEBARCHIVER_LLM_CLI_ROOT=                     # CLI repo 根提示;边界用真实 `git rev-parse --show-toplevel`(§5)

# provider 覆盖(默认全空 = 用本机 codex 配置)
WEBARCHIVER_CODEX_PROFILE=
WEBARCHIVER_CODEX_MODEL=
WEBARCHIVER_CODEX_CONFIG_OVERRIDES_JSON=
```

DB 角色装配(§6):一次性运维命令 `python3 -m webarchiver.main provision-site-ai-role`(= `make provision-site-ai-role`)下发幂等 GRANTs(含 `CONNECTION LIMIT` + `statement_timeout`),并打印 `CREATE ROLE`(操作员用自己的密码以特权连接先跑一次);非 PostgreSQL 上 no-op。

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

**实现状态(2026-06-07,gap-closure 后)**:P1–P8 已实现,并补齐了一次对抗式审计找到的缺口。CLI agent backend **现为唯一后端**(HTTP provider 已随 mainline-3 重构删除),codex 与 Claude Code **两个 CLI transport 对等**(`WEBARCHIVER_LLM_CLI_PROVIDER`)。候选包**先写 repo-外 draft**,生产 `scripts/site_packages/<apex_id>/` 只在人审 approve 时由程序 promote —— 因此"生产从未在审批前被写,reject 是真 no-op"。CLI 子进程强制低权限 DB DSN(未配置 fail-closed);进程按进程组清理。folder 锁在 **finish 即释放**(等待人审由 DB pending-package 守卫),switch 会 discard 旧 draft + 重置 session;lease 带 `created_at/revoked_at`,审计事件带 `ts`,run 目录写 `output/decision.json`+`final.json` 与 `audit/supervisor_events.jsonl`。

gap-closure 增量(均带测试):
- **后端 = CLI agent,Claude Code 对等 transport**:`site_ai/agent_claude.py`(`claude -p --output-format json --json-schema` + 程序侧 ControlEnvelope 校验 + fresh-retry);(实现更新)`ai/provider_factory` 与 `ai/cli_provider` 已删除,production_review 改为注入 `review_runner`(`production_review.py`)。
- **生产不变式**:两种后端统一到非生产 staging root;`promote_site_package_files` 是唯一写生产的路径,并在 promote 后补齐生产全局资产。
- **租约/审计**:finish 释放锁、switch discard 旧 draft + 重置 session、`created_at/revoked_at`、带 `ts` 的 `leases.jsonl` + `supervisor_events.jsonl`、`output/decision.json`+`final.json`。
- **校验恢复**:folder 校验接入跨 run 锁集合 + `MAX_DRAFTS` 配额;被拒 → 带原因 `MAX_REPICKS` 次重选;handoff prompt + 绝对 evidence 路径 + `--add-dir` 让 evidence 对 agent 可达。
- **复审单触发**:`record_production_success` 在 `== 阈值` 处仅武装一次,`update_notes`/`continue`/git-fail 不再重开自动复审。
- **DB 角色装配**:`provision-site-ai-role` CLI/make 目标下发幂等 GRANTs(+`CONNECTION LIMIT`);非 PG no-op。
- **trial 隔离**:`after_begin` 从 ContextVar 重 pin search_path(跨 trial 内 commit 不回退);移除死代码 `promote_schema`。
- **边界**:repo-外校验改用真实 `git rev-parse --show-toplevel`;`SANDBOX_PROVIDER` 读取+校验(v1 仅 none,其余 fail-closed)。

- **P1 trial/promote 融合**(§20)— ✅:删除 `DomainRoutePackage`/`RoutePackageTrialRun`/registry/repository/routes_route_packages + 调度分支;统一 dispatch 到 `apex.route_script_id`。
- **P2 上线生命周期**(§12.1)— ✅:移除 `PRODUCTION_REVIEW_MILESTONES` 循环,改 `PRODUCTION_FINALIZE_THRESHOLD=10` 单次定稿(`==` 阈值单触发)+ `finalized` 终态。
- **P3 CLI provider** — ✅ 后被取代:`ai/cli_provider`/`ai/provider_factory` 已随 mainline-3 重构删除;production_review 现接受注入的 `review_runner`(`site_ai/production_review.py:16-20`)。
- **P4 run supervisor + session**(`site_ai/agent_run`, `agent_supervisor`)— ✅:run 目录、session/lease audit(带 ts)+ resume、handoff、`output/` 工件、`drive_agent_session`(含重选循环)。
- **P5 文件租约**(`agent_lease`/`agent_supervisor`/`agent_targets`/`agent_codex`/`agent_claude`)— ✅:只读启动 → 控制信封选 target → DB fail-closed 校验(锁集合 + 配额)→ repo-外 draft(realpath + symlink 拒绝)→ resume 授权写(handoff)→ discard/switch(discard 旧 draft + 重置 session)→ finish 释放锁;lease 状态机 + `created_at/revoked_at`。
- **P6 DB 角色**(`site_ai/agent_db_role`, `ai/cli_runtime`, `main.py`)— ✅:`site_ai_agent` grants(+`CONNECTION LIMIT`)+ `provision-site-ai-role` 装配命令;CLI 子进程低权限 DB env fail-closed。
- **P7 表接线**:✅:复用 `ensure_custom_table`/`can_enable_real_ddl`;trial schema context + `after_begin` 重 pin;生产 DDL 仍需 `reviewed_at` + 阈值 + env flag。
- **P8 审查与落地**:✅:staging(两后端)→ trial/review → approve promote 到正式 path + git snapshot + staging records promote + `route_script_id`;reject 清 staging、drop trial schema、删 staging/repo-外 review 文件。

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
| 本机配置解析(model/base_url/key) | ~~`ai/codex_config.py`~~(已删除;配置走本机 `~/.codex/config.toml` + flag/env) |
| 现 LLM tool-loop / 结构化输出 | ~~`ai/providers/claude.py`、`ai/generated_spec.py`~~(已删除);`ai/prompts.py` 仅存 production review prompt;`site_ai/governance.py` 现为 `package_governance.py` 之上的薄门面 |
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
| 键 | `script_id` | `script_id`（统一的 route package 身份，见 `script_identity.py`） |
| trial | 克隆核心表的 trial schema 沙箱 | staging records |
| promote | `ALTER SCHEMA RENAME` | promote staging records + git commit + 设 `route_script_id` |
| 额外 | status draft/validated/trial/active/disabled | status staging/candidate/approved/frozen/autonomous;git 快照;**生产复审 milestone**;LLM 重写 |

**已完成融合**:当前保留**一个 package 模型 + 一个 trial-run 模型**,一条 trial→promote/reject 路径:
- trial 期:在 trial schema 沙箱里跑(保留 `db/session.py` 引擎边界 + `ensure_custom_table`),记录写 staging。
- promote(人审通过):`approve_candidate_package` 一次完成 **文件 promote(staging/draft → 正式 package path)+ staging records promote + git commit + 设 `route_script_id`** + apex active。**不**做 `ALTER SCHEMA RENAME`(trial schema 只是 DDL/临时写沙箱,用完即弃)。
- reject:drop trial schema + 清 staging records + 删 staging/repo-外 review 文件。
- package 上保留生产复审字段(§12.1)与 git 快照、change_plan、rewrite。
- 统一 status 词表(staging→candidate→approved / finalized / frozen / refused / autonomous)。

## 21. 其它未决

无。
