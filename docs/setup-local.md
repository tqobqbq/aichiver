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
psql -W -h localhost -U webarchiver_app -d webarchiver -c "select 1;"
```

fresh 部署使用一个共同的 `NOLOGIN` owner。应用和 Site-AI data 是不同的 LOGIN
角色，但都以 `INHERIT` 继承 owner；宿主连接成功后在可信代码中 `SET ROLE`，所以
迁移、应用和 package 新建的对象始终归同一 owner。backend-control 角色不继承
owner；它拥有独立的私有控制 schema，并获得观察和终止 Site-AI backend 所需的
PostgreSQL 能力。app、data 和共同 owner 对该私有 schema 都没有权限。

若角色和数据库尚不存在，由 PostgreSQL 管理员一次性创建。角色 DDL 不应把密码
literal 留在 shell history、进程参数或文档中：

```bash
sudo -u postgres psql <<'SQL'
CREATE ROLE webarchiver_owner
  NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE webarchiver_app LOGIN INHERIT
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE webarchiver_site_ai_data LOGIN INHERIT
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE webarchiver_site_ai_control LOGIN INHERIT
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT webarchiver_owner TO webarchiver_app, webarchiver_site_ai_data
  WITH ADMIN FALSE, INHERIT TRUE, SET TRUE;
GRANT pg_monitor, pg_signal_backend TO webarchiver_site_ai_control;
CREATE DATABASE webarchiver OWNER webarchiver_owner;
REVOKE ALL ON DATABASE webarchiver FROM PUBLIC;
GRANT CONNECT ON DATABASE webarchiver
  TO webarchiver_app, webarchiver_site_ai_data, webarchiver_site_ai_control;
SQL

# 交互式为三个 LOGIN 设置各自独立的高熵、URL-safe 密码；输入不会回显。
sudo -u postgres psql
\password webarchiver_app
\password webarchiver_site_ai_data
\password webarchiver_site_ai_control
\quit

sudo -u postgres psql -d webarchiver <<'SQL'
ALTER SCHEMA public OWNER TO webarchiver_owner;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO webarchiver_owner;
CREATE SCHEMA webarchiver_control
  AUTHORIZATION webarchiver_site_ai_control;
REVOKE ALL ON SCHEMA webarchiver_control FROM PUBLIC;
SET ROLE webarchiver_site_ai_control;
CREATE TABLE webarchiver_control.execution_gate (
  id smallint PRIMARY KEY CHECK (id = 1),
  poisoned boolean NOT NULL,
  epoch bigint NOT NULL CHECK (epoch > 0)
);
REVOKE ALL ON TABLE webarchiver_control.execution_gate FROM PUBLIC;
INSERT INTO webarchiver_control.execution_gate (id, poisoned, epoch)
VALUES (1, false, 1);
RESET ROLE;
SQL
```

上面的 active seed 只允许出现在尚未运行过任何项目进程的 fresh provisioning。
此后 runtime 只通过持有全局独占门的 poison/recovery CAS 改变闩锁；不要用管理员
SQL 手工把 `poisoned` 改回 `false`。

不要把 app/data 设为 owner 本身，不要给 data 角色 `pg_*` 预定义角色、扩展函数
执行权或额外 role membership。启动 preflight 会以真实 data credential 验证
`session_user`、共同 owner、DDL/DML、rollback 和危险函数面，配置偏离会 fail closed。
`SET ROLE` 只由迁移、应用和 broker 的可信宿主代码执行；`ctx.db` 拒绝 package 发出的
`SET ROLE` / `RESET ROLE`，data URL、密码和已认证 connection 也绝不进入 package child。

## 2. 配置 `.env.local`

在仓库根目录创建 `.env.local` 并设置权限为 `0600`；不要改用 `.env`。Make
的本地目标会显式加载 `.env.local`，而 `.env` 可能被 `pydantic-settings`
自动带入测试进程。该文件已被 Git 忽略，不得提交或粘贴到日志中。

最小配置：

```ini
WEBARCHIVER_DATABASE_URL=postgresql+psycopg://webarchiver_app:app-password@localhost:5432/webarchiver
WEBARCHIVER_DATABASE_OWNER_ROLE=webarchiver_owner
WEBARCHIVER_SITE_AI_DATA_DATABASE_URL=postgresql+psycopg://webarchiver_site_ai_data:data-password@localhost:5432/webarchiver
WEBARCHIVER_SITE_AI_BACKEND_CONTROL_DATABASE_URL=postgresql+psycopg://webarchiver_site_ai_control:control-password@localhost:5432/webarchiver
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

`local-bootstrap` 是一次性、幂等且 storage-aware 的项目初始化：除了 codebook 与 active package
`0`，还会建立并核对 ArtifactFile `0`、空 Artifact `0` 和 1-byte NUL packfile `0`。三个存储
哨兵缺失或互相矛盾时 execution latch/readiness 会 fail closed；命令不会覆盖、截断或“修复”一个
已经提交但损坏的 packfile。

`local-migrate` 执行 `alembic upgrade head`；当前唯一 revision 和 head 都是
`0001_fresh_schema`。项目尚未投入运行，因此只支持创建 fresh database；没有旧 revision
upgrade、backfill、downgrade、stamp 等价或兼容读取路径。开发库结构不匹配时直接丢弃并按当前
baseline 重建，不要为旧 schema 补迁移。

初始化后检查实际 schema：

```bash
make local-schema-drift-check
```

输出应显示 `expected_revision` 为 `0001_fresh_schema` 且 `status` 为 `ready`。若 revision 已到
head 但仍有 drift，应重建尚未投入使用的开发库或修正 fresh metadata/baseline；不要增加旧库兼容
migration。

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

七个控制台页面、参数生效方式、Site-AI 审核和离线回放操作见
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

`local-readiness` 区分数据库、存储、CLI provider、package/workflow 和执行边界状态。存在 waiting apex、
updating package、unfinished recovery job 或不可建立的 production invocation boundary 都可能使治理检查
fail closed；这与 schema drift 是不同问题。`local-gate` 可能因尚未满足的 Git/release、review、cgroup、
broker 或隔离前提而失败。

### AI CLI 检查范围

```bash
make local-ai-status
make ai-smoke
```

`ai-status` 只确认所选 CLI 二进制是否在 `PATH`。`ai-smoke` 默认只运行 CLI 的 `--version`；它不验证 token、quota 或网络。真实 Site-AI 调用还应通过相应 preflight 和首次受治理生成来验证。

Site-AI agent 先在 bare Git 外的 job-scoped candidate 目录写入完整 package；静态检查和 rollback 型
`prepare + trial` 成功后冻结 digest并等待人工审核。只有人工接受才创建 accepted commit并导出 immutable
runtime release。不要把 agent 描述成直接写 production package、accepted ref或运行目录。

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
| `make local-bootstrap` | 初始化 codebook、active package `0` 与 Artifact/File/packfile 零号哨兵 |
| `make local-schema-drift-check` | 比较 revision、ORM metadata 和实际 schema |
| `make local-readiness` | 输出数据库、AI、存储和治理 readiness |
| `make local-run-topic ARGS="..."` | 运行 seed、frontier、Site-AI 集成入口 |
| `make archive-url URL="..."` | 抓取单个 URL |
| `make replay-capture ID=<id> OUTPUT=<path>` | 从已保存证据渲染 capture |
| `make local-serve` | 加载 `.env.local` 并启动 API |
| `make frontend-build` | 构建 Operator Dashboard |

搜索是 metadata-only，不需要正文索引重建命令。仓库也没有 `postgres-up`、`app-up` 等 Compose targets；PostgreSQL 生命周期由本机服务管理。
