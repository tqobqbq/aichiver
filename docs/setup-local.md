# 本地开发环境（不用 Docker）

适用于 2026-05-26 之后的本地直装路径。Docker 配置仍然保留但不再是主流程。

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
WEBARCHIVER_ARTIFACT_STORAGE_BACKEND=local
WEBARCHIVER_ARTIFACT_STORAGE_LOCAL_PATH=.artifacts/storage
```

完整可配置项见 `.env.example`。

> 用 `.env.local` 而不是 `.env` 是为了避免 pydantic_settings 自动把 `.env`
> 注入到 pytest 测试里（会让 readiness contract 测试看到 `local_readiness_mode=True`
> 而 fail）。CLI / 服务进程通过 `set -a && source .env.local && set +a`
> 显式加载即可。Make 目标已经包装好（见 §8）。

## 4. Alembic migrations

应用全部 migrations：

```bash
export WEBARCHIVER_DATABASE_URL=postgresql+psycopg://webarchiver:webarchiver@localhost:5432/webarchiver
alembic upgrade head
alembic current   # 应该是 0097_add_artifact_storage_cost_allocation_rules
```

> 2026-05-26 修复：之前一批 migration 因为 PG 63 字符标识符上限失败，统一缩短了 28 个索引名。
> 缩写规则：`generated_site_crawler_payload_similarity_verifications` → `gscpsv`，
> `generated_site_crawler_payload_extraction_worker_leases` → `gscpewl`，等等。
> 见 `scripts/rename_long_pg_identifiers.py` 的 `RENAMES` map。
> 表名本身没有改，只改了索引/约束名。

## 5. 测试基线

```bash
make test    # env -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest -q
```

当前基线：3465 passed / 0 failed / 3 skipped（2026-05-26）。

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
| `make migrate` | alembic upgrade head |
| `make bootstrap` | 跑 `webarchiver bootstrap`：初始化默认 codebook、scheduler 配置等 |
| `make readiness` | 输出 readiness snapshot（含 db、AI、storage 检查） |
| `make local-serve` | 本地 readiness 模式启动 API |

注意 `make compose-config`、`make postgres-up`、`make app-up` 仍依赖 docker，本地路径不需要。
