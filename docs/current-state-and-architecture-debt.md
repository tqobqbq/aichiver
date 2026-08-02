# 当前状态与架构债务

本文回答“当前工作树实际实现了什么、与明确需求还差什么”。审计基线是本地 dirty working tree，包括 staged、unstaged 和 untracked 文件，不是仅看 `HEAD` 的“已提交代码”。

本文不保存已删除文件的 tombstone 清单，也不为旧兼容层提供恢复路线。产品需求以 `docs/requirements-and-framework.md` 为准，当前 as-built 架构以 `docs/architecture.md` 为准。

## 当前实现快照

| 领域 | dirty working tree 事实 |
|---|---|
| 运行形态 | Python 3.11+、FastAPI、SQLAlchemy、Alembic、PostgreSQL；本机直装是推荐路径，Docker / Compose 不是前提 |
| 数据库 | 当前 Alembic head 为 `0106_unix_json_times`；`get_urls` / `post_urls`、capture、artifact、route package、Site-AI、全局 apex 限速与控制台表是当前模型 |
| API | 只有 `src/webarchiver/api/app.py` 实际 include/mount 的路由属于公开运行面；文件存在本身不代表 API 已上线 |
| 编排 | 新编排代码位于 `src/webarchiver/application/` 或具体领域模块；`src/webarchiver/api/runtime*.py` 负责 HTTP 共享组装 |
| 路由 | apex 的 `route_script_id` 选择数值 route package；`script_id=0` 是合法默认包，`scripts/site_packages/0/0.py` 与 `router.py` 已由仓库跟踪 |
| Frontier | `get_urls` 按 id-watermark sweep 扫描，`sweep_state` 保存完成水位；队列、在飞互斥、fast lane 和批量完成缓冲在单爬取进程内存中 |
| POST | `post_urls` 是端点注册表；POST 由脚本显式 fire-once 发起，请求体记录在 capture 侧，不进入 GET sweep |
| 主题学习 | FTRL 只使用静态 DOM 结构中的页面文本和有限结构；排除 `head/script/style/noscript/template` 文本，明确不判断 CSS、`hidden` 或 ARIA 可见性；权重保存为单个 WAFT 文件；`topic_score` 只控制发现准入，不重排 sweep |
| 限速 | `capture/global_politeness.py` 以规范 apex hostname、PostgreSQL 数据库时钟和 advisory transaction lock 原子协调所有平台 transport；trial、主动 gateway 和 LLM live-fetch 工具共用额度，故障不确定时 fail closed |
| Site-AI | CLI agent 生成编号脚本、codec 和 router，也可用严格 `action=refuse` 显式拒绝；被动 capture 保存一个 source-response Artifact/provenance，额外 record/custom-table/Artifact 存储由生成代码选择；候选产物先写仓库外 review package，通过验证和人工 approve 后才晋升正式 package |
| 控制台 | `frontend/` 是 React + TypeScript + Vite 源码；构建输出到 `src/webarchiver/web/dist/`，FastAPI 按需挂载 `/` 与 `/assets` |
| 运行入口 | CLI 为 `webarchiver.main:main`；常用本机入口由 Makefile 的 `local-*` 和 `frontend-*` target 提供 |

## 已收敛且不得回流的边界

- 路由不恢复旧 `script_routes`、顶层 router map 或 `/api/router`。当前仍由 `route_script_id`/
  `script_id=0` 选择；目标迁移为 `apex_domains.site_ai_package_id` 直接选择现有 package 表。
- `application/` 是默认编排边界；不恢复根级 orchestration facade、旧 import alias 或旧数据模型兼容层。
- GET 调度没有持久 `state` 状态机或 claim lease；`get_urls` 保存结果事实，`sweep_state.cursor` 保存连续完成水位。
- 页面正文不计算或持久化去重签名；不重新引入 `content_signature`、SimHash 或 duplicate reward。artifact 的 `(size, hash)` 字节复用不属于页面正文去重。
- 不提供 WARC / WACZ，不恢复相关导出路由或完整性产品面。
- route package 可以晋升、冻结和重写，但当前没有“恢复上一稳定版本”的通用 rollback 操作。
- 旧数据不属于兼容目标；必要时允许删除并按当前迁移重建。
- G2 文本边界是确定性的静态 DOM 结构规则：`head/script/style/noscript/template` 及其后代不贡献页面文本；不读取 `hidden`、`aria-hidden`、CSS 或 computed style，带这些属性的 `<a>` 按普通 `<a>` 处理。
- Site-AI 内容存储已由 owner 定义为完全由脚本显式选择；目标中不存在平台统一 record backend，也不存在自动 source capture/Artifact/provenance。当前被动执行仍固定保存 source Artifact/capture 并把审批绑定到 `SiteAiRecordView.record_json`，这是明确架构债务，不得描述成最终边界。
- trial URL 数量配额已明确推迟，不属于当前现实差距。历史 quota 名称不证明有真实计数门；未来重启时重新评审。
- 平台默认限速 policy 是不可放宽的底线；脚本可以加严或添加 AND window。直接第三方网络仍不在平台保证范围内，除非脚本主动调用 reserve 工具。
- LLM live exploration 是可选 MCP 工具，不是 generation 主线的自动步骤。LLM 可自行选择是否通过 direct、proxy pool、HTTP 或 browser 抓取任意公开 HTTP(S) 页面、API 或媒体；工具不设置次数预算或本地 pacing 层，但每次实际发送仍消费全局 apex 额度。
- `action=refuse` 是严格终态：拒绝不得携带 payload/Artifact，也不得创建脚本或假 package。当前
  rewrite refusal 仍修改 predecessor/package 状态并写 review 目录；移除该 package lineage 行为属于本次迁移。

## 最新确认但尚未实现的差距

owner 已确认 package-only、默认零内容持久化目标，代码仍未迁移：

- `crawler_scripts` 仍是文件级注册表；capture、worker、API、DDL、plan 和 Site-AI 治理仍依赖 `script_id`。目标是由 `site_ai_packages` 一包一行承载，多个 apex 通过 `apex_domains.site_ai_package_id` 复用同一包，不增加替代注册表。
- `SiteAiPackage` 仍反向持有 `apex_domain_id/apex_hostname/script_id/package_path`、五个 JSON 及版本/审查字段。目标表只保留最小 package 状态、聚合 trial 成功计数、状态原因和必要时间。
- `script_trials` 仍逐 capture 写事件，`site_ai_trial_runs` 又保存包级聚合。目标删除两表并只在 package 行原子计数。
- `standard_capture` 仍固定创建 URL、Artifact 和 GET/POST capture，Site-AI 执行仍要求 record writer 和 source provenance。目标普通 fetch 默认只在内存中处理，所有内容写入均由脚本显式选择。
- `site_ai_record_views` 仍被 execution、审批、历史验收、production review、render 和 human label 读取。目标彻底删除且不建统一替代表。
- 当前拒绝生成会创建 `status=refused` 的假 package 行；目标只让真实可执行 package 进入 `site_ai_packages`。
- 当前 package 与治理锁假设一包只属于一个 apex；目标必须拆开 package 全局状态与 apex 运行状态，单个 apex 故障不得冻结共享包。

详细依赖顺序、破坏性迁移和完成门见 `docs/site-ai-package-storage-simplification-plan.md`。在该方案完成前，`docs/architecture.md` 继续如实描述现有实现，不得提前改写成已落地。

## 运维解释边界

- `WEBARCHIVER_LOCAL_READINESS_MODE=true` 是本机开发例外，不能据此断言正式 release gate 已满足 production secret 要求。
- `make frontend-test` 当前独立于 Python `make test`；发布前应分别运行与本次改动相关的后端和前端验证。
- schema、mounted route 和构建产物都应从当前 working tree 验证，不从历史文档或已删除文件名反推。
