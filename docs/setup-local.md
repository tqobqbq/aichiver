# 本地开发环境（不用 Docker）

适用于 2026-05-26 之后的本地直装路径。仓库不再保留 Dockerfile / docker-compose 作为运行入口；开发、迁移、测试和守护进程都走本机 Python、PostgreSQL 和 Make targets。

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
`0099_add_capture_search_document_search_vector`。新库直接执行这个迁移即可创建当前完整表结构。

```bash
export WEBARCHIVER_DATABASE_URL=postgresql+psycopg://webarchiver:webarchiver@localhost:5432/webarchiver
alembic upgrade head
alembic current   # 应该是 0099_add_capture_search_document_search_vector
```

> 2026-05-26 压缩：`migrations/versions/` 只保留
> `0099_add_capture_search_document_search_vector.py` 和 `__init__.py`；历史 `0001`-`0098`
> 增量文件已删除。已经停在旧历史 revision 的数据库不能直接用当前仓库继续增量升级；
> 本机开发环境应先备份数据，再重建库，或在人工确认 schema 已等价后 stamp 到 0099。
> 历史中为 PG 63 字符标识符上限做过的索引名缩短已经体现在当前 ORM / 最终 schema 中。

## 5. 测试基线

```bash
make test    # env -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest -q
```

当前基线：`make test` 通过（2026-05-26，migration squash 后已重新验证）。

## 5.1 Schema drift 快速排障

如果 `make local-readiness` 报 `capture_search_documents.search_vector does not exist`，
说明本机库的实际表结构和最终 schema baseline 不一致。

处理顺序：

```bash
alembic current
make local-migrate
alembic current   # 应该显示 0099_add_capture_search_document_search_vector (head)
make local-readiness
```

如果 `alembic current` 显示的是压缩前的旧 revision（例如 `0098_add_host_budget_state_adaptive_columns`），
当前仓库已经不再包含从该 revision 继续升级的历史链；本机环境优先重建库，保留数据时才考虑手工修正 schema 后再 `alembic stamp 0099_add_capture_search_document_search_vector`。

`readiness-snapshot` 现在会把这类搜索 schema drift 降级成 `search.schema.status=drift`
诊断，并给出 `action=make local-migrate`，不会让整条 readiness 命令直接崩掉。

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
| `make local-run-topic ARGS="--max-iterations 15 --max-seconds 240"` | 读取 `.env.local` 后运行三支柱集成入口 |
| `make local-serve` | 本地 readiness 模式启动 API |

仓库已移除 `make compose-config`、`make postgres-up`、`make app-up` 等 Docker targets。本机数据库需要由系统服务或你自己的进程管理。

## 9. 本机运行验证记录

2026-05-26 本机验证：

- migration history 已压缩为单个最终 schema migration
  `0099_add_capture_search_document_search_vector`；新库可一次性创建当前完整表结构。
- `make local-readiness` 可正常退出；当前状态因 4 个 active 但未 review 的脚本仍是
  `needs_review`，不是 schema 或 AI provider 故障。
- `make local-search-indexer ARGS="--max-ticks 1 --batch-size 50"` 可正常运行，
  单 tick 索引 50 条 capture search document。
- `make local-run-topic ARGS="--no-seed --no-extractor --max-iterations 1 --max-seconds 30"`
  可正常运行，frontier loop 单次 capture 成功。
- 完整链路命令
  `make local-run-topic ARGS="--max-iterations 3 --max-seconds 180 --extractor-top-apex 1 --extractor-min-captures 2"`
  已跑通 seed、frontier 和 AI extractor 三阶段；生成脚本写入本机 `scripts/generated/`
  并在 run `5` 中以 `all_trials_succeeded` 被 accepted。生成的 `.py` 是运行产物，不作为源码入库。
- `make replay-capture ID=62 OUTPUT=.artifacts/full-run-capture-62.html` 已验证保存后的
  capture 可回放渲染。
- `scheduler.robots.fetch_robots_txt()` 已提供可注入的 robots.txt 获取 helper；
  frontier 当前仍优先使用 `ApexDomain.notes_json["robots_txt_body"]` 中已缓存的 body
  做 allow/disallow、crawl-delay 和 request-rate 判断。
