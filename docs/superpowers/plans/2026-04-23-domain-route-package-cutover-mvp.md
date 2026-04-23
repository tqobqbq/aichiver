# Domain Route Package Runtime Cutover MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the current `scripts/router.py` domain-to-script mapping with a governed, database-backed route package system. Each apex domain maps to a numbered script folder. Active mappings are loaded into memory at startup. `execute_url()` uses the in-memory map first, falling back to the legacy router for unconfigured domains.

**Architecture:** Add a `domain_route_packages` table with one governed row per domain route package version. Build an in-memory `dict[apex_domain_id, folder_id]` from active rows. Cut `execute_url()` over to use this map, loading `scripts/{folder_id}/router.py` for path-level routing inside the matched folder.

**Tech Stack:** Python 3.12, SQLAlchemy ORM, Alembic, pytest

---

## File Structure

### New files

- `src/webarchiver/route_packages/repository.py`
  - persistence and activation for domain route package rows
- `src/webarchiver/route_packages/registry.py`
  - in-memory map built from active rows, with reload support
- `src/webarchiver/route_packages/service.py`
  - governed review, activate, rollback semantics
- `src/webarchiver/route_packages/__init__.py`
  - package init and exports
- `tests/unit/test_route_package_models.py`
  - table schema and constraint tests
- `tests/unit/test_route_package_registry.py`
  - in-memory map build and lookup tests
- `tests/unit/test_route_package_service.py`
  - review, activate, rollback tests
- `migrations/versions/0005_add_domain_route_packages.py`
  - Alembic migration

### Modified files

- `src/webarchiver/db/models.py`
  - add `DomainRoutePackage` model
- `src/webarchiver/script_service.py`
  - cut `execute_url()` over to registry-first resolution
- `tests/unit/test_db_models.py`
  - verify new table registered in metadata and migration wired
- `tests/unit/test_script_service.py`
  - lock new `execute_url()` behavior

### Existing files to inspect during implementation

- `src/webarchiver/script_service.py`
- `src/webarchiver/script_loader.py`
- `src/webarchiver/routes/resolver.py`
- `src/webarchiver/routes/cache.py`
- `src/webarchiver/db/models.py`
- `tests/unit/test_script_service.py`
- `migrations/versions/0004_add_route_spec_bundles.py`

---

## Task 1: Add DomainRoutePackage model and migration

**Files:**
- Modify: `src/webarchiver/db/models.py`
- Create: `migrations/versions/0005_add_domain_route_packages.py`
- Create: `tests/unit/test_route_package_models.py`
- Modify: `tests/unit/test_db_models.py`

- [ ] **Step 1: Write the failing model and migration tests**

Create `tests/unit/test_route_package_models.py`:

```python
from webarchiver.db.models import DomainRoutePackage


def test_domain_route_package_table_exists() -> None:
    table = DomainRoutePackage.__table__
    assert table.name == "domain_route_packages"

    column_names = {column.name for column in table.columns}
    expected = {
        "id",
        "apex_domain_id",
        "folder_id",
        "status",
        "version",
        "reviewed_at",
        "review_note",
        "enabled_at",
        "disabled_at",
        "created_at",
    }
    assert column_names == expected

    index_names = {index.name for index in table.indexes}
    assert "ix_dr_packages_domain_status" in index_names
    assert "ix_dr_packages_apex_domain_id" in index_names


def test_domain_route_package_defaults() -> None:
    table = DomainRoutePackage.__table__
    assert table.columns["status"].default.arg == "draft"
    assert table.columns["version"].default.arg == 1
    assert table.columns["apex_domain_id"].nullable is False
    assert table.columns["folder_id"].nullable is False
```

Add to `tests/unit/test_db_models.py`:

```python
def test_domain_route_packages_migration_metadata() -> None:
    migration_path = Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0005_add_domain_route_packages.py"
    spec = importlib.util.spec_from_file_location("dr_package_migration", migration_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "0005_add_domain_route_packages"
    assert module.down_revision == "0004_add_route_spec_bundles"
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_route_package_models.py tests/unit/test_db_models.py::test_domain_route_packages_migration_metadata -v
```

Expected: FAIL with `ImportError` / `FileNotFoundError`.

- [ ] **Step 3: Add the model and migration**

Add to `src/webarchiver/db/models.py` after `RouteSpecRule`:

```python
class DomainRoutePackage(CreatedOnlyMixin, Base):
    __tablename__ = "domain_route_packages"
    __table_args__ = (Index("ix_dr_packages_domain_status", "apex_domain_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), nullable=False)
    folder_id: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
```

Create `migrations/versions/0005_add_domain_route_packages.py`:

```python
"""Add domain_route_packages table."""

from alembic import op
import sqlalchemy as sa

revision = "0005_add_domain_route_packages"
down_revision = "0004_add_route_spec_bundles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "domain_route_packages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("apex_domain_id", sa.Integer(), sa.ForeignKey("apex_domains.id"), nullable=False),
        sa.Column("folder_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_dr_packages_domain_status", "domain_route_packages", ["apex_domain_id", "status"])
    op.create_index("ix_dr_packages_apex_domain_id", "domain_route_packages", ["apex_domain_id"])


def downgrade() -> None:
    op.drop_index("ix_dr_packages_apex_domain_id", table_name="domain_route_packages")
    op.drop_index("ix_dr_packages_domain_status", table_name="domain_route_packages")
    op.drop_table("domain_route_packages")
```

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_route_package_models.py tests/unit/test_db_models.py::test_domain_route_packages_migration_metadata -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/db/models.py migrations/versions/0005_add_domain_route_packages.py tests/unit/test_route_package_models.py tests/unit/test_db_models.py
git commit -m "feat: add domain route package model and migration"
```

## Task 2: Add route package repository and governed service

**Files:**
- Create: `src/webarchiver/route_packages/__init__.py`
- Create: `src/webarchiver/route_packages/repository.py`
- Create: `src/webarchiver/route_packages/service.py`
- Create: `tests/unit/test_route_package_repository.py`
- Create: `tests/unit/test_route_package_service.py`

- [ ] **Step 1: Write the failing repository tests**

Create `tests/unit/test_route_package_repository.py`:

```python
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

from webarchiver.route_packages.repository import RoutePackageRepository
from webarchiver.db.models import DomainRoutePackage


def test_load_active_map_returns_active_rows_as_dict() -> None:
    db = MagicMock()
    row1 = MagicMock()
    row1.apex_domain_id = 1
    row1.folder_id = 10
    row2 = MagicMock()
    row2.apex_domain_id = 2
    row2.folder_id = 20
    query = MagicMock()
    query.filter.return_value.order_by.return_value.all.return_value = [row1, row2]
    db.query.return_value = query

    repo = RoutePackageRepository(db)
    result = repo.load_active_map()

    assert result == {1: 10, 2: 20}
    db.query.assert_called_once_with(DomainRoutePackage)
    filter_args = query.filter.call_args[0]
    assert len(filter_args) == 1
    assert filter_args[0].compare(DomainRoutePackage.status == "active")


def test_activate_package_deactivates_prior_active() -> None:
    db = MagicMock()
    target = DomainRoutePackage(apex_domain_id=1, folder_id=10, status="reviewed", version=2)
    target.id = 5
    bundle_query = MagicMock()
    bundle_query.filter.return_value.one.return_value = target
    update_query = MagicMock()
    update_inner = MagicMock()
    update_query.filter.return_value = update_inner
    db.query.side_effect = [bundle_query, update_query]

    repo = RoutePackageRepository(db)
    fixed_now = datetime(2026, 4, 23, tzinfo=UTC)

    with patch("webarchiver.route_packages.repository.datetime") as mock_dt:
        mock_dt.now.return_value = fixed_now
        result = repo.activate_package(package_id=5, review_note="go")

    assert result is target
    assert target.status == "active"
    assert target.enabled_at == fixed_now
    update_inner.update.assert_called_once_with(
        {"status": "disabled", "disabled_at": fixed_now},
        synchronize_session=False,
    )
    db.commit.assert_called_once()
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_route_package_repository.py -v
```

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement the repository**

Create `src/webarchiver/route_packages/__init__.py`:

```python
from .repository import RoutePackageRepository
from .service import RoutePackageService

__all__ = ["RoutePackageRepository", "RoutePackageService"]
```

Create `src/webarchiver/route_packages/repository.py`:

```python
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.models import DomainRoutePackage


class RoutePackageRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def load_active_map(self) -> dict[int, int]:
        rows = (
            self.db.query(DomainRoutePackage)
            .filter(DomainRoutePackage.status == "active")
            .order_by(DomainRoutePackage.version.desc(), DomainRoutePackage.id.asc())
            .all()
        )
        return {row.apex_domain_id: row.folder_id for row in rows}

    def activate_package(self, *, package_id: int, review_note: str | None = None) -> DomainRoutePackage:
        package = self.db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one()
        now = datetime.now(UTC)
        (
            self.db.query(DomainRoutePackage)
            .filter(
                DomainRoutePackage.apex_domain_id == package.apex_domain_id,
                DomainRoutePackage.status == "active",
                DomainRoutePackage.id != package.id,
            )
            .update({"status": "disabled", "disabled_at": now}, synchronize_session=False)
        )
        package.status = "active"
        package.review_note = review_note
        package.reviewed_at = now
        package.enabled_at = now
        package.disabled_at = None
        self.db.commit()
        self.db.refresh(package)
        return package
```

Create `src/webarchiver/route_packages/service.py`:

```python
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from webarchiver.route_packages.repository import RoutePackageRepository


class RoutePackageServiceError(RuntimeError):
    pass


@dataclass(slots=True)
class RoutePackageService:
    def review_package(self, db: Session, package_id: int, *, review_note: str | None) -> object:
        repo = RoutePackageRepository(db)
        package = db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one_or_none()
        if package is None:
            raise RoutePackageServiceError(f"unknown package: {package_id}")
        if package.status != "draft":
            raise RoutePackageServiceError("only draft packages may be reviewed")
        from datetime import UTC, datetime
        now = datetime.now(UTC)
        package.status = "reviewed"
        package.reviewed_at = now
        package.review_note = review_note
        db.commit()
        db.refresh(package)
        return package

    def activate_package(self, db: Session, package_id: int, *, review_note: str | None) -> object:
        repo = RoutePackageRepository(db)
        package = db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one_or_none()
        if package is None:
            raise RoutePackageServiceError(f"unknown package: {package_id}")
        if package.status != "reviewed":
            raise RoutePackageServiceError("only reviewed packages may be activated")
        return repo.activate_package(package_id=package_id, review_note=review_note)

    def rollback(self, db: Session, package_id: int) -> object:
        repo = RoutePackageRepository(db)
        package = db.query(DomainRoutePackage).filter(DomainRoutePackage.id == package_id).one_or_none()
        if package is None:
            raise RoutePackageServiceError(f"unknown package: {package_id}")
        return repo.activate_package(package_id=package_id, review_note="rollback")
```

- [ ] **Step 4: Write the failing service tests**

Create `tests/unit/test_route_package_service.py`:

```python
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from webarchiver.route_packages.service import RoutePackageService, RoutePackageServiceError


def test_activate_package_requires_reviewed_status() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="draft")
    db.query.return_value.filter.return_value.one_or_none.return_value = package

    service = RoutePackageService()
    with pytest.raises(RoutePackageServiceError, match="only reviewed packages may be activated"):
        service.activate_package(db, 5, review_note="go")


def test_rollback_reactivates_previous_package() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=9, status="reviewed")
    db.query.return_value.filter.return_value.one_or_none.return_value = package
    repo = MagicMock()
    repo.activate_package.return_value = package

    service = RoutePackageService()
    with patch("webarchiver.route_packages.service.RoutePackageRepository", return_value=repo):
        result = service.rollback(db, 9)

    repo.activate_package.assert_called_once_with(package_id=9, review_note="rollback")
    assert result is package
```

- [ ] **Step 5: Run all new tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_route_package_repository.py tests/unit/test_route_package_service.py -v
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/webarchiver/route_packages/ tests/unit/test_route_package_repository.py tests/unit/test_route_package_service.py
git commit -m "feat: add route package repository and service"
```

## Task 3: Add in-memory registry

**Files:**
- Create: `src/webarchiver/route_packages/registry.py`
- Create: `tests/unit/test_route_package_registry.py`

- [ ] **Step 1: Write the failing registry tests**

Create `tests/unit/test_route_package_registry.py`:

```python
from unittest.mock import MagicMock

from webarchiver.route_packages.registry import RoutePackageRegistry


def test_registry_returns_folder_id_for_configured_domain() -> None:
    registry = RoutePackageRegistry({1: 10, 2: 20})
    assert registry.resolve(1) == 10
    assert registry.resolve(2) == 20


def test_registry_returns_none_for_unconfigured_domain() -> None:
    registry = RoutePackageRegistry({1: 10})
    assert registry.resolve(99) is None


def test_registry_reload_updates_map() -> None:
    registry = RoutePackageRegistry({})
    assert registry.resolve(1) is None

    db = MagicMock()
    repo = MagicMock()
    repo.load_active_map.return_value = {1: 10}

    with MagicMock() as mock_repo_cls:
        import webarchiver.route_packages.registry as reg_module
        original = reg_module.RoutePackageRepository
        reg_module.RoutePackageRepository = lambda db_arg: repo
        try:
            registry.reload(db)
        finally:
            reg_module.RoutePackageRepository = original

    assert registry.resolve(1) == 10
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_route_package_registry.py -v
```

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement the registry**

Create `src/webarchiver/route_packages/registry.py`:

```python
from __future__ import annotations

from sqlalchemy.orm import Session


class RoutePackageRegistry:
    def __init__(self, initial_map: dict[int, int] | None = None) -> None:
        self._map: dict[int, int] = dict(initial_map or {})

    def resolve(self, apex_domain_id: int) -> int | None:
        return self._map.get(apex_domain_id)

    def reload(self, db: Session) -> None:
        from webarchiver.route_packages.repository import RoutePackageRepository

        repo = RoutePackageRepository(db)
        self._map = repo.load_active_map()
```

Update `src/webarchiver/route_packages/__init__.py`:

```python
from .registry import RoutePackageRegistry
```

and include it in `__all__`.

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_route_package_registry.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/route_packages/registry.py src/webarchiver/route_packages/__init__.py tests/unit/test_route_package_registry.py
git commit -m "feat: add in-memory route package registry"
```

## Task 4: Cut `execute_url()` over to registry-first resolution

**Files:**
- Modify: `src/webarchiver/script_service.py`
- Modify: `tests/unit/test_script_service.py`

- [ ] **Step 1: Write the failing script-service tests**

Add to `tests/unit/test_script_service.py`:

```python
from webarchiver.script_loader import ScriptNotFoundError


def test_execute_url_uses_route_package_registry(monkeypatch) -> None:
    service = ScriptExecutionService()
    db = MagicMock()
    expected = object()

    registry = MagicMock()
    registry.resolve.return_value = 10
    monkeypatch.setattr("webarchiver.script_service._route_registry", registry)
    mock_resolve = MagicMock(return_value=type("Mod", (), {"__file__": "/scripts/10/router.py"})())
    mock_resolve.return_value.route_url = lambda url: "/scripts/10/capture.py"
    mock_capture_module = type("Mod", (), {"__file__": "/scripts/10/capture.py"})()
    mock_capture_module.capture_url = lambda **kw: {"capture_id": 1, "capture_kind": "get"}
    monkeypatch.setattr("webarchiver.script_service.resolve_script_for_url", mock_resolve)

    script = SimpleNamespace(id=5)
    db.query.return_value.filter.return_value.one_or_none.return_value = script
    monkeypatch.setattr(
        service,
        "execute_with_script",
        lambda db_arg, *, url, script_id: expected if script_id == 5 else None,
    )

    result = service.execute_url(db, "https://example.com/article")
    assert result is expected


def test_execute_url_falls_back_to_legacy_when_no_route_package(monkeypatch) -> None:
    service = ScriptExecutionService()
    db = MagicMock()
    expected = object()

    registry = MagicMock()
    registry.resolve.return_value = None
    monkeypatch.setattr("webarchiver.script_service._route_registry", registry)

    module = type("Mod", (), {"__file__": "/tmp/script.py"})()
    script = SimpleNamespace(id=5)
    monkeypatch.setattr("webarchiver.script_service.resolve_script_for_url", lambda url: module)
    db.query.return_value.filter.return_value.one_or_none.return_value = script
    monkeypatch.setattr(
        service,
        "execute_with_script",
        lambda db_arg, *, url, script_id: expected if script_id == 5 else None,
    )

    result = service.execute_url(db, "https://example.com")
    assert result is expected
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_script_service.py::test_execute_url_uses_route_package_registry tests/unit/test_script_service.py::test_execute_url_falls_back_to_legacy_when_no_route_package -v
```

Expected: FAIL because `script_service.py` does not yet import or use the registry.

- [ ] **Step 3: Implement registry-first execution with legacy fallback**

Modify `src/webarchiver/script_service.py` imports:

```python
from webarchiver.route_packages.registry import RoutePackageRegistry
```

Add module-level registry instance:

```python
_route_registry = RoutePackageRegistry()
```

Replace `execute_url()` with:

```python
    def execute_url(self, db: Session, url: str) -> ScriptExecutionResult:
        from webarchiver.routes.resolver import extract_apex_domain

        apex = extract_apex_domain(url)
        apex_row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()
        if apex_row is not None:
            folder_id = _route_registry.resolve(apex_row.id)
            if folder_id is not None:
                router_path = str(SCRIPT_ROOT / str(folder_id) / "router.py")
                router_module = load_script_module(router_path)
                script_path = router_module.route_url(url)
                if script_path:
                    script = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
                    if script is None:
                        raise ScriptNotFoundError(f"Script not registered for path: {script_path}")
                    return self.execute_with_script(db, url=url, script_id=script.id)

        module = resolve_script_for_url(url)
        script = db.query(CrawlerScript).filter(CrawlerScript.script_path == (module.__file__ or "")).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Script not registered for path: {module.__file__}")
        return self.execute_with_script(db, url=url, script_id=script.id)
```

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_script_service.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/script_service.py tests/unit/test_script_service.py
git commit -m "feat: cut execute_url over to route package registry"
```

## Task 5: Run the merged regression slice

**Files:**
- Modify: none

- [ ] **Step 1: Run the route-package regression slice**

Run:

```bash
python3 -m pytest tests/unit/test_route_package_models.py tests/unit/test_route_package_repository.py tests/unit/test_route_package_service.py tests/unit/test_route_package_registry.py tests/unit/test_script_service.py tests/unit/test_db_models.py -v
```

Expected: PASS.

- [ ] **Step 2: Run the full unit suite**

Run:

```bash
python3 -m pytest tests/unit -v
```

Expected: PASS.

- [ ] **Step 3: Commit the plan checkpoint**

```bash
git add docs/superpowers/plans/2026-04-23-domain-route-package-cutover-mvp.md
git commit -m "docs: record domain route package cutover plan"
```
