# 安全、权限与合规

本文描述当前安全边界和必须保持的 fail-closed 行为。产品需求以 `docs/requirements-and-framework.md` 为准，尚未实现的边界见 `docs/current-state-and-architecture-debt.md`。

## 运行与身份边界

当前产品是单用户本机模式，没有多用户、workspace 或浏览器扩展认证面。删除的 human handoff、`/api/handoff/*` 和 session-import 流程不是当前能力，也不作为默认远期承诺。

以下材料不得出现在日志、模型上下文、运行时设置表或版本控制中：

- 数据库和代理凭据
- CLI provider token、配置和 session
- 可复用登录 cookie、storage state 和 captcha/solver secret
- `WEBARCHIVER_SECRET_KEY` 与 credential encryption key

静态登录凭据由 `capture/escalation/credentials.py` 加密保存。当前没有通用 session import、域名白名单、吊销或过期工作流；文档不能把这些写成已实现保护。

## URL 与网络硬门

- 本地/内网地址、URL 内嵌凭据、控制字符和畸形编码必须在发送前拒绝。
- banned/paused apex 阻止候选准入和执行。
- 默认升级链可使用 requests、browser、Cloudflare/captcha solver、login 和 proxy；全部失败时返回 `blocked`，没有人工 handoff tier。
- POST 是脚本显式 fire-once。失败、挑战或不确定结果不得自动重放。
- 平台 transport 使用 PostgreSQL per-apex fixed-window 全局额度；锁、数据库或 commit 不确定时在发送前 fail closed。直接第三方网络仍不属于平台可观测或保证的出站策略。

项目当前没有全局 outbound network sandbox。AI/trial 代码能否访问网络由实际 worker、CLI sandbox、脚本和 provider 路径共同决定，不能仅凭数据库隔离推断网络隔离。

## AI Package 信任模型

AI 生成 package 先形成隔离 trial 证据，人工审核后才进入 trusted 路径。Trial packages may run real capture logic before review；这不等于允许它们污染正式状态。

### Trial packages

- 受控 ORM/helper 写入落到 isolated trial schema；trial context 不得回退到 `public`。唯一公共写例外是平台全局限速器对 `public.apex_rate_limit_windows` 的原子 UPSERT。
- `route_packages/trial_staging.py` 只克隆 trial 所需平台表；其他显式 `public.*` 写操作仍由 session guard 阻止。限速器使用独立、窄作用域授权，不能借此写其他公共表。
- local Artifact 写入使用 trial 专属物理目录；拒绝 trial 时清理该 namespace，不修改 production packfiles。
- trial capture 禁用 browser escalation、proxy、login 和 solver，避免复制 production session/credential/challenge secrets。
- trial 内先验证 capture、Artifact、codec、record 和 render；public settlement 按 row identity 重新读取、校验并提升允许的数据，不能携带未证明的完整 dict 越过 schema 边界。
- artifact namespace 由 package id 和 trial run id 派生，不在 trial row 中重复保存。
- trial 成功、失败或阻塞都不直接更新正式 URL/domain 成功统计。

阻塞通过进程内 `TrialBlockedResult` 表达，不创建 trial run row。当前真实原因只有 candidate 等待审核和 frozen apex；`trial_quota_exhausted` / `blocked_trial_quota` 是历史名称，代码没有真实 URL 计数配额门，而且该配额已明确推迟。该结果只影响当次 attempt，frontier 不写持久 blocked/parking 状态。

### Trusted packages

Reviewed and promoted packages 使用正常数据库角色，并获得与审核通过的手写 package 同级的能力。晋升至少要求 accepted trial、人工 `review_note`、审核时间和可验证的 package/Git 证据。

当前 package 状态是 `staging`、`candidate`、`approved`、`finalized`、`frozen`、`refused`。没有 `active`、`validated` 或 `rolled_back` 状态；恢复上一稳定 package 也尚未实现。

## Trial DB Role Isolation

启用 `WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION=true` 时：

- route-package trial 在 worker subprocess 中运行。
- worker receives `WEBARCHIVER_TRIAL_DATABASE_URL` as its project database URL。
- 该 URL 必须使用 restricted PostgreSQL role，并把 search path 固定到目标 trial schema。
- 控制面使用正常角色创建 schema、克隆表并授予最小权限。

restricted role 只应获得目标 schema 的 `USAGE` / `CREATE`、所需表权限和 sequence privileges；公共 schema 只额外授予 `apex_rate_limit_windows` 的 `SELECT` / `INSERT` / `UPDATE`，用于所有 trial transport 共用的全局限速结算，不授予其他公共表写权限。

这个模式是本机 worker process + 数据库角色/搜索路径隔离，不是完整 hostile-code sandbox、network egress policy 或 OS-level resource boundary。`WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER` 当前只支持 `none`；其他值 fail closed，不得静默降级。

## 自定义表与 DDL

- trial schema 中可执行受控 DDL；生产 DDL 仍要求成功 trial、人工 review 和显式环境开关。
- 自定义表名映射到脚本 namespace，标识符和列类型走白名单，值使用 bind parameter；不接受裸 SQL。
- 内容表示由脚本决定：JSON/JSONB/TEXT 列可以保存完整结构化结果、正文或 raw HTML，`record_json` 也可以保存完整 record；平台不做语义过滤，也不因 payload 大小强制 Artifact indirection。
- `store_artifact` 是脚本可显式调用的对象/二进制持久化工具。被动 capture 的 source-response Artifact 由平台结算，但不会自动追加 derived useful 或 batch Artifact。
- restricted DB role 不是脚本安全沙箱；trusted code 仍需要 code review 和 package governance。

## 高风险操作与删除

schema reset、hard delete、credential 变更、package approve/reject/freeze/finalize 和 retention 修改必须有显式操作确认或审计证据。

普通生命周期优先 soft delete；敏感清理或已明确的数据删除可以 hard delete。任何删除都必须先证明引用关系，允许留下无引用物理尾部，但禁止保留指向已删除或未可靠落盘对象的数据库引用。
