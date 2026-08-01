# 本地开发环境（不用 Docker）

当前支持路径是本机 Python 3.11+、PostgreSQL 和 Make targets。仓库不提供 Dockerfile 或 Compose 运行入口。Node.js/npm 只在构建或开发 Operator Dashboard 时需要；没有前端构建产物也不影响 JSON API。

## 1. 安装依赖

建议使用虚拟环境：

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e ".[dev,playwright]"
python3 -m playwright install chromium
```

启动 PostgreSQL，并确认目标用户能连接。例如使用本机开发凭据：

```bash
pg_isready -h localhost -p 5432
PGPASSWORD=webarchiver psql -h localhost -U webarchiver -d webarchiver -c "select 1;"
```

若用户和数据库尚不存在，可由 PostgreSQL 管理员创建：

```bash
sudo -u postgres psql -c "CREATE USER webarchiver WITH PASSWORD 'webarchiver';"
sudo -u postgres psql -c "CREATE DATABASE webarchiver OWNER webarchiver;"
```

## 2. 配置 `.env.local`

在仓库根目录创建 `.env.local`；不要改用 `.env`。Make 的本地目标会显式加载 `.env.local`，而 `.env` 可能被 `pydantic-settings` 自动带入测试进程。

最小配置：

```ini
WEBARCHIVER_DATABASE_URL=postgresql+psycopg://webarchiver:webarchiver@localhost:5432/webarchiver
WEBARCHIVER_LOCAL_READINESS_MODE=true
WEBARCHIVER_LOCAL_ARTIFACT_ROOT=.artifacts
WEBARCHIVER_APP_ORIGIN=http://localhost:8000
WEBARCHIVER_REPLAY_ORIGIN=http://replay.localhost:8000
```

`APP_ORIGIN` 提供控制台和可分享的 `/render/{unix_seconds}/{original_url}` wrapper；
`REPLAY_ORIGIN` 只提供 iframe 内的存档 payload。两者必须是不同 origin，否则配置校验直接失败。
`localhost` 与 `replay.localhost` 适合本机浏览器，但不能用于其他机器访问。

远端回放需要为同一服务配置两个客户端都能解析的 HTTPS hostname，例如：

```ini
WEBARCHIVER_APP_ORIGIN=https://archive.example.net
WEBARCHIVER_REPLAY_ORIGIN=https://replay.archive.example.net
```

两个 DNS 名称和 TLS virtual host 可以转发到同一个 ASGI 进程，无需第二套数据库。反向代理必须保留
`Host`、scheme、raw path 和 query，不得合并嵌入 URL 中的 `//`、解码 `%2F` / `%23`，也不得重写
request target。单一 hostname、把两个 origin 合并或让远端客户端使用 `replay.localhost` 都不满足严格
离线回放边界。

完整可配置项及代码默认值见 `.env.example`。只有运行 Site-AI 时才需要选择本机 CLI agent；默认 provider 是 `codex`，也可显式配置：

```ini
WEBARCHIVER_LLM_CLI_PROVIDER=codex
WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER=none
```

当前外层 sandbox provider 只支持 `none`；其他值 fail closed。模型、认证和 provider 配置由所选 CLI 自己管理，不要把某台机器的 `CODEX_HOME`、provider id 或 token 写进项目文档或提交到仓库。

## 3. 初始化数据库

```bash
make local-db-status
make local-migrate
make local-bootstrap
```

`local-migrate` 执行 `alembic upgrade head`；当前 head 是 `0106_unix_json_times`。新库从 squashed `0099_final_schema` 基线继续执行 0100-0106。停在已删除的 0001-0098 历史 revision 的旧库不能直接沿当前链升级：先备份，再重建，或在人工确认 schema 等价后 stamp。不要在未核对 schema 时直接 stamp。

初始化后检查实际 schema：

```bash
make local-schema-drift-check
```

输出应显示 `expected_revision` 为 `0106_unix_json_times` 且 `status` 为 `ready`。Alembic 只处理迁移中声明的变化；revision 已到 head 但仍有 drift 时，需要备份后重建或人工修复。

### 重建警告

以下命令是破坏性操作：

```bash
make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true
```

它会删除数据库连接所指向的**当前 schema 中的所有表**，不只删除 WebArchiver ORM 已知表，然后按当前 metadata 重建并写入 head revision。共享 schema 或含其他应用数据时不要运行。

## 4. 构建控制台（可选）

安装 Node.js/npm 后运行：

```bash
make frontend-build
```

`frontend/` 是 React 19 + TypeScript + Vite 源码，构建产物写入 `src/webarchiver/web/dist`。后端启动后会从根路径和 `/assets` 提供该产物；若目录尚未构建，根路径显示提示页，`/api` 和 `/health` 仍可用。

七个控制台页面、参数生效方式、脚本/LLM 审核和离线回放操作见
`docs/operator-console.md`。

前端开发与测试：

```bash
make frontend-dev   # Vite 默认监听 5173，并代理 /api 和 /health 到 8000
make frontend-test
```

## 5. 验证

```bash
make test
make local-readiness
make local-gate
```

默认单元测试不访问外网。需要第三方 live target 的 integration smoke 必须显式 opt in，例如设置 `WEBARCHIVER_LIVE_SMOKE=1`；其目标和凭据由 operator 自行选择。

`local-readiness` 区分数据库、存储、CLI provider 和治理状态。active 但未 review 的脚本可能产生 `needs_review`，这不等于 schema 故障。`local-gate` 是产品化检查，可能因尚未满足的 review 或隔离前提而失败。

### AI CLI 检查范围

```bash
make local-ai-status
make ai-smoke
```

`ai-status` 只确认所选 CLI 二进制是否在 `PATH`。`ai-smoke` 默认只运行 CLI 的 `--version`；它不验证 token、quota 或网络。真实 Site-AI 调用还应通过相应 preflight 和首次受治理生成来验证。

Site-AI agent 先在仓库外的 run-scoped draft 目录写入候选文件；验证通过后才由治理流程物化为 review/production package。不要把 agent 描述成直接向生产 package 目录写入。

## 6. 启动

```bash
make local-serve
```

默认监听 `0.0.0.0:8000`。检查：

```bash
curl http://localhost:8000/health
curl http://localhost:8000/api/readiness
```

也可以绕过 Make 直接启动；此时要自行加载 `.env.local`：

```bash
set -a
source .env.local
set +a
python3 -m webarchiver.main serve
```

## 常用目标

| target | 用途 |
|---|---|
| `make local-migrate` | 升级到 Alembic head |
| `make local-bootstrap` | 初始化 codebook 和默认调度配置 |
| `make local-schema-drift-check` | 比较 revision、ORM metadata 和实际 schema |
| `make local-readiness` | 输出数据库、AI、存储和治理 readiness |
| `make local-run-topic ARGS="..."` | 运行 seed、frontier、Site-AI 集成入口 |
| `make archive-url URL="..."` | 抓取单个 URL |
| `make replay-capture ID=<id> OUTPUT=<path>` | 从已保存证据渲染 capture |
| `make local-serve` | 加载 `.env.local` 并启动 API |
| `make frontend-build` | 构建 Operator Dashboard |

搜索是 metadata-only，不需要正文索引重建命令。仓库也没有 `postgres-up`、`app-up` 等 Compose targets；PostgreSQL 生命周期由本机服务管理。
