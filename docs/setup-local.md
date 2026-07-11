# 本地开发环境（不用 Docker）

适用于 2026-05-26 之后的本地直装路径。仓库不再保留 Dockerfile / docker-compose 作为运行入口；开发、迁移、测试和守护进程都走本机 Python、PostgreSQL 和 Make targets。

## 状态摘要

| 目标态 | 当前已落地 | 未落地 / 仍需验证 |
|---|---|---|
| 本机 Python + PostgreSQL 是唯一支持运行路径 | Make targets、`.env.local` 流程、Alembic final schema、local readiness/gate 已记录 | 已处于 `0099_final_schema` 但结构漂移的旧数据库必须先备份，再 reset/recreate；只有人工确认 schema 等价后才能 stamp |
| 默认测试不依赖外网或 live provider | `make test` 清理 provider env；AI smoke 和 gate 是显式命令；live-network smokes 已在 `tests/integration/` 中用 `WEBARCHIVER_LIVE_SMOKE=1` 显式启用 | 第三方 live targets 仍需 operator 自行选择验证 |
| 本地排障能快速区分 schema、secret、provider 问题 | `schema-drift-check`、readiness snapshot、AI status/smoke、productization gate 和 Operator Dashboard runtime/security 摘要已存在 | dashboard 还可继续增加更细的 package review drill-down |

## 1. PostgreSQL

确认本地 Postgres 已经启动并允许 `webarchiver/webarchiver` 登录：

```bash
pg_isready -h localhost -p 5432
PGPASSWORD=webarchiver psql -h localhost -U webarchiver -d webarchiver -c "select 1;"
```

如果还没有数据库：

```bash
sudo -u postgres psql -c "CREATE USER webarchiver WITH PASSWORD 'webarchiver';"
sudo -u postgres psql -c "CREATE DATABASE webarchiver OWNER webarchiver;"
```

## 2. Python 依赖

Python 3.11+（仓库已在 3.12 上验证）。系统级 Debian 12 需要 `--break-system-packages`：

```bash
python3 -m pip install --user --break-system-packages -e ".[dev]"
python3 -m pip install --user --break-system-packages playwright
python3 -m playwright install chromium
```

## 3. `.env.local`

最小可用配置（已在仓库根目录写入 `.env.local`，已加入 `.gitignore`）：

```ini
WEBARCHIVER_DATABASE_URL=postgresql+psycopg://webarchiver:webarchiver@localhost:5432/webarchiver
WEBARCHIVER_LOCAL_READINESS_MODE=true
WEBARCHIVER_CODEX_CONFIG_PATH=/root/.codex/config.toml
WEBARCHIVER_CODEX_PROVIDER_ID=aixj_vip1
WEBARCHIVER_AI_REQUEST_TIMEOUT_SECONDS=60
WEBARCHIVER_AI_CALLS_ENABLED=true
WEBARCHIVER_LOCAL_ARTIFACT_ROOT=.artifacts/storage
WEBARCHIVER_LOCAL_ARTIFACT_PACKFILE_MAX_BYTES=10737418240
```

完整可配置项见 `.env.example`。

> 用 `.env.local` 而不是 `.env` 是为了避免 pydantic_settings 自动把 `.env`
> 注入到 pytest 测试里（会让 readiness contract 测试看到 `local_readiness_mode=True`
> 而 fail）。CLI / 服务进程通过 `set -a && source .env.local && set +a`
> 显式加载即可。Make 目标已经包装好（见 §8）。

## 4. Alembic migrations

当前仓库已将历史 Alembic 链压缩成一个最终 schema migration：
`0099_final_schema`。新库直接执行这个迁移即可创建当前完整表结构。

```bash
export WEBARCHIVER_DATABASE_URL=postgresql+psycopg://webarchiver:webarchiver@localhost:5432/webarchiver
alembic upgrade head
alembic current   # 应该是 0099_final_schema
```

> 2026-05-26 压缩：`migrations/versions/` 只保留
> `0099_final_schema.py` 和 `__init__.py`；历史 `0001`-`0098`
> 增量文件已删除。已经停在旧历史 revision 的数据库不能直接用当前仓库继续增量升级；
> 本机开发环境应先备份数据，再重建库，或在人工确认 schema 已等价后 stamp 到 0099。
> 历史中为 PG 63 字符标识符上限做过的索引名缩短已经体现在当前 ORM / 最终 schema 中。
>
> `alembic current` 显示 `0099_final_schema` **不等于**实际表结构仍与当前 ORM 一致。仓库只有这一条 squashed revision；已经 stamp/执行过 0099 的数据库不会因为 0099 文件后来随 ORM 更新而再次执行，`alembic upgrade head` 此时也是 no-op。必须再运行 `make local-schema-drift-check`；只要结果不是 `ready`，就应备份后 reset/recreate。保留数据只能走人工 schema 修复并验证等价，不能靠重复执行 `alembic current` 或 `upgrade head`。

## 5. 测试基线

```bash
make test    # env -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest -q
```

当前基线：`make test` 通过（2026-05-26，migration squash 后已重新验证）。

## 5.1 Schema drift 快速排障

如果 `make local-readiness` 报缺表或缺列，说明本机库的实际表结构和最终 schema baseline 不一致。

处理顺序：

```bash
make local-schema-drift-check
make local-migrate
make local-schema-drift-check   # expected_revision 应该是 0099_final_schema，status 应该是 ready
make local-readiness
```

如果 drift check 显示压缩前的旧 revision，或者 revision 已是 `0099_final_schema` 但 status 仍不是 `ready`，当前单 revision 仓库都没有可继续应用的增量升级。后者运行 `make local-migrate` 也不会重放 0099。本机环境应优先备份数据后重建库：

```bash
make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true
```

保留数据时才考虑手工修正 schema 后再 `alembic stamp 0099_final_schema`。

搜索现在是 metadata-only，不依赖内容正文搜索表或 search-vector 列；不需要运行搜索索引重建任务。

## 6. 启动 API

```bash
python3 -m webarchiver.main serve    # 默认 0.0.0.0:8000
```

或者：

```bash
uvicorn webarchiver.api.app:create_app --factory --reload --port 8000
```

健康检查：

```bash
curl http://localhost:8000/api/readiness
```

## 7. AI provider

使用 `/root/.codex/config.toml` 里 `aixj_vip1` provider 提供的 gpt-5.5。
不需要导出 `OPENAI_API_KEY` 给 webarchiver；codex provider 自带 token。

验证：

```bash
make ai-status   # python3 -m webarchiver.main ai-provider-status
make ai-smoke    # 真实调一次，确认 token & quota 都可用
```

## 8. 常用 Make targets

| target | 用途 |
|---|---|
| `make test` | 跑测试（去掉 codex provider env，避免误用） |
| `make local-migrate` | 读取 `.env.local` 后执行 `alembic upgrade head` |
| `make local-bootstrap` | 读取 `.env.local` 后跑 `webarchiver bootstrap`：初始化默认 codebook、scheduler 配置等 |
| `make local-readiness` | 读取 `.env.local` 后输出本机 readiness snapshot（含 db、AI、storage 检查） |
| `make local-schema-drift-check` | 读取 `.env.local` 后输出 Alembic revision、ORM fingerprint、缺表/缺列/缺索引摘要 |
| `make local-reset-schema I_UNDERSTAND_DATA_LOSS=true BOOTSTRAP=true` | 显式确认后重建本机 schema，可选 bootstrap；会删除现有 WebArchiver 表数据 |
| `make local-run-topic ARGS="--max-iterations 15 --max-seconds 240"` | 读取 `.env.local` 后运行三支柱集成入口 |
| `make local-serve` | 本地 readiness 模式启动 API |

仓库已移除 `make compose-config`、`make postgres-up`、`make app-up` 等 Docker targets。本机数据库需要由系统服务或你自己的进程管理。

## 9. 本机运行验证要点

以下是本机链路验证时应确认的**持久事实**，不随单次 run 变化：

- migration history 已压缩为单个最终 schema migration `0099_final_schema`；新库可一次性
  创建当前完整表结构（重建库后用 `make local-schema-drift-check` 确认 status `ready`）。
- `make local-readiness` 因 active 但未 review 的脚本会报 `needs_review`；这是治理状态，
  不是 schema 或 AI provider 故障。
- 搜索为 metadata-only，不维护内容正文索引表，也没有本地内容搜索重建 target。
- `make local-run-topic` 覆盖 seed、frontier、AI 生成三阶段；生成的路由包脚本由 CLI agent
  直接写入受治理的包目录，是运行产物而非源码入库。
- `make replay-capture ID=<id> OUTPUT=<path>` 验证保存后的 capture 可回放渲染。
- robots.txt 处理已整体删除（2026-07 fast-feedback 重构的知情取舍）；准入侧的安全
  边界由 URL 硬门（本地地址/凭据/控制字符等）和 apex 状态门承担。
