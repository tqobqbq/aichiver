# Script-First Trial Staging MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the first working trial-staging control plane for route packages so unconfirmed packages can execute a bounded number of routed URLs into isolated PostgreSQL schemas and trial artifact namespaces before promotion.

**Architecture:** Keep the platform as a small entry kernel and route packages as the main capability unit. Trial packages receive real execution contexts, but their database writes land in isolated schemas and their artifact writes land under trial namespaces; promotion turns a trial schema into a trusted package schema and releases quota-blocked URLs. This MVP avoids copying trial data into production core capture tables by default.

**Tech Stack:** Python 3.11+, FastAPI, SQLAlchemy 2.x ORM, Alembic migrations, PostgreSQL schema/search-path behavior, pytest.

---

## File Structure

- Create `migrations/versions/0004_add_route_spec_bundles.py` as a no-op compatibility migration because `0005_add_domain_route_packages.py` already references this missing revision.
- Create `migrations/versions/0006_add_route_package_trial_staging.py` for trial-run and blocked-URL tables.
- Modify `src/webarchiver/db/enums.py` to add package trial status enums.
- Modify `src/webarchiver/db/models.py` to add `RoutePackageTrialRun` and `RoutePackageBlockedUrl`.
- Create `src/webarchiver/route_packages/trial_staging.py` for trial schema names, artifact namespaces, schema creation, core-table clone setup, search-path scoping, and schema promotion/rejection helpers.
- Modify `src/webarchiver/route_packages/repository.py` to load runtime package selections and trial-run rows.
- Modify `src/webarchiver/route_packages/registry.py` to store runtime selections with package id, folder id, and status instead of only folder id.
- Modify `src/webarchiver/route_packages/service.py` to create trial runs, enforce quota, promote/reject runs, and release blocked URLs.
- Modify `src/webarchiver/script_service.py` to execute trial packages through trial context and return blocked results when quota is exhausted.
- Modify `src/webarchiver/service.py` to serialize blocked trial results from `capture_url()`.
- Modify `src/webarchiver/api/routes_route_packages.py` to expose trial-run, promote, reject, and blocked-URL endpoints.
- Modify `docs/architecture.md`, `docs/requirements-and-framework.md`, `docs/security.md`, `docs/rollout.md`, and `docs/crawler-engine.md` to align the main docs with script-first trust promotion.
- Add tests under `tests/unit/` for models, migrations, staging service, route package service, registry selection, script execution, API endpoints, and docs.

## Scope Boundaries

This MVP implements the platform control plane for trial package staging. It does not build a final UI, distributed workers, selective row-level promotion, artifact namespace migration, or a permanent sandbox. Selective promotion is represented in the API shape and promotion policy, but this MVP implements `promote_all` by promoting the whole trial schema.

---

### Task 1: Repair Pytest Script Package Imports

**Files:**
- Modify: `pyproject.toml`
- Create: `tests/unit/test_scripts_package_import.py`

- [ ] **Step 1: Write the failing import regression test**

Create `tests/unit/test_scripts_package_import.py`:

```python
def test_repo_root_scripts_package_is_importable_under_pytest() -> None:
    import scripts

    assert scripts.__file__ is not None
    assert scripts.__file__.endswith("scripts/__init__.py")
```

- [ ] **Step 2: Run the focused test to verify it fails**

Run: `pytest tests/unit/test_scripts_package_import.py -v`

Expected: FAIL with `ModuleNotFoundError: No module named 'scripts'`.

- [ ] **Step 3: Add the repository root to pytest pythonpath**

Modify `[tool.pytest.ini_options]` in `pyproject.toml`:

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["src", "."]
addopts = "-q"
```

- [ ] **Step 4: Run the focused test to verify it passes**

Run: `pytest tests/unit/test_scripts_package_import.py -v`

Expected: PASS.

- [ ] **Step 5: Run the previously failing render-interpretation collection path**

Run: `pytest tests/unit/test_render_interpretation.py -v`

Expected: PASS or ordinary test failures from assertions, not `ModuleNotFoundError: No module named 'scripts'`.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml tests/unit/test_scripts_package_import.py
git commit -m "test: make scripts package importable under pytest"
```

---

### Task 2: Repair Alembic Revision Chain

**Files:**
- Create: `migrations/versions/0004_add_route_spec_bundles.py`
- Modify: `tests/unit/test_db_models.py`

- [ ] **Step 1: Write the failing migration-chain test**

Append this test to `tests/unit/test_db_models.py`:

```python
def test_route_spec_bundles_compatibility_migration_exists() -> None:
    migration = _load_migration("0004_add_route_spec_bundles.py")
    assert migration.revision == "0004_add_route_spec_bundles"
    assert migration.down_revision == "0003_scheduler_control_plane_cutover"
    assert callable(migration.upgrade)
    assert callable(migration.downgrade)
```

- [ ] **Step 2: Run the focused test to verify it fails**

Run: `pytest tests/unit/test_db_models.py::test_route_spec_bundles_compatibility_migration_exists -v`

Expected: FAIL with `FileNotFoundError` for `0004_add_route_spec_bundles.py`.

- [ ] **Step 3: Create the compatibility migration**

Create `migrations/versions/0004_add_route_spec_bundles.py`:

```python
"""Compatibility revision for removed route spec bundle experiment."""

revision = "0004_add_route_spec_bundles"
down_revision = "0003_scheduler_control_plane_cutover"
branch_labels = None
depends_on = None


def upgrade() -> None:
    return None


def downgrade() -> None:
    return None
```

- [ ] **Step 4: Run the focused test to verify it passes**

Run: `pytest tests/unit/test_db_models.py::test_route_spec_bundles_compatibility_migration_exists -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add migrations/versions/0004_add_route_spec_bundles.py tests/unit/test_db_models.py
git commit -m "chore: restore alembic route spec compatibility revision"
```

---

### Task 3: Add Trial Staging Models and Migration

**Files:**
- Create: `migrations/versions/0006_add_route_package_trial_staging.py`
- Modify: `src/webarchiver/db/enums.py`
- Modify: `src/webarchiver/db/models.py`
- Modify: `tests/unit/test_db_models.py`
- Create: `tests/unit/test_route_package_trial_models.py`

- [ ] **Step 1: Write failing model tests**

Create `tests/unit/test_route_package_trial_models.py`:

```python
from webarchiver.db.models import Base


def test_route_package_trial_runs_table_contract() -> None:
    table = Base.metadata.tables["route_package_trial_runs"]
    assert set(table.columns.keys()) == {
        "id",
        "package_id",
        "status",
        "schema_name",
        "artifact_namespace",
        "max_trial_urls",
        "executed_url_count",
        "promotion_policy",
        "promoted_schema_name",
        "review_note",
        "promoted_at",
        "rejected_at",
        "created_at",
        "updated_at",
    }
    assert "ix_rp_trial_runs_package_status" in {idx.name for idx in table.indexes}
    fk_targets = {str(fk.target_fullname) for fk in table.columns["package_id"].foreign_keys}
    assert fk_targets == {"domain_route_packages.id"}


def test_route_package_blocked_urls_table_contract() -> None:
    table = Base.metadata.tables["route_package_blocked_urls"]
    assert set(table.columns.keys()) == {
        "id",
        "package_id",
        "trial_run_id",
        "url",
        "status",
        "blocked_reason",
        "released_at",
        "created_at",
    }
    assert "ix_rp_blocked_urls_package_status" in {idx.name for idx in table.indexes}
    fk_targets = {str(fk.target_fullname) for fk in table.columns["package_id"].foreign_keys}
    assert "domain_route_packages.id" in fk_targets
    trial_fk_targets = {str(fk.target_fullname) for fk in table.columns["trial_run_id"].foreign_keys}
    assert "route_package_trial_runs.id" in trial_fk_targets
```

Append this migration metadata test to `tests/unit/test_db_models.py`:

```python
def test_route_package_trial_staging_migration_metadata() -> None:
    migration = _load_migration("0006_add_route_package_trial_staging.py")
    assert migration.revision == "0006_add_route_package_trial_staging"
    assert migration.down_revision == "0005_add_domain_route_packages"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/unit/test_route_package_trial_models.py tests/unit/test_db_models.py::test_route_package_trial_staging_migration_metadata -v`

Expected: FAIL because the models and migration do not exist.

- [ ] **Step 3: Add enum values**

Modify `src/webarchiver/db/enums.py` by adding these enum classes after `ScriptStatus`:

```python
class RoutePackageTrialStatus(str, Enum):
    RUNNING = "running"
    PROMOTED = "promoted"
    REJECTED = "rejected"


class RoutePackageBlockedUrlStatus(str, Enum):
    BLOCKED_TRIAL_QUOTA = "blocked_trial_quota"
    RELEASED = "released"
    FALLBACK = "fallback"
```

- [ ] **Step 4: Add ORM models**

Modify the import block in `src/webarchiver/db/models.py` to import the new enums:

```python
from webarchiver.db.enums import (
    BrowserSessionStatus,
    CaptureStatus,
    DdlMode,
    RoutePackageBlockedUrlStatus,
    RoutePackageTrialStatus,
    ScriptStatus,
    TriggerType,
)
```

Append these models after `DomainRoutePackage`:

```python
class RoutePackageTrialRun(TimestampMixin, Base):
    __tablename__ = "route_package_trial_runs"
    __table_args__ = (Index("ix_rp_trial_runs_package_status", "package_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    package_id: Mapped[int] = mapped_column(ForeignKey("domain_route_packages.id"), nullable=False, index=True)
    status: Mapped[RoutePackageTrialStatus] = mapped_column(
        Enum(RoutePackageTrialStatus, name="route_package_trial_status"),
        default=RoutePackageTrialStatus.RUNNING,
        nullable=False,
    )
    schema_name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    artifact_namespace: Mapped[str] = mapped_column(Text, nullable=False)
    max_trial_urls: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    executed_url_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    promotion_policy: Mapped[str] = mapped_column(String(32), default="promote_all", nullable=False)
    promoted_schema_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RoutePackageBlockedUrl(CreatedOnlyMixin, Base):
    __tablename__ = "route_package_blocked_urls"
    __table_args__ = (Index("ix_rp_blocked_urls_package_status", "package_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    package_id: Mapped[int] = mapped_column(ForeignKey("domain_route_packages.id"), nullable=False, index=True)
    trial_run_id: Mapped[int | None] = mapped_column(ForeignKey("route_package_trial_runs.id"), nullable=True, index=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[RoutePackageBlockedUrlStatus] = mapped_column(
        Enum(RoutePackageBlockedUrlStatus, name="route_package_blocked_url_status"),
        default=RoutePackageBlockedUrlStatus.BLOCKED_TRIAL_QUOTA,
        nullable=False,
    )
    blocked_reason: Mapped[str] = mapped_column(String(120), default="trial_quota_exhausted", nullable=False)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
```

- [ ] **Step 5: Add Alembic migration**

Create `migrations/versions/0006_add_route_package_trial_staging.py`:

```python
"""Add route package trial staging tables."""

from alembic import op
import sqlalchemy as sa

revision = "0006_add_route_package_trial_staging"
down_revision = "0005_add_domain_route_packages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    trial_status = sa.Enum("running", "promoted", "rejected", name="route_package_trial_status")
    blocked_status = sa.Enum("blocked_trial_quota", "released", "fallback", name="route_package_blocked_url_status")
    trial_status.create(op.get_bind(), checkfirst=True)
    blocked_status.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "route_package_trial_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("package_id", sa.Integer(), sa.ForeignKey("domain_route_packages.id"), nullable=False),
        sa.Column("status", trial_status, nullable=False, server_default="running"),
        sa.Column("schema_name", sa.String(length=255), nullable=False),
        sa.Column("artifact_namespace", sa.Text(), nullable=False),
        sa.Column("max_trial_urls", sa.Integer(), nullable=False, server_default="10"),
        sa.Column("executed_url_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("promotion_policy", sa.String(length=32), nullable=False, server_default="promote_all"),
        sa.Column("promoted_schema_name", sa.String(length=255), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_rp_trial_runs_package_status", "route_package_trial_runs", ["package_id", "status"])
    op.create_index("ix_route_package_trial_runs_package_id", "route_package_trial_runs", ["package_id"])
    op.create_unique_constraint("uq_rp_trial_runs_schema_name", "route_package_trial_runs", ["schema_name"])

    op.create_table(
        "route_package_blocked_urls",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("package_id", sa.Integer(), sa.ForeignKey("domain_route_packages.id"), nullable=False),
        sa.Column("trial_run_id", sa.Integer(), sa.ForeignKey("route_package_trial_runs.id"), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("status", blocked_status, nullable=False, server_default="blocked_trial_quota"),
        sa.Column("blocked_reason", sa.String(length=120), nullable=False, server_default="trial_quota_exhausted"),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_rp_blocked_urls_package_status", "route_package_blocked_urls", ["package_id", "status"])
    op.create_index("ix_route_package_blocked_urls_package_id", "route_package_blocked_urls", ["package_id"])
    op.create_index("ix_route_package_blocked_urls_trial_run_id", "route_package_blocked_urls", ["trial_run_id"])


def downgrade() -> None:
    op.drop_index("ix_route_package_blocked_urls_trial_run_id", table_name="route_package_blocked_urls")
    op.drop_index("ix_route_package_blocked_urls_package_id", table_name="route_package_blocked_urls")
    op.drop_index("ix_rp_blocked_urls_package_status", table_name="route_package_blocked_urls")
    op.drop_table("route_package_blocked_urls")

    op.drop_constraint("uq_rp_trial_runs_schema_name", "route_package_trial_runs", type_="unique")
    op.drop_index("ix_route_package_trial_runs_package_id", table_name="route_package_trial_runs")
    op.drop_index("ix_rp_trial_runs_package_status", table_name="route_package_trial_runs")
    op.drop_table("route_package_trial_runs")

    sa.Enum(name="route_package_blocked_url_status").drop(op.get_bind(), checkfirst=True)
    sa.Enum(name="route_package_trial_status").drop(op.get_bind(), checkfirst=True)
```

- [ ] **Step 6: Run focused tests**

Run: `pytest tests/unit/test_route_package_trial_models.py tests/unit/test_db_models.py::test_route_package_trial_staging_migration_metadata -v`

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add src/webarchiver/db/enums.py src/webarchiver/db/models.py migrations/versions/0006_add_route_package_trial_staging.py tests/unit/test_route_package_trial_models.py tests/unit/test_db_models.py
git commit -m "feat: add route package trial staging models"
```

---

### Task 4: Build Trial Staging Service

**Files:**
- Create: `src/webarchiver/route_packages/trial_staging.py`
- Create: `tests/unit/test_route_package_trial_staging.py`

- [ ] **Step 1: Write failing tests for deterministic names and SQL behavior**

Create `tests/unit/test_route_package_trial_staging.py`:

```python
from types import SimpleNamespace

from webarchiver.route_packages.trial_staging import (
    CORE_TRIAL_TABLES,
    RoutePackageTrialStaging,
    TrialExecutionContext,
)


class FakeDb:
    def __init__(self) -> None:
        self.executed: list[tuple[str, dict[str, object]]] = []

    def execute(self, statement, params=None):
        self.executed.append((str(statement), dict(params or {})))


def test_trial_schema_name_is_stable_and_safe() -> None:
    staging = RoutePackageTrialStaging()
    assert staging.schema_name(package_id=12, trial_run_id=34) == "trial_pkg_12_run_34"
    assert staging.promoted_schema_name(package_id=12, version=3) == "pkg_12_v3"
    assert staging.artifact_namespace(package_id=12, trial_run_id=34) == "trial-artifacts/12/34"


def test_create_trial_schema_creates_schema_and_core_table_clones() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.create_trial_schema(db, schema_name="trial_pkg_12_run_34")

    executed_sql = "\n".join(sql for sql, _params in db.executed)
    assert "CREATE SCHEMA IF NOT EXISTS trial_pkg_12_run_34" in executed_sql
    for table_name in CORE_TRIAL_TABLES:
        assert f"CREATE TABLE IF NOT EXISTS trial_pkg_12_run_34.{table_name}" in executed_sql
        assert f"LIKE public.{table_name}" in executed_sql


def test_trial_execution_context_sets_and_restores_search_path() -> None:
    db = FakeDb()
    context = TrialExecutionContext(db, schema_name="trial_pkg_12_run_34")

    with context:
        pass

    assert db.executed[0][0].startswith("SET LOCAL search_path TO trial_pkg_12_run_34, public")
    assert db.executed[-1][0] == "RESET search_path"


def test_promote_trial_schema_renames_schema() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.promote_schema(db, source_schema="trial_pkg_12_run_34", target_schema="pkg_12_v3")

    assert db.executed == [
        ("ALTER SCHEMA trial_pkg_12_run_34 RENAME TO pkg_12_v3", {}),
    ]


def test_reject_trial_schema_drops_schema() -> None:
    db = FakeDb()
    staging = RoutePackageTrialStaging()

    staging.drop_schema(db, schema_name="trial_pkg_12_run_34")

    assert db.executed == [
        ("DROP SCHEMA IF EXISTS trial_pkg_12_run_34 CASCADE", {}),
    ]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/unit/test_route_package_trial_staging.py -v`

Expected: FAIL with `ModuleNotFoundError: No module named 'webarchiver.route_packages.trial_staging'`.

- [ ] **Step 3: Implement staging service**

Create `src/webarchiver/route_packages/trial_staging.py`:

```python
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session


CORE_TRIAL_TABLES = (
    "apex_domains",
    "full_domains",
    "urls",
    "get_artifacts",
    "post_artifacts",
    "get_captures",
    "post_captures",
)


def _safe_identifier(value: str) -> str:
    if not value.replace("_", "").isalnum() or value[0].isdigit():
        raise ValueError(f"Unsafe SQL identifier: {value}")
    return value


@dataclass(slots=True)
class TrialExecutionContext:
    db: Session
    schema_name: str

    def __enter__(self) -> "TrialExecutionContext":
        schema = _safe_identifier(self.schema_name)
        self.db.execute(text(f"SET LOCAL search_path TO {schema}, public"))
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.db.execute(text("RESET search_path"))


class RoutePackageTrialStaging:
    def schema_name(self, *, package_id: int, trial_run_id: int) -> str:
        return f"trial_pkg_{package_id}_run_{trial_run_id}"

    def promoted_schema_name(self, *, package_id: int, version: int) -> str:
        return f"pkg_{package_id}_v{version}"

    def artifact_namespace(self, *, package_id: int, trial_run_id: int) -> str:
        return f"trial-artifacts/{package_id}/{trial_run_id}"

    def create_trial_schema(self, db: Session, *, schema_name: str) -> None:
        schema = _safe_identifier(schema_name)
        db.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
        for table_name in CORE_TRIAL_TABLES:
            table = _safe_identifier(table_name)
            db.execute(
                text(
                    f"CREATE TABLE IF NOT EXISTS {schema}.{table} "
                    f"(LIKE public.{table} INCLUDING DEFAULTS INCLUDING IDENTITY)"
                )
            )

    def execution_context(self, db: Session, *, schema_name: str) -> TrialExecutionContext:
        return TrialExecutionContext(db, schema_name=schema_name)

    def promote_schema(self, db: Session, *, source_schema: str, target_schema: str) -> None:
        source = _safe_identifier(source_schema)
        target = _safe_identifier(target_schema)
        db.execute(text(f"ALTER SCHEMA {source} RENAME TO {target}"))

    def drop_schema(self, db: Session, *, schema_name: str) -> None:
        schema = _safe_identifier(schema_name)
        db.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
```

- [ ] **Step 4: Run focused tests**

Run: `pytest tests/unit/test_route_package_trial_staging.py -v`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/route_packages/trial_staging.py tests/unit/test_route_package_trial_staging.py
git commit -m "feat: add route package trial staging service"
```

---

### Task 5: Add Runtime Package Selection and Trial Quota Service

**Files:**
- Modify: `src/webarchiver/route_packages/repository.py`
- Modify: `src/webarchiver/route_packages/registry.py`
- Modify: `src/webarchiver/route_packages/service.py`
- Modify: `tests/unit/test_route_package_repository.py`
- Modify: `tests/unit/test_route_package_registry.py`
- Modify: `tests/unit/test_route_package_service.py`

- [ ] **Step 1: Write failing repository and registry tests**

Append to `tests/unit/test_route_package_repository.py`:

```python
def test_load_runtime_map_prefers_trial_over_active_for_same_domain() -> None:
    db = MagicMock()
    active = MagicMock()
    active.id = 1
    active.apex_domain_id = 10
    active.folder_id = 100
    active.status = "active"
    active.version = 1
    trial = MagicMock()
    trial.id = 2
    trial.apex_domain_id = 10
    trial.folder_id = 200
    trial.status = "trial"
    trial.version = 2

    query = MagicMock()
    query.filter.return_value = query
    query.order_by.return_value = query
    query.all.return_value = [trial, active]
    db.query.return_value = query

    repo = RoutePackageRepository(db)
    result = repo.load_runtime_map()

    assert result[10].package_id == 2
    assert result[10].folder_id == 200
    assert result[10].status == "trial"
```

Append to `tests/unit/test_route_package_registry.py`:

```python
from webarchiver.route_packages.registry import RoutePackageSelection


def test_registry_resolves_runtime_selection() -> None:
    selection = RoutePackageSelection(package_id=5, folder_id=10, status="trial")
    registry = RoutePackageRegistry({3: selection})

    assert registry.resolve(3) == selection
    assert registry.resolve(99) is None
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/unit/test_route_package_repository.py::test_load_runtime_map_prefers_trial_over_active_for_same_domain tests/unit/test_route_package_registry.py::test_registry_resolves_runtime_selection -v`

Expected: FAIL because `load_runtime_map` and `RoutePackageSelection` do not exist.

- [ ] **Step 3: Implement runtime selection**

Modify `src/webarchiver/route_packages/registry.py`:

```python
from dataclasses import dataclass
from threading import RLock

from sqlalchemy.orm import Session

_instance: RoutePackageRegistry | None = None


@dataclass(frozen=True, slots=True)
class RoutePackageSelection:
    package_id: int
    folder_id: int
    status: str


class RoutePackageRegistry:
    def __init__(self, initial_map: dict[int, RoutePackageSelection] | None = None) -> None:
        self._map: dict[int, RoutePackageSelection] = dict(initial_map or {})
        self._lock = RLock()

    def resolve(self, apex_domain_id: int) -> RoutePackageSelection | None:
        with self._lock:
            return self._map.get(apex_domain_id)

    def reload(self, db: Session) -> None:
        from webarchiver.route_packages.repository import RoutePackageRepository

        repo = RoutePackageRepository(db)
        fresh_map = repo.load_runtime_map()
        with self._lock:
            self._map = fresh_map
```

Keep `_get_registry()` unchanged except for the type annotations already in the file.

Modify `src/webarchiver/route_packages/repository.py`:

```python
from webarchiver.route_packages.registry import RoutePackageSelection
```

Add this method inside `RoutePackageRepository`:

```python
    def load_runtime_map(self) -> dict[int, RoutePackageSelection]:
        rows = (
            self.db.query(DomainRoutePackage)
            .filter(DomainRoutePackage.status.in_(("trial", "active")))
            .order_by(
                DomainRoutePackage.apex_domain_id.asc(),
                DomainRoutePackage.status.desc(),
                DomainRoutePackage.version.desc(),
                DomainRoutePackage.id.asc(),
            )
            .all()
        )
        result: dict[int, RoutePackageSelection] = {}
        for row in rows:
            existing = result.get(row.apex_domain_id)
            if existing is not None and existing.status == "trial":
                continue
            if existing is not None and row.status != "trial":
                continue
            result[row.apex_domain_id] = RoutePackageSelection(
                package_id=row.id,
                folder_id=row.folder_id,
                status=row.status,
            )
        return result
```

Keep `load_active_map()` for existing tests and call sites.

- [ ] **Step 4: Write failing service quota tests**

Append to `tests/unit/test_route_package_service.py`:

```python
def test_start_trial_run_creates_running_trial_with_schema_and_namespace() -> None:
    from webarchiver.db.models import RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(id=5, status="draft", folder_id=1, version=2)
    query = MagicMock()
    query.filter.return_value.one.return_value = package
    db.query.return_value = query

    service = RoutePackageService()
    with patch("webarchiver.route_packages.service.RoutePackageTrialStaging") as staging_cls:
        staging = staging_cls.return_value
        staging.schema_name.return_value = "trial_pkg_5_run_1"
        staging.artifact_namespace.return_value = "trial-artifacts/5/1"

        def fake_flush():
            added = db.add.call_args.args[0]
            added.id = 1

        db.flush.side_effect = fake_flush
        result = service.start_trial_run(db, package_id=5, max_trial_urls=3)

    assert isinstance(result, RoutePackageTrialRun)
    assert package.status == "trial"
    assert result.package_id == 5
    assert result.max_trial_urls == 3
    assert result.schema_name == "trial_pkg_5_run_1"
    assert result.artifact_namespace == "trial-artifacts/5/1"
    staging.create_trial_schema.assert_called_once_with(db, schema_name="trial_pkg_5_run_1")
    db.commit.assert_called_once()


def test_claim_trial_execution_blocks_when_quota_is_exhausted() -> None:
    from webarchiver.db.models import RoutePackageBlockedUrl, RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(id=5, status="trial")
    trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status="running",
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=2,
    )

    package_query = MagicMock()
    package_query.filter.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.order_by.return_value.first.return_value = trial
    db.query.side_effect = [package_query, trial_query]

    service = RoutePackageService()
    result = service.claim_trial_execution(db, package_id=5, url="https://example.com/a")

    assert result.allowed is False
    assert result.blocked_url is not None
    assert isinstance(result.blocked_url, RoutePackageBlockedUrl)
    assert result.blocked_url.url == "https://example.com/a"
    assert result.blocked_url.trial_run_id == 9
    db.add.assert_called_once()
    db.commit.assert_called_once()
```

- [ ] **Step 5: Run service tests to verify they fail**

Run: `pytest tests/unit/test_route_package_service.py::test_start_trial_run_creates_running_trial_with_schema_and_namespace tests/unit/test_route_package_service.py::test_claim_trial_execution_blocks_when_quota_is_exhausted -v`

Expected: FAIL because `start_trial_run` and `claim_trial_execution` do not exist.

- [ ] **Step 6: Implement service quota methods**

Modify imports in `src/webarchiver/route_packages/service.py`:

```python
from dataclasses import dataclass

from webarchiver.db.enums import RoutePackageBlockedUrlStatus, RoutePackageTrialStatus
from webarchiver.db.models import DomainRoutePackage, RoutePackageBlockedUrl, RoutePackageTrialRun
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
```

Add this dataclass above `RoutePackageService`:

```python
@dataclass(slots=True)
class TrialExecutionClaim:
    allowed: bool
    trial_run: RoutePackageTrialRun | None
    blocked_url: RoutePackageBlockedUrl | None = None
```

Add these methods inside `RoutePackageService`:

```python
    def start_trial_run(self, db: Session, package_id: int, *, max_trial_urls: int = 10) -> RoutePackageTrialRun:
        package = db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        if package.status not in {"draft", "reviewed", "trial"}:
            raise RoutePackageServiceError(f"Package {package_id} has status '{package.status}', expected draft, reviewed, or trial")
        package.status = "trial"
        trial_run = RoutePackageTrialRun(
            package_id=package.id,
            status=RoutePackageTrialStatus.RUNNING,
            schema_name="pending",
            artifact_namespace="pending",
            max_trial_urls=max_trial_urls,
            executed_url_count=0,
            promotion_policy="promote_all",
        )
        db.add(trial_run)
        db.flush()
        staging = RoutePackageTrialStaging()
        trial_run.schema_name = staging.schema_name(package_id=package.id, trial_run_id=trial_run.id)
        trial_run.artifact_namespace = staging.artifact_namespace(package_id=package.id, trial_run_id=trial_run.id)
        staging.create_trial_schema(db, schema_name=trial_run.schema_name)
        db.commit()
        db.refresh(trial_run)
        return trial_run

    def get_running_trial_run(self, db: Session, package_id: int) -> RoutePackageTrialRun | None:
        return (
            db.query(RoutePackageTrialRun)
            .filter(
                RoutePackageTrialRun.package_id == package_id,
                RoutePackageTrialRun.status == RoutePackageTrialStatus.RUNNING,
            )
            .order_by(RoutePackageTrialRun.id.desc())
            .first()
        )

    def claim_trial_execution(self, db: Session, *, package_id: int, url: str) -> TrialExecutionClaim:
        db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        trial_run = self.get_running_trial_run(db, package_id)
        if trial_run is None:
            trial_run = self.start_trial_run(db, package_id, max_trial_urls=10)
        if trial_run.executed_url_count >= trial_run.max_trial_urls:
            blocked = RoutePackageBlockedUrl(
                package_id=package_id,
                trial_run_id=trial_run.id,
                url=url,
                status=RoutePackageBlockedUrlStatus.BLOCKED_TRIAL_QUOTA,
                blocked_reason="trial_quota_exhausted",
            )
            db.add(blocked)
            db.commit()
            return TrialExecutionClaim(allowed=False, trial_run=trial_run, blocked_url=blocked)
        trial_run.executed_url_count += 1
        db.commit()
        db.refresh(trial_run)
        return TrialExecutionClaim(allowed=True, trial_run=trial_run)
```

- [ ] **Step 7: Run focused tests**

Run: `pytest tests/unit/test_route_package_repository.py::test_load_runtime_map_prefers_trial_over_active_for_same_domain tests/unit/test_route_package_registry.py::test_registry_resolves_runtime_selection tests/unit/test_route_package_service.py::test_start_trial_run_creates_running_trial_with_schema_and_namespace tests/unit/test_route_package_service.py::test_claim_trial_execution_blocks_when_quota_is_exhausted -v`

Expected: PASS.

- [ ] **Step 8: Run existing route package tests**

Run: `pytest tests/unit/test_route_package_repository.py tests/unit/test_route_package_registry.py tests/unit/test_route_package_service.py tests/unit/test_route_packages_api.py tests/unit/test_route_package_e2e.py -v`

Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add src/webarchiver/route_packages/repository.py src/webarchiver/route_packages/registry.py src/webarchiver/route_packages/service.py tests/unit/test_route_package_repository.py tests/unit/test_route_package_registry.py tests/unit/test_route_package_service.py
git commit -m "feat: add route package trial quota control"
```

---

### Task 6: Execute Trial Packages in Trial Context

**Files:**
- Modify: `src/webarchiver/script_service.py`
- Modify: `src/webarchiver/service.py`
- Modify: `tests/unit/test_script_service.py`
- Modify: `tests/unit/test_service.py`

- [ ] **Step 1: Write failing script execution tests**

Append to `tests/unit/test_script_service.py`:

```python
def test_execute_url_blocks_trial_package_when_quota_is_exhausted(monkeypatch) -> None:
    from webarchiver.script_service import TrialBlockedResult

    service = ScriptExecutionService()
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    db.query.return_value = apex_query

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    monkeypatch.setattr("webarchiver.script_service._get_registry", lambda: fake_registry)

    claim = SimpleNamespace(allowed=False, trial_run=SimpleNamespace(id=9), blocked_url=SimpleNamespace(id=11, url="https://example.com/a"))
    service.route_package_service = MagicMock()
    service.route_package_service.claim_trial_execution.return_value = claim

    result = service.execute_url(db, "https://example.com/a")

    assert isinstance(result, TrialBlockedResult)
    assert result.package_id == 5
    assert result.trial_run_id == 9
    assert result.blocked_url_id == 11
    assert result.reason == "trial_quota_exhausted"


def test_execute_url_runs_trial_package_inside_trial_search_path(monkeypatch) -> None:
    service = ScriptExecutionService()
    db = MagicMock()
    apex_domain = SimpleNamespace(id=7, apex_hostname="example.com")
    apex_query = MagicMock()
    apex_query.filter.return_value.one_or_none.return_value = apex_domain
    script = SimpleNamespace(id=42, script_path="/scripts/10/capture.py")
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db.query.side_effect = [apex_query, script_query]

    selection = SimpleNamespace(package_id=5, folder_id=10, status="trial")
    fake_registry = MagicMock()
    fake_registry.resolve.return_value = selection
    monkeypatch.setattr("webarchiver.script_service._get_registry", lambda: fake_registry)

    fake_router = MagicMock()
    fake_router.route_url.return_value = "/scripts/10/capture.py"
    monkeypatch.setattr("webarchiver.script_service.load_script_module", MagicMock(return_value=fake_router))

    claim = SimpleNamespace(
        allowed=True,
        trial_run=SimpleNamespace(id=9, schema_name="trial_pkg_5_run_9", artifact_namespace="trial-artifacts/5/9"),
        blocked_url=None,
    )
    service.route_package_service = MagicMock()
    service.route_package_service.claim_trial_execution.return_value = claim

    entered: list[str] = []

    class FakeContext:
        def __enter__(self):
            entered.append("enter")
            return self

        def __exit__(self, exc_type, exc, tb):
            entered.append("exit")

    service.trial_staging = MagicMock()
    service.trial_staging.execution_context.return_value = FakeContext()

    expected = object()
    monkeypatch.setattr(service, "execute_with_script", MagicMock(return_value=expected))

    result = service.execute_url(db, "https://example.com/a")

    assert result is expected
    assert entered == ["enter", "exit"]
    service.trial_staging.execution_context.assert_called_once_with(db, schema_name="trial_pkg_5_run_9")
    service.execute_with_script.assert_called_once_with(db, url="https://example.com/a", script_id=42)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/unit/test_script_service.py::test_execute_url_blocks_trial_package_when_quota_is_exhausted tests/unit/test_script_service.py::test_execute_url_runs_trial_package_inside_trial_search_path -v`

Expected: FAIL because `TrialBlockedResult`, `route_package_service`, and trial execution handling do not exist.

- [ ] **Step 3: Implement trial execution result and service wiring**

Modify `src/webarchiver/script_service.py` imports:

```python
from webarchiver.route_packages.service import RoutePackageService
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
```

Add this dataclass after `ScriptExecutionResult`:

```python
@dataclass(slots=True)
class TrialBlockedResult:
    package_id: int
    trial_run_id: int
    blocked_url_id: int
    url: str
    reason: str = "trial_quota_exhausted"
```

Modify `ScriptExecutionService.__init__`:

```python
    def __init__(self) -> None:
        self.route_package_service = RoutePackageService()
        self.trial_staging = RoutePackageTrialStaging()
```

Change the signature:

```python
    def execute_url(self, db: Session, url: str) -> ScriptExecutionResult | TrialBlockedResult:
```

Inside the route-package branch, replace the existing folder-id handling with:

```python
            selection = _get_registry().resolve(apex_row.id)
            if selection is not None:
                if selection.status == "trial":
                    claim = self.route_package_service.claim_trial_execution(
                        db,
                        package_id=selection.package_id,
                        url=url,
                    )
                    if not claim.allowed:
                        return TrialBlockedResult(
                            package_id=selection.package_id,
                            trial_run_id=claim.trial_run.id if claim.trial_run else 0,
                            blocked_url_id=claim.blocked_url.id if claim.blocked_url else 0,
                            url=url,
                        )
                router_path = str(SCRIPT_ROOT / str(selection.folder_id) / "router.py")
                router_mod = load_script_module(router_path)
                script_path = router_mod.route_url(url)
                script = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
                if script is None:
                    raise ScriptNotFoundError(f"Script not registered for path: {script_path}")
                if selection.status == "trial":
                    with self.trial_staging.execution_context(db, schema_name=claim.trial_run.schema_name):
                        return self.execute_with_script(db, url=url, script_id=script.id)
                return self.execute_with_script(db, url=url, script_id=script.id)
```

- [ ] **Step 4: Write failing service serialization test**

Append to `tests/unit/test_service.py`:

```python
def test_capture_url_serializes_trial_blocked_result() -> None:
    from webarchiver.script_service import TrialBlockedResult

    db = MagicMock()
    service = ArchiveService()
    service.script_execution = MagicMock()
    service.script_execution.execute_url.return_value = TrialBlockedResult(
        package_id=5,
        trial_run_id=9,
        blocked_url_id=11,
        url="https://example.com/a",
    )

    result = service.capture_url(db, url="https://example.com/a")

    assert result == {
        "url": "https://example.com/a",
        "status": "blocked_trial_quota",
        "package_id": 5,
        "trial_run_id": 9,
        "blocked_url_id": 11,
        "reason": "trial_quota_exhausted",
    }
```

- [ ] **Step 5: Run service serialization test to verify it fails**

Run: `pytest tests/unit/test_service.py::test_capture_url_serializes_trial_blocked_result -v`

Expected: FAIL because `ArchiveService.capture_url()` assumes capture results.

- [ ] **Step 6: Implement blocked result serialization**

Modify imports in `src/webarchiver/service.py`:

```python
from webarchiver.script_service import ScriptExecutionService, TrialBlockedResult
```

Modify `capture_url()`:

```python
    def capture_url(self, db: Session, url: str) -> dict[str, object]:
        result = self.script_execution.execute_url(db, url=url)
        if isinstance(result, TrialBlockedResult):
            return {
                "url": url,
                "status": "blocked_trial_quota",
                "package_id": result.package_id,
                "trial_run_id": result.trial_run_id,
                "blocked_url_id": result.blocked_url_id,
                "reason": result.reason,
            }
        return {
            "url": url,
            "script_path": result.script_path,
            "script_id": result.script_id,
            "capture_id": result.capture_id,
            "capture_kind": result.capture_kind,
            "result": result.result or {},
        }
```

- [ ] **Step 7: Run focused tests**

Run: `pytest tests/unit/test_script_service.py::test_execute_url_blocks_trial_package_when_quota_is_exhausted tests/unit/test_script_service.py::test_execute_url_runs_trial_package_inside_trial_search_path tests/unit/test_service.py::test_capture_url_serializes_trial_blocked_result -v`

Expected: PASS.

- [ ] **Step 8: Run service regression tests**

Run: `pytest tests/unit/test_script_service.py tests/unit/test_service.py tests/unit/test_route_package_e2e.py -v`

Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add src/webarchiver/script_service.py src/webarchiver/service.py tests/unit/test_script_service.py tests/unit/test_service.py
git commit -m "feat: execute trial route packages in staging context"
```

---

### Task 7: Add Trial Promotion, Rejection, Blocked URL Release, and API

**Files:**
- Modify: `src/webarchiver/route_packages/service.py`
- Modify: `src/webarchiver/api/routes_route_packages.py`
- Modify: `tests/unit/test_route_package_service.py`
- Modify: `tests/unit/test_routes_route_packages.py` if present, otherwise modify `tests/unit/test_route_packages_api.py`

- [ ] **Step 1: Write failing promotion and rejection service tests**

Append to `tests/unit/test_route_package_service.py`:

```python
def test_promote_trial_run_renames_schema_and_releases_blocked_urls() -> None:
    from webarchiver.db.enums import RoutePackageBlockedUrlStatus, RoutePackageTrialStatus
    from webarchiver.db.models import RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(id=5, status="trial", version=2)
    trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status=RoutePackageTrialStatus.RUNNING,
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=2,
    )
    package_query = MagicMock()
    package_query.filter.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.one.return_value = trial
    blocked_query = MagicMock()
    blocked_query.filter.return_value.update.return_value = 2
    db.query.side_effect = [package_query, trial_query, blocked_query]

    service = RoutePackageService()
    with patch("webarchiver.route_packages.service.RoutePackageTrialStaging") as staging_cls:
        staging = staging_cls.return_value
        staging.promoted_schema_name.return_value = "pkg_5_v2"
        result = service.promote_trial_run(db, package_id=5, trial_run_id=9, review_note="accepted")

    assert result is trial
    assert package.status == "active"
    assert trial.status is RoutePackageTrialStatus.PROMOTED
    assert trial.promoted_schema_name == "pkg_5_v2"
    assert trial.review_note == "accepted"
    staging.promote_schema.assert_called_once_with(
        db,
        source_schema="trial_pkg_5_run_9",
        target_schema="pkg_5_v2",
    )
    blocked_query.filter.return_value.update.assert_called_once()
    update_values = blocked_query.filter.return_value.update.call_args.args[0]
    assert update_values["status"] is RoutePackageBlockedUrlStatus.RELEASED
    db.commit.assert_called_once()


def test_reject_trial_run_drops_schema_and_marks_package_rejected() -> None:
    from webarchiver.db.enums import RoutePackageTrialStatus
    from webarchiver.db.models import RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(id=5, status="trial")
    trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status=RoutePackageTrialStatus.RUNNING,
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=1,
    )
    package_query = MagicMock()
    package_query.filter.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.one.return_value = trial
    db.query.side_effect = [package_query, trial_query]

    service = RoutePackageService()
    with patch("webarchiver.route_packages.service.RoutePackageTrialStaging") as staging_cls:
        staging = staging_cls.return_value
        result = service.reject_trial_run(db, package_id=5, trial_run_id=9, review_note="bad output")

    assert result is trial
    assert package.status == "rejected"
    assert trial.status is RoutePackageTrialStatus.REJECTED
    assert trial.review_note == "bad output"
    staging.drop_schema.assert_called_once_with(db, schema_name="trial_pkg_5_run_9")
    db.commit.assert_called_once()
```

- [ ] **Step 2: Run promotion tests to verify they fail**

Run: `pytest tests/unit/test_route_package_service.py::test_promote_trial_run_renames_schema_and_releases_blocked_urls tests/unit/test_route_package_service.py::test_reject_trial_run_drops_schema_and_marks_package_rejected -v`

Expected: FAIL because `promote_trial_run` and `reject_trial_run` do not exist.

- [ ] **Step 3: Implement promotion and rejection**

Add these imports in `src/webarchiver/route_packages/service.py`:

```python
from sqlalchemy import func
```

Add these methods inside `RoutePackageService`:

```python
    def promote_trial_run(
        self,
        db: Session,
        *,
        package_id: int,
        trial_run_id: int,
        review_note: str | None,
    ) -> RoutePackageTrialRun:
        package = db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        trial_run = (
            db.query(RoutePackageTrialRun)
            .filter(
                RoutePackageTrialRun.id == trial_run_id,
                RoutePackageTrialRun.package_id == package_id,
            )
            .one()
        )
        if trial_run.status is not RoutePackageTrialStatus.RUNNING:
            raise RoutePackageServiceError(f"Trial run {trial_run_id} has status '{trial_run.status.value}', expected running")
        staging = RoutePackageTrialStaging()
        target_schema = staging.promoted_schema_name(package_id=package.id, version=package.version)
        staging.promote_schema(db, source_schema=trial_run.schema_name, target_schema=target_schema)
        now = datetime.now(UTC)
        package.status = "active"
        package.reviewed_at = now
        package.review_note = review_note
        package.enabled_at = now
        package.disabled_at = None
        trial_run.status = RoutePackageTrialStatus.PROMOTED
        trial_run.promoted_schema_name = target_schema
        trial_run.review_note = review_note
        trial_run.promoted_at = now
        (
            db.query(RoutePackageBlockedUrl)
            .filter(
                RoutePackageBlockedUrl.package_id == package_id,
                RoutePackageBlockedUrl.status == RoutePackageBlockedUrlStatus.BLOCKED_TRIAL_QUOTA,
            )
            .update(
                {
                    "status": RoutePackageBlockedUrlStatus.RELEASED,
                    "released_at": now,
                },
                synchronize_session=False,
            )
        )
        db.commit()
        db.refresh(trial_run)
        return trial_run

    def reject_trial_run(
        self,
        db: Session,
        *,
        package_id: int,
        trial_run_id: int,
        review_note: str | None,
    ) -> RoutePackageTrialRun:
        package = db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        trial_run = (
            db.query(RoutePackageTrialRun)
            .filter(
                RoutePackageTrialRun.id == trial_run_id,
                RoutePackageTrialRun.package_id == package_id,
            )
            .one()
        )
        if trial_run.status is not RoutePackageTrialStatus.RUNNING:
            raise RoutePackageServiceError(f"Trial run {trial_run_id} has status '{trial_run.status.value}', expected running")
        RoutePackageTrialStaging().drop_schema(db, schema_name=trial_run.schema_name)
        package.status = "rejected"
        trial_run.status = RoutePackageTrialStatus.REJECTED
        trial_run.review_note = review_note
        trial_run.rejected_at = datetime.now(UTC)
        db.commit()
        db.refresh(trial_run)
        return trial_run
```

- [ ] **Step 4: Write failing API tests**

Append to `tests/unit/test_route_packages_api.py`:

```python
class TestTrialRunEndpoints:
    def test_start_trial_run_calls_service(self):
        from webarchiver.api.routes_route_packages import start_trial_run, TrialRunRequest

        trial = SimpleNamespace(
            id=9,
            package_id=5,
            status=SimpleNamespace(value="running"),
            schema_name="trial_pkg_5_run_9",
            artifact_namespace="trial-artifacts/5/9",
            max_trial_urls=3,
            executed_url_count=0,
            promotion_policy="promote_all",
            promoted_schema_name=None,
            review_note=None,
            promoted_at=None,
            rejected_at=None,
            created_at=datetime(2026, 4, 25, 12, 0, 0, tzinfo=UTC),
            updated_at=datetime(2026, 4, 25, 12, 0, 0, tzinfo=UTC),
        )
        mock_db = MagicMock()
        with patch("webarchiver.api.routes_route_packages._service") as mock_svc:
            mock_svc.start_trial_run.return_value = trial
            result = start_trial_run(package_id=5, body=TrialRunRequest(max_trial_urls=3), db=mock_db)

        assert result["id"] == 9
        assert result["status"] == "running"
        mock_svc.start_trial_run.assert_called_once_with(mock_db, 5, max_trial_urls=3)

    def test_promote_trial_run_calls_service_and_reloads_registry(self):
        from webarchiver.api.routes_route_packages import promote_trial_run, TrialReviewRequest

        trial = SimpleNamespace(
            id=9,
            package_id=5,
            status=SimpleNamespace(value="promoted"),
            schema_name="trial_pkg_5_run_9",
            artifact_namespace="trial-artifacts/5/9",
            max_trial_urls=3,
            executed_url_count=3,
            promotion_policy="promote_all",
            promoted_schema_name="pkg_5_v1",
            review_note="accepted",
            promoted_at=datetime(2026, 4, 25, 13, 0, 0, tzinfo=UTC),
            rejected_at=None,
            created_at=datetime(2026, 4, 25, 12, 0, 0, tzinfo=UTC),
            updated_at=datetime(2026, 4, 25, 13, 0, 0, tzinfo=UTC),
        )
        mock_db = MagicMock()
        with patch("webarchiver.api.routes_route_packages._service") as mock_svc, patch(
            "webarchiver.api.routes_route_packages._get_registry"
        ) as mock_get_registry:
            mock_svc.promote_trial_run.return_value = trial
            result = promote_trial_run(
                package_id=5,
                trial_run_id=9,
                body=TrialReviewRequest(review_note="accepted"),
                db=mock_db,
            )

        assert result["status"] == "promoted"
        assert result["promoted_schema_name"] == "pkg_5_v1"
        mock_svc.promote_trial_run.assert_called_once_with(mock_db, package_id=5, trial_run_id=9, review_note="accepted")
        mock_get_registry.return_value.reload.assert_called_once_with(mock_db)
```

- [ ] **Step 5: Run API tests to verify they fail**

Run: `pytest tests/unit/test_route_packages_api.py::TestTrialRunEndpoints -v`

Expected: FAIL because the endpoint functions and request models do not exist.

- [ ] **Step 6: Implement API serializers and endpoints**

Modify `src/webarchiver/api/routes_route_packages.py` imports:

```python
from webarchiver.db.enums import RoutePackageBlockedUrlStatus
from webarchiver.db.models import DomainRoutePackage, RoutePackageBlockedUrl, RoutePackageTrialRun
```

Add request models:

```python
class TrialRunRequest(BaseModel):
    max_trial_urls: int = 10


class TrialReviewRequest(BaseModel):
    review_note: str | None = None
```

Add serializer:

```python
def _serialize_trial_run(run: RoutePackageTrialRun) -> dict:
    status = getattr(run.status, "value", run.status)
    return {
        "id": run.id,
        "package_id": run.package_id,
        "status": status,
        "schema_name": run.schema_name,
        "artifact_namespace": run.artifact_namespace,
        "max_trial_urls": run.max_trial_urls,
        "executed_url_count": run.executed_url_count,
        "promotion_policy": run.promotion_policy,
        "promoted_schema_name": run.promoted_schema_name,
        "review_note": run.review_note,
        "promoted_at": run.promoted_at.isoformat() if run.promoted_at is not None else None,
        "rejected_at": run.rejected_at.isoformat() if run.rejected_at is not None else None,
        "created_at": run.created_at.isoformat() if run.created_at is not None else None,
        "updated_at": run.updated_at.isoformat() if run.updated_at is not None else None,
    }
```

Add endpoints:

```python
@router.post("/{package_id}/trial-runs")
def start_trial_run(package_id: int, body: TrialRunRequest, db: Session = Depends(db_session)) -> dict:
    run = _service.start_trial_run(db, package_id, max_trial_urls=body.max_trial_urls)
    _get_registry().reload(db)
    return _serialize_trial_run(run)


@router.post("/{package_id}/trial-runs/{trial_run_id}/promote")
def promote_trial_run(
    package_id: int,
    trial_run_id: int,
    body: TrialReviewRequest | None = None,
    db: Session = Depends(db_session),
) -> dict:
    note = body.review_note if body else None
    run = _service.promote_trial_run(db, package_id=package_id, trial_run_id=trial_run_id, review_note=note)
    _get_registry().reload(db)
    return _serialize_trial_run(run)


@router.post("/{package_id}/trial-runs/{trial_run_id}/reject")
def reject_trial_run(
    package_id: int,
    trial_run_id: int,
    body: TrialReviewRequest | None = None,
    db: Session = Depends(db_session),
) -> dict:
    note = body.review_note if body else None
    run = _service.reject_trial_run(db, package_id=package_id, trial_run_id=trial_run_id, review_note=note)
    _get_registry().reload(db)
    return _serialize_trial_run(run)


@router.get("/{package_id}/blocked-urls")
def list_blocked_urls(package_id: int, db: Session = Depends(db_session)) -> dict:
    rows = (
        db.query(RoutePackageBlockedUrl)
        .filter(
            RoutePackageBlockedUrl.package_id == package_id,
            RoutePackageBlockedUrl.status == RoutePackageBlockedUrlStatus.BLOCKED_TRIAL_QUOTA,
        )
        .order_by(RoutePackageBlockedUrl.id.asc())
        .all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "package_id": row.package_id,
                "trial_run_id": row.trial_run_id,
                "url": row.url,
                "status": getattr(row.status, "value", row.status),
                "blocked_reason": row.blocked_reason,
                "created_at": row.created_at.isoformat() if row.created_at is not None else None,
            }
            for row in rows
        ]
    }
```

- [ ] **Step 7: Run focused tests**

Run: `pytest tests/unit/test_route_package_service.py::test_promote_trial_run_renames_schema_and_releases_blocked_urls tests/unit/test_route_package_service.py::test_reject_trial_run_drops_schema_and_marks_package_rejected tests/unit/test_route_packages_api.py::TestTrialRunEndpoints -v`

Expected: PASS.

- [ ] **Step 8: Run route package API/service regression tests**

Run: `pytest tests/unit/test_route_package_service.py tests/unit/test_route_packages_api.py tests/unit/test_route_package_e2e.py -v`

Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add src/webarchiver/route_packages/service.py src/webarchiver/api/routes_route_packages.py tests/unit/test_route_package_service.py tests/unit/test_route_packages_api.py
git commit -m "feat: add route package trial promotion API"
```

---

### Task 8: Align Main Documentation with Script-First Trial Staging

**Files:**
- Modify: `docs/architecture.md`
- Modify: `docs/requirements-and-framework.md`
- Modify: `docs/security.md`
- Modify: `docs/rollout.md`
- Modify: `docs/crawler-engine.md`
- Modify: `tests/unit/test_operator_quickstart_doc.py` or create `tests/unit/test_script_first_architecture_doc.py`

- [ ] **Step 1: Write failing documentation contract test**

Create `tests/unit/test_script_first_architecture_doc.py`:

```python
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_architecture_describes_platform_kernel_and_script_packages() -> None:
    architecture = _read("docs/architecture.md")
    assert "Platform kernel" in architecture
    assert "Script package" in architecture
    assert "script-first + trust-promotion" in architecture


def test_security_describes_trial_to_trusted_generated_packages() -> None:
    security = _read("docs/security.md")
    assert "Trial packages" in security
    assert "Trusted packages" in security
    assert "trial schema" in security
    assert "permanently weak" not in security


def test_rollout_describes_package_promotion_not_extractor_only() -> None:
    rollout = _read("docs/rollout.md")
    assert "Package trust promotion" in rollout
    assert "promote_all" in rollout
    assert "blocked_trial_quota" in rollout
```

- [ ] **Step 2: Run the documentation test to verify it fails**

Run: `pytest tests/unit/test_script_first_architecture_doc.py -v`

Expected: FAIL because the main docs still use the old framing.

- [ ] **Step 3: Update `docs/architecture.md`**

Add this section after "High-level shape":

```markdown
## Script-first direction

WebArchiver uses a script-first + trust-promotion architecture.

The platform kernel owns entrypoints, package registration, execution context, artifact/database/session/audit infrastructure, active-version selection, rollback metadata, trial quota enforcement, and observability.

A script package is the authoritative domain execution unit. A trusted package may own routing, capture, Playwright behavior, schema creation, domain-specific persistence, frontier policy, render logic, templates, and package-local tests.

Unconfirmed AI-generated packages run as trial packages. Trial output is written to isolated trial schemas and trial artifact namespaces. Promotion defaults to `promote_all`, turning the trial schema into a trusted package schema and releasing URLs blocked by `blocked_trial_quota`.
```

- [ ] **Step 4: Update `docs/security.md`**

Replace the "AI extractor safety" section with:

```markdown
## AI package safety

Generated packages are not treated as permanently weak scripts.

### Trial packages

An unconfirmed AI-generated package runs in trial state. It may receive routed URLs up to its trial quota, but database writes use an isolated trial schema and artifacts use a trial namespace. Trial results are review evidence, not formal production archive state.

When quota is exhausted, additional routed URLs are staged with `blocked_trial_quota` instead of being discarded.

### Trusted packages

After human review, a package may be promoted to trusted active state. A trusted package can receive the same capability level as a manually authored and reviewed package.

Promotion records must capture who reviewed the package, which trial run was reviewed, whether `promote_all` or selected promotion was used, and the review note.
```

- [ ] **Step 5: Update `docs/rollout.md`**

Change the title to:

```markdown
# Package Trust Promotion Strategy
```

Add this section near the top:

```markdown
## Package trust promotion

The rollout unit is a route package, not only an extractor.

Unconfirmed AI-generated packages start as trial packages. They can execute a bounded number of routed URLs and write into isolated trial schemas and trial artifact namespaces. Promotion defaults to `promote_all`, while operators can choose selected promotion when some trial results should be excluded.

Quota-exhausted URLs are staged as `blocked_trial_quota` and released when the package is promoted. If a package is rejected, blocked URLs fall back to the previous active package, baseline package, or operator queue.
```

- [ ] **Step 6: Update `docs/requirements-and-framework.md` and `docs/crawler-engine.md`**

Add this paragraph to both documents in the core architecture section:

```markdown
The script package is the primary capability boundary. Platform scheduler/frontier features are shared infrastructure that packages may use; they are not intended to replace trusted package-owned crawl policy. Trial packages receive isolated staging contexts until reviewed, while active packages can write formal package-owned state.
```

- [ ] **Step 7: Run documentation tests**

Run: `pytest tests/unit/test_script_first_architecture_doc.py tests/unit/test_operator_quickstart_doc.py tests/unit/test_script_authoring_doc.py -v`

Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add docs/architecture.md docs/requirements-and-framework.md docs/security.md docs/rollout.md docs/crawler-engine.md tests/unit/test_script_first_architecture_doc.py
git commit -m "docs: align architecture with script-first trial promotion"
```

---

### Task 9: Full Verification

**Files:**
- No file edits.

- [ ] **Step 1: Run focused route package and trial staging tests**

Run: `pytest tests/unit/test_route_package_trial_models.py tests/unit/test_route_package_trial_staging.py tests/unit/test_route_package_repository.py tests/unit/test_route_package_registry.py tests/unit/test_route_package_service.py tests/unit/test_route_packages_api.py tests/unit/test_script_service.py tests/unit/test_service.py -v`

Expected: PASS.

- [ ] **Step 2: Run migration/model tests**

Run: `pytest tests/unit/test_db_models.py tests/unit/test_route_package_models.py tests/unit/test_route_package_trial_models.py -v`

Expected: PASS.

- [ ] **Step 3: Run documentation tests**

Run: `pytest tests/unit/test_script_first_architecture_doc.py tests/unit/test_operator_quickstart_doc.py tests/unit/test_script_authoring_doc.py -v`

Expected: PASS.

- [ ] **Step 4: Run full suite**

Run: `pytest`

Expected: PASS.

- [ ] **Step 5: Inspect git diff**

Run: `git status --short`

Expected: only intended implementation files are modified or the working tree is clean after commits.

---

## Self-Review

Spec coverage:

- Script-first platform/kernel framing is covered by Task 7.
- Trial schema and trial artifact namespace are covered by Tasks 2, 3, and 5.
- Trial quota and blocked URL staging are covered by Tasks 4, 5, and 6.
- Default `promote_all` whole-schema promotion is covered by Task 6.
- Optional selected promotion is represented as `promotion_policy`; row-level selected promotion is outside this MVP by explicit scope boundary.
- Rejection cleanup is covered by Task 6.
- Route package centrality is covered by Tasks 4, 5, and 6.

Red-flag scan:

- No `TBD` markers.
- No placeholder markers.
- No "fill in details" instructions.
- No step says to add generic error handling without concrete behavior.

Type consistency:

- `RoutePackageTrialRun`, `RoutePackageBlockedUrl`, `RoutePackageTrialStatus`, and `RoutePackageBlockedUrlStatus` names are consistent across tasks.
- `RoutePackageSelection(package_id, folder_id, status)` is the runtime registry selection object across repository, registry, and script execution tasks.
- `TrialBlockedResult(package_id, trial_run_id, blocked_url_id, url, reason)` is the blocked execution result across script and archive services.
