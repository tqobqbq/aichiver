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

- 当前路由真相是“apex 治理选择 + `script_id=0` 默认包”，不是旧 `script_routes`、顶层 router map 或 `/api/router`。
- `application/` 是默认编排边界；不恢复根级 orchestration facade、旧 import alias 或旧数据模型兼容层。
- GET 调度没有持久 `state` 状态机或 claim lease；`get_urls` 保存结果事实，`sweep_state.cursor` 保存连续完成水位。
- 页面正文不计算或持久化去重签名；不重新引入 `content_signature`、SimHash 或 duplicate reward。artifact 的 `(size, hash)` 字节复用不属于页面正文去重。
- 不提供 WARC / WACZ，不恢复相关导出路由或完整性产品面。
- route package 可以晋升、冻结和重写，但当前没有“恢复上一稳定版本”的通用 rollback 操作。
- 旧数据不属于兼容目标；必要时允许删除并按当前迁移重建。
- G2 文本边界是确定性的静态 DOM 结构规则：`head/script/style/noscript/template` 及其后代不贡献页面文本；不读取 `hidden`、`aria-hidden`、CSS 或 computed style，带这些属性的 `<a>` 按普通 `<a>` 处理。
- Site-AI 内容存储已由 owner 定义为脚本选择，不再是“主 payload 必须外置”的架构债务。完整 `SiteAiRecordView.record_json`、自定义表 JSON/JSONB/TEXT、正文、raw HTML 和显式 `store_artifact` 都允许；平台不自动生成 derived useful/batch Artifact。
- trial URL 数量配额已明确推迟，不属于当前现实差距。历史 quota 名称不证明有真实计数门；未来重启时重新评审。
- 平台默认限速 policy 是不可放宽的底线；脚本可以加严或添加 AND window。直接第三方网络仍不在平台保证范围内，除非脚本主动调用 reserve 工具。
- LLM live exploration 是可选 MCP 工具，不是 generation 主线的自动步骤。LLM 可自行选择是否通过 direct、proxy pool、HTTP 或 browser 抓取任意公开 HTTP(S) 页面、API 或媒体；工具不设置次数预算或本地 pacing 层，但每次实际发送仍消费全局 apex 额度。
- `action=refuse` 是严格终态：拒绝不得携带 payload 或 Artifact，不注册脚本。首次生成拒绝保留默认路由；rewrite 拒绝保留 frozen predecessor 并维持 apex paused；审查事实只写 `.site_ai_reviews/refusals/`。

## 本轮代码差距结算

本文原先跟踪的代码差距已经按 owner 决策结算：

- trial URL 数量配额由 owner 明确推迟，未添加无消费者的持久计数。
- Site-AI 存储保留脚本选择权，删除自动 useful/batch Artifact 派生，同时保留平台 source-response Artifact 与可信 provenance。
- G2 可见文本改为静态结构规则，不引入 CSS、`hidden` 或 ARIA 可见性推断。
- 跨进程全局限速已由 PostgreSQL 协调，并覆盖平台 capture、gateway、trial 和 LLM live fetch。
- LLM 显式拒绝已进入 control envelope、lease/supervisor 结算、generation 路由和 review-only 持久路径。
- `run-topic --extractor-min-captures` 已接入 generation apex 选择查询。

其余已接受但尚未实现的目标集中维护在 `docs/open-questions.md`，不把本轮已完成项继续列为债务。

## 运维解释边界

- `WEBARCHIVER_LOCAL_READINESS_MODE=true` 是本机开发例外，不能据此断言正式 release gate 已满足 production secret 要求。
- `make frontend-test` 当前独立于 Python `make test`；发布前应分别运行与本次改动相关的后端和前端验证。
- schema、mounted route 和构建产物都应从当前 working tree 验证，不从历史文档或已删除文件名反推。
