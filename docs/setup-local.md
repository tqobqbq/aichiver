# 本地开发环境（不用 Docker）

支持路径是本机 Python 3.11+、PostgreSQL 18 和 Make targets。Node.js/npm 只在构建 operator console 或 package frontend
时需要；仓库不提供 Dockerfile 或 Compose 入口。

## 1. 安装依赖

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e ".[dev,playwright]"
python3 -m playwright install chromium
```

启动 PostgreSQL 18，并确认应用账号可连接：

```bash
pg_isready -h localhost -p 5432
psql -W -h localhost -U aichiver_app -d aichiver -c "select 1;"
```

fresh 部署可使用一个 `NOLOGIN` owner 和一个应用 LOGIN。可信 worker 使用同一个应用 DSN；没有 package 专用低权限数据
账号或控制账号，因为 package 是 fully trusted 应用代码。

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

用交互式 `\password aichiver_app` 设置密码，不把 secret 写进 shell history 或文档。应用账号需要完整项目服务权限；
这不是 package 权限隔离。

## 2. 配置 `.env.local`

在仓库根创建 mode `0600` 的 `.env.local`，不要提交：

```ini
AICHIVER_DATABASE_URL=postgresql+psycopg://aichiver_app:change-me@localhost:5432/aichiver
AICHIVER_DATABASE_OWNER_ROLE=aichiver_owner
AICHIVER_LOCAL_READINESS_MODE=true
AICHIVER_LOCAL_ARTIFACT_ROOT=.artifacts
AICHIVER_APP_ORIGIN=http://localhost:8000
AICHIVER_REPLAY_ORIGIN=http://replay.localhost:8000
AICHIVER_PACKAGE_RENDER_ORIGIN=http://package-render.localhost:8000
```

APP、replay 和 package-render 必须是三个不同 origin。反向代理必须保留 Host、scheme、raw path 和 query，不能解码或合并
嵌入 URL 的 `%2F`、`%23` 和 `//`。

Site-AI authoring generation plane 默认使用 Codex CLI；该选择同时影响 CLI/API 触发的生成与 authoring preflight，但不影响
DB-current/Package 0 execution：

```ini
AICHIVER_LLM_CLI_SANDBOX_PROVIDER=none
```

不要把CLI token、`CODEX_HOME`或provider私有配置无意义地复制进prompt、candidate、review payload或日志。Authoring invocation
直接把正式项目数据库的应用 DSN 以`AICHIVER_DATABASE_URL`交给受信模型，同时以`DATABASE_URL`提供同一连接的
libpq URL（例如`psql --dbname "$DATABASE_URL"`），并通过
`AICHIVER_ARTIFACT_PACKFILE_ROOT`、`AICHIVER_SOURCE_PATHS_JSON`和`AICHIVER_CANDIDATE_ROOT`提供原packfile根、当前源码输入与
普通candidate目录；真实network/proxy和shell/Python同样直接可用。无需配置authoring专用role、round-local数据库或自定义
Site-AI MCP；DSN仍不应进入candidate源码、review payload或普通日志。

## 3. 初始化 Fresh Database

```bash
make local-db-status
make local-migrate
make local-bootstrap
make local-schema-drift-check
```

`local-bootstrap` 幂等建立 codebook、active Package 0、ArtifactFile 0、空 Artifact 0 和 NUL packfile 0。当前只有
`0001_fresh_schema`；没有 upgrade/backfill/downgrade/stamp compatibility path。

migration 同时建立由 `aichiver_owner` 持有的 `aichiver_control` schema；bootstrap 在应用 control connection
显式 `SET ROLE aichiver_owner` 后初始化 execution latch。这里的独立 schema 只隔离项目数据与协调表的命名和 ACL，
不是 package 权限边界：fully trusted package 使用同一应用凭据，也能够取得 owner role。

重建未投入使用的开发 schema 是数据丢失操作：

```bash
make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true
```

命令删除目标 current schema 的全部表。不要对共享 schema 或含其他应用数据的数据库运行。

## 4. 构建与测试

```bash
make frontend-build
make frontend-test
make test
make local-readiness
make local-gate
```

PostgreSQL integration tests只使用一个显式管理入口`AICHIVER_TEST_POSTGRES_URL`。它必须属于专用的
`LOGIN CREATEDB CREATEROLE`测试角色；fixture只创建并删除由该角色拥有、名称严格匹配
`wa_test_<32位十六进制>`的隔离数据库。owner-role与execution-gate测试还会创建并回收严格命名的临时roles，因此需要
`CREATEROLE`。不要复用默认`NOCREATEDB NOCREATEROLE`的应用账号，也不要把应用数据库本身当作测试数据库：

```sql
CREATE ROLE aichiver_test LOGIN CREATEDB CREATEROLE
  NOSUPERUSER NOREPLICATION NOBYPASSRLS;
CREATE DATABASE aichiver_test OWNER aichiver_test;
REVOKE ALL ON DATABASE aichiver_test FROM PUBLIC;
```

用交互式`\password aichiver_test`设置密码，然后在未提交的`.env.local`中加入：

```ini
AICHIVER_TEST_POSTGRES_URL=postgresql+psycopg://aichiver_test:change-me@localhost:5432/aichiver_test
```

```bash
make test-integration
```

schema migration/readiness与其余数据库 integration test共用这一个入口，不再需要第二个测试 DSN。缺失 URL、连接失败或
缺少上述数据库/角色管理权限都会令显式 integration run 失败，不会以 skip 冒充通过。

operator console 源码位于 `frontend/`，构建产物位于 `src/aichiver/web/dist`。package frontend 在 authoring 阶段自行构建，
产物留在package candidate中，并由source根可选strict`frontend.json`声明`name/static_root`；activation从exact revision纯解析该
descriptor，再确定性物化revision-addressed browser bytes。descriptor缺失表示不注册frontend。

真实 PostgreSQL 与 live network tests 必须显式提供对应环境变量；live network测试的skip不是交付证据。readiness 分别返回
execution 的revision/bootstrap/frontier/current-source light硬门，以及 execution、configured-disabled learning、governance、authoring 四个 API
runtime slot；coordinator-only model/RPC/lane 不被 API readiness 穿透查询，当前 policy 也仍为 disabled。
authoring preflight/provider 失败不会把 execution 判为 unavailable。它不检查不存在的 runtime permission boundary。

`make local-readiness`和HTTP高频状态使用light采样，不扫描完整schema catalog，也不做storage deep probe；
`make local-gate`/`productization-gate`才运行deep schema与storage诊断，并复用同一次deep采样。

## 5. 启动

```bash
make local-serve
```

默认监听 `0.0.0.0:8000`：

```bash
curl http://localhost:8000/health
curl http://localhost:8000/api/readiness
```

前端开发：

```bash
make frontend-dev
```

也可以显式加载 `.env.local` 后运行 `python3 -m aichiver.main serve`。

API 进程只提供 HTTP surface，不运行 frontier/periodic coordinator，也不取得 coordinator leadership。另开进程运行常驻
coordinator：

```bash
python3 -m aichiver.main frontier-loop
```

`frontier-loop`会在 frontier 与到期 periodic task 之间轮转。`periodic-run`和`run-topic`是有界/组合入口；三者共用同一把
PostgreSQL session advisory lock，同一数据库不能并行启动。控制台没有 `run-next` 按钮，HTTP API 也不提供相应派发入口。

## 常用 Target

| target | 用途 |
|---|---|
| `make local-migrate` | 创建唯一 fresh schema |
| `make local-bootstrap` | 初始化 codebook、Package 0 和 storage sentinel |
| `make local-schema-drift-check` | 比较 revision、metadata 和实际 schema |
| `make local-readiness` | 输出数据库、存储、package/release 和调度 readiness |
| `make local-run-topic ARGS="..."` | 运行 seed/frontier/Site-AI 集成入口 |
| `make archive-url URL="..."` | 显式归档单个 URL |
| `make local-serve` | 加载本地配置并启动 API |
| `make frontend-build` | 构建 operator console |
