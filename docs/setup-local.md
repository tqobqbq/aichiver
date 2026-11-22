# 本机配置与运行

支持本机 Python 3.11+、PostgreSQL 18 和 Make targets。构建运维界面需要 Node.js/npm；使用 browser helper
时另需 Playwright Chromium。项目没有 Docker/Compose 启动入口。

## 安装与数据库

依赖直接装进系统 Python，不建立虚拟环境；Ubuntu 的系统 Python 带 PEP 668 标记，因此需要显式允许：

源码构建还需要 Rust/Cargo 1.88+（可通过 rustup 安装 stable）。除 Chromium MIME 扩展外，
构建会按 `native/web_encoding/Cargo.lock` 编译 Firefox 使用的 `encoding_rs` 与 `chardetng`，
供宿主、审核和回放共用；运行时无需启动浏览器或联网下载编码表。

```bash
sudo apt-get install libicu-dev pkg-config g++
python3 -m pip install --break-system-packages -e ../migagent -e ".[dev,playwright]"
python3 -m playwright install chromium
```

PyICU 提供中文、日文、泰语等多语基础词界；在线领域词表不需要另装 GPU 模型或语言词典。

页面模型使用 CPU 静态编码器 `minishlab/potion-multilingual-128M`（约 510 MB），运行时只从本地目录离线加载，
默认路径为 `data/models/potion-multilingual-128M`（`AICHIVER_PAGE_ENCODER_DIR` 可改）。首次部署下载一次：

```bash
python3 -c "from huggingface_hub import snapshot_download; snapshot_download('minishlab/potion-multilingual-128M', local_dir='data/models/potion-multilingual-128M')"
```

目录缺失时服务仍可启动，但页面学习关闭：不打分、不做主题剪枝和 LLM 标注抽样，网页链接全部按冷启动层准入。

启动 PostgreSQL 18。fresh 部署可以使用一个 NOLOGIN owner 和一个应用 LOGIN：

```sql
CREATE ROLE aichiver_owner
  NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE aichiver_app LOGIN INHERIT
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT aichiver_owner TO aichiver_app
  WITH ADMIN FALSE, INHERIT TRUE, SET TRUE;
CREATE DATABASE aichiver OWNER aichiver_owner;
REVOKE ALL ON DATABASE aichiver FROM PUBLIC;
GRANT CONNECT ON DATABASE aichiver TO aichiver_app;
```

用 psql 的 `\password aichiver_app` 交互设置密码。应用和可信 package 使用同一应用 DSN，owner role 用于项目对象所有权，
不构成 package 间权限隔离。

## 本机配置

在仓库根创建权限为 `0600` 的 `.env.local`，不提交到 Git：

```ini
AICHIVER_DATABASE_URL=postgresql+psycopg://aichiver_app:change-me@localhost:5432/aichiver
AICHIVER_DATABASE_OWNER_ROLE=aichiver_owner
AICHIVER_LOCAL_ARTIFACT_ROOT=.artifacts
AICHIVER_APP_ORIGIN=http://localhost:8000
AICHIVER_REPLAY_ORIGIN=http://replay.localhost:8000
AICHIVER_PACKAGE_RENDER_ORIGIN=http://package-render.localhost:8000
```

Package 0 首次原位修复发布前的 revision 为 `deployment`，不计算部署源码摘要；修复发布后使用数据库中的 commit OID。
部署目录由应用版本管理，生成修复发布到独立候选和 Git 源码存储；发布应用或 SDK 新代码后重启服务。

三个 origin 必须不同；package static/action frontend 与 operator console 共用 APP origin。反向代理应保留 Host、
scheme、raw path 和 query，避免改变嵌入 URL 的 `%2F`、`%23` 或 `//` 身份。
归档列表支持 4096 字符的搜索，游标携带精确筛选条件。部署反向代理时，请求行需能容纳最长约 72 KiB 的编码 URL；本机服务与开发代理为请求头部预留 96 KiB。

Makefile 的本机运行目标会加载 `.env.local`。直接运行 CLI 时先导出同一文件：

```bash
set -a
source .env.local
set +a
```

Settings 也支持自动读取 `.env`，但本机流程统一使用 `.env.local`，避免两份配置漂移。在线 CLI 只读取 APP origin 与可选认证，
若外部认证层要求 Authorization，可设置 `AICHIVER_OPERATOR_AUTHORIZATION` 让客户端转发该 header。
这不是内建认证配置，部署边界见[安全说明](security.md)。

package store、authoring run 与 Artifact 根由各自设置决定。备份应协调数据库、被数据库引用的 `packages.git`、
packfile、package resources 和仍可访问的 frontend release 文件。源码 export 可由 Git 重建；当前 frontend 读取不自动重建
丢失的物化文件，不能随意删除 current frontend 文件。发布确认后只保留 current 的物化版本，见[本轮实现](current-state-and-architecture-debt.md#本轮结构与行为改造)。

## 初始化与启动

在服务停止时执行：

```bash
make local-migrate
make local-bootstrap
make local-gate
make frontend-build
make local-serve
```

唯一 migration 为 `0001_fresh_schema`。bootstrap 建立 active Package 0、authoring policy 和 Artifact/packfile
sentinel。bootstrap/reset 通过 coordinator leadership 确认服务未运行；migration 使用独立的维护互斥。

`serve` 使用官方 `aichiver.app:app`，一个 Uvicorn worker 同时提供 HTTP API、常驻 frontier/periodic 调度及独立 workflow
线程，拥有唯一 AppResources 和 PackageRuntime。第二个连接同一数据库的 serve 或多 worker 配置会被拒绝。

服务默认通过双栈 socket 监听 `[::]:8000`，同时接受 IPv6 和 IPv4 连接。
`AICHIVER_HOST` 使用不带方括号的 `::`；方括号用于 URL 中的 IPv6 地址。
通过 FRP 等转发服务使用不固定的外网地址时，可设置 `AICHIVER_ENFORCE_WRITE_ORIGIN=false`，
让控制台、API 和 package frontend 写请求不再要求匹配 `AICHIVER_APP_ORIGIN`；无需维护 Host 白名单。
APP origin 仍用于在线 CLI 的连接地址和回放链接，独立 replay/render origin 的路由隔离保持不变。
保持服务运行，在另一个终端执行：

```bash
make local-readiness
make archive-url URL="https://example.com/"
make local-run-topic ARGS="--max-iterations 15 --max-seconds 240"
```

在线命令复用服务，不另启动 coordinator：

| CLI | HTTP 操作 |
|---|---|
| `archive-url` | `POST /api/archive/captures` |
| `seed-topic` | `POST /api/operator/topic/seed` |
| `periodic-run` | `POST /api/operator/periodic/run` |
| `run-topic` | `POST /api/operator/topic/run` |
| `readiness-snapshot` | `GET /api/readiness` |
| `topic-summary` | `GET /api/frontier/summary` |

operator 调度先取得 control lock，再在同一 deadline 内等待已派发工作结束；常驻调度只在派发时持有该锁。
客户端不会自动重试或跟随写请求重定向。响应丢失时先查询服务事实，再决定是否重发。

`/health` 提供进程 liveness，`/api/readiness` 返回平台检查及同一 resources 的 runtime 状态。
authoring preflight 不可用不妨碍 Package 0 执行。Learning policy 配置页面模型、分层、标注和复抓参数，实际模型与采样状态通过服务 API 读取。
`make local-gate` 执行 revision、storage/frontier 完整性诊断和 no-model authoring preflight，不替代真实模型实验。

## Authoring 与前端

正式 authoring 需要可用的本机 Codex CLI 或 Claude Code CLI，以及可写委派的 cgroup v2，cgroup 根由
`AICHIVER_SITE_AI_AUTHORING_CGROUP_ROOT` 指定。服务在取得 leadership 后先清理遗留 authoring cgroup，再开始工作。
`/api/readiness` 的 `authoring_preflight` 和 `make local-gate` 显示 preflight 状态；它们不运行付费真实 LLM。

配置 `AICHIVER_SITE_AI_LLM_ADAPTER` 为 `codex`（默认）或 `claude`，model 和 effort 分别使用
`AICHIVER_SITE_AI_LLM_MODEL`、`AICHIVER_SITE_AI_LLM_EFFORT`。这些值仅在首次 bootstrap 时初始化默认 LLM 配置。
之后在 `/llm-config` 修改可复用配置及场景策略；保存后下一次模型调用生效，无需重启，页面标注可选独立配置。
Codex 不填写时使用 `gpt-6.1-sol` / `max`；Claude 必须显式填写，例如：

```dotenv
AICHIVER_SITE_AI_LLM_ADAPTER=claude
AICHIVER_SITE_AI_LLM_MODEL=sonnet
AICHIVER_SITE_AI_LLM_EFFORT=high
```

model 可使用本机 Claude CLI 接受的完整 ID 或别名；effort 接受 `low/medium/high/xhigh/max`，模型实际能力由 CLI/provider 决定。
旧 `AICHIVER_SITE_AI_CODEX_MODEL`、`AICHIVER_SITE_AI_CODEX_REASONING_EFFORT` 配置已删除，应改用上述通用名称。
预检检查宿主 cgroup 和路径；每次调用按场景的当前配置启动 CLI，命令不存在时直接终止，不顺延。

每个 turn 拼接参数列表直接执行 `codex exec` 或 `claude --print --verbose --output-format stream-json`，Prompt 从 stdin 传入。
两者都使用本机登录与 settings，工具权限应在本机 CLI 中配置为适合无人值守运行；应用不创建独立登录或权限 profile。
Claude 使用 `--json-schema` 的 `structured_output`、`--resume` 和原生 `system/init` 会话事件，
见[CLI 文档](https://code.claude.com/docs/en/headless)。Claude 用量以本 turn 主会话的 `usage` 为准，
不重复累计续接时的会话总额；中断或发生子 agent 调用时标记为 partial。
Codex adapter 另附模型 shell 直连参数。本机 Codex 0.160 的无模型检查记录了
`~/.codex/.env` 的代理加载与 `CODEX_*` 限制，见[验证记录](2026-09-24-second-simplification-audit-and-decisions.md#53-2026-10-04-修订与执行记录)；
这不是跨 CLI 版本保证。provider 需要的 `CODEX_CA_CERTIFICATE` 等由 serve 环境导出。
缺少 Linux、测试工具或私网 IPv4 等运行前提的测试会 skip，skip 不能算通过。

Authoring 直接使用正式数据库完整 SQL、原 packfile、普通 candidate、聚焦源码与网络；不使用另一个试验数据库。
provider 私密配置不复制进 candidate 或普通日志。正式 notes AUTO/MANUAL、实验冻结与独立 notes 控制器见
[编写指南](script-authoring.md)及[实验计划](site-ai-authoring-cli-progressive-disclosure-plan.md)。

运维前端在 `frontend/` 开发，`make frontend-build` 输出到 `src/aichiver/web/dist`，`make frontend-dev` 启动开发服务器。
开发服务器默认监听 `[::]:5173`，`npm run preview` 的预览服务器也监听 `::`。
package frontend 由作者构建并提交到 source，通过可选 `frontend.json` 声明 name/static_root；activation 只物化已提交 bytes。

## 检查与重建

```bash
make test
make frontend-test
make frontend-build
```

PostgreSQL integration 使用显式 `AICHIVER_TEST_POSTGRES_URL`。完整测试集需要专用 LOGIN 具备 CREATEDB、CREATEROLE，
用于创建 `wa_test_<32位十六进制>` 隔离数据库及 owner-role 测试的临时角色：

```sql
CREATE ROLE aichiver_test LOGIN CREATEDB CREATEROLE
  NOSUPERUSER NOREPLICATION NOBYPASSRLS;
CREATE DATABASE aichiver_test OWNER aichiver_test;
REVOKE ALL ON DATABASE aichiver_test FROM PUBLIC;
```

交互设置密码，并在 `.env.local` 中配置测试入口后运行 `make test-integration`。fixture 清理其创建的隔离数据库和角色，
不能用应用库自身替代测试库。缺少入口或必要权限时显式 integration 失败；skip 不能当作验证通过。

需要丢弃尚未投入使用的开发 schema 时，先停止 serve，然后明确执行：

```bash
make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true
```

主域整数引用、数字账号、INT32 计数、标签主键与阈值数组属于 fresh schema 变更，必须由当前代码重建，
不能只更新应用后继续使用同 revision 的旧库，也不提供旧字段或 SDK 参数兼容层。
需要保留用户 LLM 设置时，在停止服务前通过配置 API 导出完整配置和场景策略；重建并启动后恢复并读回核对。
旧生成脚本若仍使用字符串账号接口，应按当前 SDK 重新生成或修正后验证，不直接激活旧脚本。
实验日志、冻结输入和验收证据应保存在运行状态目录之外，数据库重建不改写历史报告。

该命令删除目标 schema 的数据。离线 replay 不需要启动 serve，可用
`make replay-capture KIND=get ID=12 OUTPUT=.artifacts/cap-12.html` 读取现有 Capture；只读取归档，不发起网络抓取。

## Chromium MIME 原生依赖

系统环境安装项目时需要 C++23 编译器（例如 g++ 13）与 Python 开发头文件。
`pip install -e . --no-build-isolation --no-deps --break-system-packages` 会编译固定版本 Chromium 的 MIME 判定子集；
无需运行浏览器，也不会在运行时下载源码。来源、许可证和适配边界见 [README.txt](../third_party/chromium/README.txt)。
新的 URL 类型/准入字段属于平台 schema；部署本改动应由当前代码重建数据库，不能直接打开旧实验库继续跑。
