# 安全、权限与合规

## 文档定位

本文描述目标权限模型和当前已经明确的安全边界。它不假设所有身份与工作区能力已经完整落地；相关实现偏差请参考 `docs/current-state-and-architecture-debt.md`。

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| 单用户本机模式下仍保护高风险凭据和操作 | human_handoff_token、handoff audit、credential encryption 设置检查、trial DB role preflight、runtime/security dashboard surfacing 已存在 | 真实 proxy pool 与凭据轮换仍需在外部目标上验证 |
| AI/trial 代码默认不污染正式状态 | trial schema、restricted role、public schema write block、trial quota blocked result 已存在；外层 sandbox provider 配置已 fail-closed，当前只支持 `none` | OS/container sandbox、network egress policy 仍是未来独立 runtime boundary |
| human handoff 可审计且不伪装成完整浏览器 ingest | pending challenge、claim/submit、cookie merge 审计已经记录；extension JS smoke 已落地 | 真实浏览器 challenge 页和第三方站点仍需 operator 验证 |

## 认证

当前系统为单用户模式，不需要多用户认证体系。浏览器扩展（human handoff companion）通过 `human_handoff_token`（`settings.py`）访问 `/api/handoff/*`。

## 高风险操作

以下操作应有明确的操作确认或审计记录：

- session import
- 脚本或 route package rollout policy 修改
- destructive delete
- retention / policy 修改

## 会话复用模型

**当前已实现**：登录凭据静态加密保存（`capture/escalation/credentials.py`，Fernet），human handoff 的 cookie 回传（操作员解 Cloudflare/captcha 后回写 apex session）。

**远期目标（未实现，非一期承诺）**：完整的"会话导入"通道及其安全约束——依赖 `docs/plugin.md` 尚未落地的浏览器扩展导入路径：

- 导入材料静态加密保存
- 允许域名或子域名由操作员显式控制（域名白名单）
- allowlist 外复用被阻止
- 会话可撤销、可过期
- 会话使用可审计

（代码中目前没有 session import 路径、域名白名单或吊销/过期机制。）

## 数据边界

- session credential、敏感 token、高风险操作保持操作级审计
- 站点、抓取任务和结果共享同一运行空间

## AI 包安全模型

项目不把 AI 生成包永久视为低能力产物。它们先以受限信任状态产生审查证据，再在通过 trial 和人工审核后升级为 trusted package。

### Trial packages

Trial packages 在未确认前可以执行真实 capture 逻辑，但数据库写入和正式状态更新必须进入隔离路径：

- normal helper / ORM writes 落入 isolated trial schema
- trial database context fail-closed，不回退到 `public`
- script-writable platform tables 在需要时克隆到 trial schema（当前克隆的表列表定义在 `src/webarchiver/route_packages/trial_staging.py` 的 `CORE_TRIAL_TABLES` 中，包括 `scheme_codes`、`request_method_codes`、`content_type_codes`、`apex_domains`、`full_domains`、`script_trials`、`artifact_files`、`artifacts`、`request_bodies`、`urls`、`get_captures`、`post_captures`）
- 平台 SQLAlchemy 路径阻止显式 `public.*` 写入（通过 `db/session.py` 中的 `_block_public_schema_writes_during_trial` 实现，在 trial schema 绑定期间拦截所有对 `public` schema 的写操作）
- local artifact bytes 使用 `<local_artifact_root>/trials/<safe-trial-schema>/packfiles` 独立物理目录；拒绝 trial 时同时删除该目录，production packfiles 不变
- trial capture 只执行一次 requests transport；browser escalation、代理、登录、验证码 solver 与 human handoff 均禁用，因此不会读取或复制 production 的 session、credential 或 challenge secrets
- capture artifact 的读取和 codec 验证保持在 trial DB + artifact context 内；`SiteAiRecordView` 写入、依赖该记录的 render 验证与 trial 治理记录在退出 context 后使用 public
- artifact namespace 由 package id 和 trial run id 派生，不作为 trial run 表字段重复保存
- trial runs 记录 successful / failed URL counts、`acceptance_status` 和 `acceptance_reason`
- trial URL limit 是 `RoutePackageService` 的进程内策略，不写入 trial run 表
- trial 成功、失败、配额阻塞都不直接更新正式 URL success / capture 字段或正式 domain success / failure 计数

当 runtime trial URL limit 用尽时，本次 capture/frontier attempt 返回并记录 `blocked_trial_quota`，而不是把 URL 写入持久 blocked 状态或单独 parking 表。

### Trusted packages

通过人工审核后，package 可以晋升为 trusted active state。被晋升后的包具有与手写、审核通过包同等级的能力。

当前 promotion 记录至少应包括：

- 被审核的 trial run
- `review_note`
- 审核时间
- trial acceptance 状态与理由

当前 MVP 只实现 accepted trial schema 整体晋升和 `reject` 拒绝路径；promotion 只把审核通过的 staging 包整体晋升，不把可配置 promotion policy 作为持久字段。包模型是 `SiteAiPackage`（`db/model_site_ai.py`），生命周期状态为 `staging`、`candidate`、`approved`、`frozen`、`refused`、`autonomous`、`finalized`（`route_packages/lifecycle.py`）；没有 `active`/`validated`/`rolled_back` 状态。selected promotion is reserved for a later phase。

## Trial DB Role Isolation

当 `WEBARCHIVER_ENABLE_TRIAL_DB_ROLE_ISOLATION=true` 时：

- route-package trial 路由与 capture execution 在 worker subprocess 中运行
- `WEBARCHIVER_DATABASE_URL` 被替换为 `WEBARCHIVER_TRIAL_DATABASE_URL`
- 该 trial URL 应使用 restricted PostgreSQL role

控制面仍使用正常数据库角色去：

- 创建 trial schema
- 克隆脚本可写平台表
- 向 `WEBARCHIVER_TRIAL_DB_ROLE_NAME` 授权

restricted PostgreSQL role 应只获得：

- 目标 trial schema 的 `USAGE`
- 目标 trial schema 的 `CREATE`
- trial schema 内所需表和 sequence privileges

它不应获得 `public` schema 写权限。

这个模式的边界必须讲清楚：

- 它在 trial role correctly restricted 时提供项目数据库写隔离
- 它不是完整 hostile-code sandbox
- 它不是 network egress policy
- 它不是 OS-level resource boundary
- 项目当前支持本机 worker process + 数据库角色/搜索路径隔离，不把 Docker / compose 作为运行前提
- `WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER` 当前唯一支持值是 `none`；设置 `container`、`bubblewrap` 或未知值会 fail-closed，而不是悄悄降级为无沙箱执行

## 合规控制

当前落地：

- domain allowlists / denylists（apex 状态 banned/paused 直接挡准入与执行）
- URL 安全硬门：本地/内网地址、URL 内嵌凭据、控制字符、畸形编码一律拒绝
- 对敏感操作的 audit logs

知情取舍（2026-07 fast-feedback 重构）：robots.txt 处理与独立 crawl rate limits 已整体删除——原实现是零调用方的虚构礼貌层；待真实礼貌需求出现时再按最小实现重建。

## 删除语义

系统需要同时支持：

- soft delete：用于可恢复流程
- hard delete：用于敏感或合规性清理

默认应优先 soft delete，除非存在明确的硬删除要求。
