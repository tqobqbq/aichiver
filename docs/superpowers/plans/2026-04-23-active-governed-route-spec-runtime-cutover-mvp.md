# Active-governed Route Spec Runtime Cutover MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Introduce an active-governed `RouteSpecBundle` artifact and cut route resolution over so `ScriptExecutionService.execute_url()` prefers active reviewed route specs for configured domains while leaving downstream capture, render, frontier, and generation flows unchanged.

**Architecture:** Add durable route-spec bundle and rule models in the existing DB model layer, then build a narrow validator, repository, governed service, and resolver under `src/webarchiver/routes/`. Cut `ScriptExecutionService.execute_url()` over to the new resolver first, but keep `scripts/router.py` as a transitional fallback only for domains without an active route-spec bundle.

**Tech Stack:** Python 3.12, SQLAlchemy ORM, Alembic, existing governance/service patterns, current route cache/resolver seams, pytest

---

## File Structure

### New files

- `src/webarchiver/routes/spec_validator.py`
  - validates route-spec rules before review or activation
- `src/webarchiver/routes/spec_repository.py`
  - persists bundles/rules, loads active bundles with rules, and performs activation pointer switches
- `src/webarchiver/routes/spec_service.py`
  - enforces review/activation/rollback semantics around the repository and validator
- `src/webarchiver/routes/spec_resolver.py`
  - evaluates active route-spec bundles and returns the current runtime selection result
- `tests/unit/test_route_spec_models.py`
  - focused model contract tests for bundle/rule tables
- `tests/unit/test_route_spec_validator.py`
  - validation tests for exact/prefix/regex rules and target-script references
- `tests/unit/test_route_spec_repository.py`
  - persistence and activation tests for route-spec bundles
- `tests/unit/test_route_spec_service.py`
  - governed review/activate/rollback tests for bundles
- `tests/unit/test_route_spec_resolver.py`
  - resolution, ordering, terminal-rule, and fallback tests
- `migrations/versions/0004_add_route_spec_bundles.py`
  - Alembic migration adding route-spec bundle/rule tables

### Modified files

- `src/webarchiver/db/models.py`
  - add `RouteSpecBundle` and `RouteSpecRule` in the existing model registry
- `src/webarchiver/routes/__init__.py`
  - export the new route-spec repository/service/resolver boundary
- `src/webarchiver/script_service.py`
  - cut `execute_url()` over to active route-spec resolution first, then legacy router fallback
- `tests/unit/test_db_models.py`
  - ensure metadata includes the new route-spec tables and the new migration is wired in correctly
- `tests/unit/test_script_service.py`
  - lock the new `execute_url()` behavior while preserving `execute_with_script()` and `render_capture()`

### Existing files to inspect during implementation

- `docs/superpowers/specs/2026-04-23-active-governed-route-spec-runtime-cutover-mvp-design.md`
- `src/webarchiver/db/models.py`
- `src/webarchiver/routes/repository.py`
- `src/webarchiver/routes/resolver.py`
- `src/webarchiver/script_service.py`
- `src/webarchiver/script_loader.py`
- `src/webarchiver/governance.py`
- `tests/unit/test_route_repository.py`
- `tests/unit/test_route_resolver.py`
- `tests/unit/test_script_service.py`
- `tests/unit/test_generated_workflow.py`
- `tests/unit/test_router.py`
- `migrations/versions/0003_scheduler_control_plane_cutover.py`

## Task 1: Add durable route-spec bundle and rule models

**Files:**
- Modify: `src/webarchiver/db/models.py`
- Create: `tests/unit/test_route_spec_models.py`
- Modify: `tests/unit/test_db_models.py`

- [ ] **Step 1: Write the failing model tests**

Create `tests/unit/test_route_spec_models.py`:

```python
from webarchiver.db.models import RouteSpecBundle, RouteSpecRule


def test_route_spec_bundle_model_exists() -> None:
    table = RouteSpecBundle.__table__
    assert table.name == "route_spec_bundles"

    column_names = {column.name for column in table.columns}
    expected_columns = {
        "id",
        "apex_domain",
        "status",
        "version",
        "reviewed_at",
        "review_note",
        "enabled_at",
        "disabled_at",
        "validation_report_json",
        "created_at",
    }
    assert expected_columns <= column_names

    index_names = {index.name for index in table.indexes}
    assert "ix_route_spec_bundles_domain_status" in index_names
    assert "ix_route_spec_bundles_apex_domain" in index_names


def test_route_spec_rule_model_exists() -> None:
    table = RouteSpecRule.__table__
    assert table.name == "route_spec_rules"

    column_names = {column.name for column in table.columns}
    expected_columns = {
        "id",
        "bundle_id",
        "order_index",
        "match_kind",
        "pattern",
        "methods_json",
        "priority",
        "target_script_id",
        "is_terminal",
        "note",
        "created_at",
    }
    assert expected_columns <= column_names

    index_names = {index.name for index in table.indexes}
    assert "ix_route_spec_rules_bundle_order" in index_names
    assert "ix_route_spec_rules_target_script_id" in index_names
```

Add to `tests/unit/test_db_models.py`:

```python
def test_route_spec_tables_are_registered() -> None:
    table_names = set(Base.metadata.tables)
    assert "route_spec_bundles" in table_names
    assert "route_spec_rules" in table_names
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_route_spec_models.py tests/unit/test_db_models.py::test_route_spec_tables_are_registered -v
```

Expected: FAIL because `RouteSpecBundle` and `RouteSpecRule` do not exist yet.

- [ ] **Step 3: Add the models in the existing DB model layer**

Modify the imports at the top of `src/webarchiver/db/models.py`:

```python
from sqlalchemy.orm import Mapped, mapped_column, relationship
```

Add these models after `ScriptRoute` in `src/webarchiver/db/models.py`:

```python
class RouteSpecBundle(CreatedOnlyMixin, Base):
    __tablename__ = "route_spec_bundles"
    __table_args__ = (Index("ix_route_spec_bundles_domain_status", "apex_domain", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    apex_domain: Mapped[str] = mapped_column(String(255), index=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    validation_report_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    rules: Mapped[list["RouteSpecRule"]] = relationship(
        back_populates="bundle",
        cascade="all, delete-orphan",
        order_by="RouteSpecRule.order_index",
    )


class RouteSpecRule(CreatedOnlyMixin, Base):
    __tablename__ = "route_spec_rules"
    __table_args__ = (Index("ix_route_spec_rules_bundle_order", "bundle_id", "order_index"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    bundle_id: Mapped[int] = mapped_column(ForeignKey("route_spec_bundles.id"), index=True)
    order_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    match_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    pattern: Mapped[str] = mapped_column(Text, nullable=False)
    methods_json: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    target_script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    is_terminal: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    bundle: Mapped[RouteSpecBundle] = relationship(back_populates="rules")
```

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_route_spec_models.py tests/unit/test_db_models.py::test_route_spec_tables_are_registered -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/db/models.py tests/unit/test_route_spec_models.py tests/unit/test_db_models.py
git commit -m "feat: add route spec bundle models"
```

## Task 2: Add the route-spec migration

**Files:**
- Create: `migrations/versions/0004_add_route_spec_bundles.py`
- Modify: `tests/unit/test_db_models.py`

- [ ] **Step 1: Write the failing migration metadata test**

Add to `tests/unit/test_db_models.py`:

```python
def _load_route_spec_migration():
    migration_path = Path(__file__).resolve().parents[2] / "migrations" / "versions" / "0004_add_route_spec_bundles.py"
    spec = importlib.util.spec_from_file_location("route_spec_bundle_migration", migration_path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_route_spec_migration_revision_metadata() -> None:
    migration = _load_route_spec_migration()
    assert migration.revision == "0004_add_route_spec_bundles"
    assert migration.down_revision == "0003_scheduler_control_plane_cutover"
```

- [ ] **Step 2: Run the focused test to verify it fails**

Run:

```bash
python3 -m pytest tests/unit/test_db_models.py::test_route_spec_migration_revision_metadata -v
```

Expected: FAIL because the migration file does not exist yet.

- [ ] **Step 3: Create the migration**

Create `migrations/versions/0004_add_route_spec_bundles.py`:

```python
"""Add route_spec_bundles and route_spec_rules tables."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0004_add_route_spec_bundles"
down_revision = "0003_scheduler_control_plane_cutover"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "route_spec_bundles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("apex_domain", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("validation_report_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_route_spec_bundles_domain_status", "route_spec_bundles", ["apex_domain", "status"])
    op.create_index("ix_route_spec_bundles_apex_domain", "route_spec_bundles", ["apex_domain"])

    op.create_table(
        "route_spec_rules",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("bundle_id", sa.Integer(), sa.ForeignKey("route_spec_bundles.id"), nullable=False),
        sa.Column("order_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("match_kind", sa.String(length=32), nullable=False),
        sa.Column("pattern", sa.Text(), nullable=False),
        sa.Column("methods_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("target_script_id", sa.Integer(), sa.ForeignKey("crawler_scripts.id"), nullable=False),
        sa.Column("is_terminal", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_route_spec_rules_bundle_order", "route_spec_rules", ["bundle_id", "order_index"])
    op.create_index("ix_route_spec_rules_target_script_id", "route_spec_rules", ["target_script_id"])


def downgrade() -> None:
    op.drop_index("ix_route_spec_rules_target_script_id", table_name="route_spec_rules")
    op.drop_index("ix_route_spec_rules_bundle_order", table_name="route_spec_rules")
    op.drop_table("route_spec_rules")
    op.drop_index("ix_route_spec_bundles_apex_domain", table_name="route_spec_bundles")
    op.drop_index("ix_route_spec_bundles_domain_status", table_name="route_spec_bundles")
    op.drop_table("route_spec_bundles")
```

- [ ] **Step 4: Run the focused test to verify it passes**

Run:

```bash
python3 -m pytest tests/unit/test_db_models.py::test_route_spec_migration_revision_metadata -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add migrations/versions/0004_add_route_spec_bundles.py tests/unit/test_db_models.py
git commit -m "feat: add route spec schema migration"
```

## Task 3: Add route-spec validation

**Files:**
- Create: `src/webarchiver/routes/spec_validator.py`
- Create: `tests/unit/test_route_spec_validator.py`

- [ ] **Step 1: Write the failing validator tests**

Create `tests/unit/test_route_spec_validator.py`:

```python
from types import SimpleNamespace

from webarchiver.routes.spec_validator import validate_bundle_rules



def _rule(**overrides):
    payload = {
        "match_kind": "exact",
        "pattern": "/article/1",
        "methods_json": ["GET"],
        "priority": 100,
        "order_index": 0,
        "target_script_id": 7,
    }
    payload.update(overrides)
    return SimpleNamespace(**payload)



def test_validate_bundle_rules_accepts_valid_exact_prefix_and_regex_rules() -> None:
    errors = validate_bundle_rules(
        [
            _rule(match_kind="exact", pattern="/article/1", order_index=0),
            _rule(match_kind="prefix", pattern="/blog/", order_index=1),
            _rule(match_kind="regex", pattern=r"^/posts/\\d+$", order_index=2),
        ],
        existing_script_ids={7},
    )
    assert errors == []



def test_validate_bundle_rules_rejects_invalid_method_and_missing_script() -> None:
    errors = validate_bundle_rules(
        [_rule(methods_json=["FETCH"], target_script_id=99)],
        existing_script_ids={7},
    )
    assert "rule[0]: unsupported method FETCH" in errors
    assert "rule[0]: unknown target_script_id 99" in errors



def test_validate_bundle_rules_rejects_invalid_regex_and_duplicate_order_index() -> None:
    errors = validate_bundle_rules(
        [
            _rule(match_kind="regex", pattern="(", order_index=0),
            _rule(match_kind="exact", pattern="/x", order_index=0),
        ],
        existing_script_ids={7},
    )
    assert "rule[0]: invalid regex pattern (" in errors
    assert "rule[1]: duplicate order_index 0" in errors



def test_validate_bundle_rules_requires_rules() -> None:
    assert validate_bundle_rules([], existing_script_ids={7}) == ["bundle: at least one rule is required"]
```

- [ ] **Step 2: Run the focused test to verify it fails**

Run:

```bash
python3 -m pytest tests/unit/test_route_spec_validator.py -v
```

Expected: FAIL with `ModuleNotFoundError` for `webarchiver.routes.spec_validator`.

- [ ] **Step 3: Implement the minimal validator**

Create `src/webarchiver/routes/spec_validator.py`:

```python
from __future__ import annotations

import re

_ALLOWED_MATCH_KINDS = {"exact", "prefix", "regex"}
_ALLOWED_METHODS = {"GET", "POST"}



def validate_bundle_rules(rules: list[object], *, existing_script_ids: set[int]) -> list[str]:
    errors: list[str] = []
    if not rules:
        return ["bundle: at least one rule is required"]

    seen_order_indexes: set[int] = set()

    for index, rule in enumerate(rules):
        if rule.match_kind not in _ALLOWED_MATCH_KINDS:
            errors.append(f"rule[{index}]: unsupported match_kind {rule.match_kind}")
        if not isinstance(rule.pattern, str) or not rule.pattern:
            errors.append(f"rule[{index}]: pattern must be non-empty")
        if rule.match_kind == "regex":
            try:
                re.compile(rule.pattern)
            except re.error:
                errors.append(f"rule[{index}]: invalid regex pattern {rule.pattern}")
        for method in rule.methods_json:
            if method not in _ALLOWED_METHODS:
                errors.append(f"rule[{index}]: unsupported method {method}")
        if rule.target_script_id not in existing_script_ids:
            errors.append(f"rule[{index}]: unknown target_script_id {rule.target_script_id}")
        if rule.order_index in seen_order_indexes:
            errors.append(f"rule[{index}]: duplicate order_index {rule.order_index}")
        seen_order_indexes.add(rule.order_index)

    return errors
```

- [ ] **Step 4: Run the focused test to verify it passes**

Run:

```bash
python3 -m pytest tests/unit/test_route_spec_validator.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/routes/spec_validator.py tests/unit/test_route_spec_validator.py
git commit -m "feat: validate route spec rules"
```

## Task 4: Add route-spec persistence and activation repository

**Files:**
- Create: `src/webarchiver/routes/spec_repository.py`
- Modify: `src/webarchiver/routes/__init__.py`
- Create: `tests/unit/test_route_spec_repository.py`

- [ ] **Step 1: Write the failing repository tests**

Create `tests/unit/test_route_spec_repository.py`:

```python
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

from webarchiver.routes.spec_repository import RouteSpecRepository



def test_create_bundle_normalizes_domain_and_assigns_version_one() -> None:
    db = MagicMock()
    latest_query = MagicMock()
    latest_query.filter.return_value.order_by.return_value.first.return_value = None
    db.query.return_value = latest_query
    created_bundle = MagicMock()
    created_rule = MagicMock()

    with patch("webarchiver.routes.spec_repository.RouteSpecBundle", return_value=created_bundle) as route_spec_bundle_cls, patch(
        "webarchiver.routes.spec_repository.RouteSpecRule",
        return_value=created_rule,
    ) as route_spec_rule_cls:
        repo = RouteSpecRepository(db)
        bundle = repo.create_bundle(
            apex_domain=" Example.COM ",
            rules=[
                {
                    "match_kind": "exact",
                    "pattern": "/article/1",
                    "methods_json": ["GET"],
                    "priority": 100,
                    "order_index": 0,
                    "target_script_id": 7,
                    "is_terminal": True,
                    "note": "match article",
                }
            ],
        )

    assert bundle is created_bundle
    route_spec_bundle_cls.assert_called_once_with(apex_domain="example.com", status="draft", version=1)
    route_spec_rule_cls.assert_called_once_with(
        order_index=0,
        match_kind="exact",
        pattern="/article/1",
        methods_json=["GET"],
        priority=100,
        target_script_id=7,
        is_terminal=True,
        note="match article",
    )
    db.add.assert_called_once_with(created_bundle)
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(created_bundle)



def test_get_active_bundle_for_domain_returns_latest_active_bundle() -> None:
    db = MagicMock()
    query = MagicMock()
    query.options.return_value = query
    query.filter.return_value = query
    query.order_by.return_value = query
    query.one_or_none.return_value = {"id": 5}
    db.query.return_value = query

    repo = RouteSpecRepository(db)
    result = repo.get_active_bundle_for_domain("Example.COM")

    assert result == {"id": 5}



def test_activate_bundle_deactivates_prior_active_bundle_for_domain() -> None:
    db = MagicMock()
    active_bundle = MagicMock(id=5, apex_domain="example.com")
    route_query = MagicMock()
    route_query.filter.return_value.one.return_value = active_bundle
    update_query = MagicMock()
    update_inner = MagicMock()
    update_inner.update.return_value = 1
    update_query.filter.return_value = update_inner
    db.query.side_effect = [route_query, update_query]

    repo = RouteSpecRepository(db)
    fixed_now = datetime(2026, 4, 23, tzinfo=UTC)

    with patch("webarchiver.routes.spec_repository.datetime") as mock_datetime:
        mock_datetime.now.return_value = fixed_now
        result = repo.activate_bundle(bundle_id=5, review_note="activate")

    assert result is active_bundle
    assert active_bundle.status == "active"
    assert active_bundle.reviewed_at == fixed_now
    assert active_bundle.enabled_at == fixed_now
    update_filter_args = update_query.filter.call_args[0]
    assert len(update_filter_args) == 3
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_route_spec_repository.py -v
```

Expected: FAIL with `ModuleNotFoundError` for `webarchiver.routes.spec_repository`.

- [ ] **Step 3: Implement the repository**

Create `src/webarchiver/routes/spec_repository.py`:

```python
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session, selectinload

from webarchiver.db.models import RouteSpecBundle, RouteSpecRule
from webarchiver.routes.repository import normalize_apex_domain


class RouteSpecRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def create_bundle(self, *, apex_domain: str, rules: list[dict[str, object]]) -> RouteSpecBundle:
        normalized = normalize_apex_domain(apex_domain)
        latest = (
            self.db.query(RouteSpecBundle)
            .filter(RouteSpecBundle.apex_domain == normalized)
            .order_by(RouteSpecBundle.version.desc(), RouteSpecBundle.id.desc())
            .first()
        )
        bundle = RouteSpecBundle(apex_domain=normalized, status="draft", version=(latest.version + 1 if latest else 1))
        bundle.rules = [
            RouteSpecRule(
                order_index=int(rule["order_index"]),
                match_kind=str(rule["match_kind"]),
                pattern=str(rule["pattern"]),
                methods_json=list(rule["methods_json"]),
                priority=int(rule["priority"]),
                target_script_id=int(rule["target_script_id"]),
                is_terminal=bool(rule["is_terminal"]),
                note=str(rule["note"]) if rule.get("note") is not None else None,
            )
            for rule in rules
        ]
        self.db.add(bundle)
        self.db.commit()
        self.db.refresh(bundle)
        return bundle

    def get_bundle(self, bundle_id: int) -> RouteSpecBundle | None:
        return (
            self.db.query(RouteSpecBundle)
            .options(selectinload(RouteSpecBundle.rules))
            .filter(RouteSpecBundle.id == bundle_id)
            .one_or_none()
        )

    def get_active_bundle_for_domain(self, apex_domain: str) -> RouteSpecBundle | None:
        normalized = normalize_apex_domain(apex_domain)
        return (
            self.db.query(RouteSpecBundle)
            .options(selectinload(RouteSpecBundle.rules))
            .filter(
                RouteSpecBundle.apex_domain == normalized,
                RouteSpecBundle.status == "active",
            )
            .order_by(RouteSpecBundle.version.desc(), RouteSpecBundle.id.asc())
            .one_or_none()
        )

    def activate_bundle(self, *, bundle_id: int, review_note: str | None = None) -> RouteSpecBundle:
        bundle = self.db.query(RouteSpecBundle).filter(RouteSpecBundle.id == bundle_id).one()
        now = datetime.now(UTC)
        (
            self.db.query(RouteSpecBundle)
            .filter(
                RouteSpecBundle.apex_domain == bundle.apex_domain,
                RouteSpecBundle.status == "active",
                RouteSpecBundle.id != bundle.id,
            )
            .update({"status": "disabled", "disabled_at": now}, synchronize_session=False)
        )
        bundle.status = "active"
        bundle.reviewed_at = now
        bundle.review_note = review_note
        bundle.enabled_at = now
        bundle.disabled_at = None
        self.db.commit()
        self.db.refresh(bundle)
        return bundle
```

Modify `src/webarchiver/routes/__init__.py`:

```python
from __future__ import annotations

from .repository import ScriptRouteRepository, normalize_apex_domain
from .spec_repository import RouteSpecRepository

__all__ = [
    "normalize_apex_domain",
    "ScriptRouteRepository",
    "RouteSpecRepository",
]
```

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_route_spec_repository.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/routes/spec_repository.py src/webarchiver/routes/__init__.py tests/unit/test_route_spec_repository.py
git commit -m "feat: add route spec repository"
```

## Task 5: Add governed review, activation, and rollback service

**Files:**
- Create: `src/webarchiver/routes/spec_service.py`
- Create: `tests/unit/test_route_spec_service.py`

- [ ] **Step 1: Write the failing service tests**

Create `tests/unit/test_route_spec_service.py`:

```python
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from webarchiver.routes.spec_service import RouteSpecService, RouteSpecServiceError



def test_review_bundle_marks_bundle_reviewed_and_stores_validation_report() -> None:
    db = MagicMock()
    bundle = SimpleNamespace(
        id=5,
        status="draft",
        rules=[SimpleNamespace(target_script_id=7)],
        validation_report_json=None,
        reviewed_at=None,
        review_note=None,
    )
    repository = MagicMock()
    repository.get_bundle.return_value = bundle

    query = MagicMock()
    query.filter.return_value.all.return_value = [SimpleNamespace(id=7)]
    db.query.return_value = query

    service = RouteSpecService()
    fixed_now = datetime(2026, 4, 23, tzinfo=UTC)

    with patch("webarchiver.routes.spec_service.RouteSpecRepository", return_value=repository), patch(
        "webarchiver.routes.spec_service.validate_bundle_rules",
        return_value=[],
    ), patch("webarchiver.routes.spec_service.datetime") as mock_datetime:
        mock_datetime.now.return_value = fixed_now
        result = service.review_bundle(db, 5, review_note="looks good")

    assert result is bundle
    assert bundle.status == "reviewed"
    assert bundle.validation_report_json == {"valid": True, "errors": []}
    assert bundle.reviewed_at == fixed_now
    assert bundle.review_note == "looks good"
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(bundle)



def test_review_bundle_raises_when_validation_fails() -> None:
    db = MagicMock()
    bundle = SimpleNamespace(id=5, status="draft", rules=[SimpleNamespace(target_script_id=7)], validation_report_json=None)
    repository = MagicMock()
    repository.get_bundle.return_value = bundle

    query = MagicMock()
    query.filter.return_value.all.return_value = [SimpleNamespace(id=7)]
    db.query.return_value = query

    service = RouteSpecService()

    with patch("webarchiver.routes.spec_service.RouteSpecRepository", return_value=repository), patch(
        "webarchiver.routes.spec_service.validate_bundle_rules",
        return_value=["rule[0]: unsupported method FETCH"],
    ), pytest.raises(RouteSpecServiceError, match="bundle failed validation"):
        service.review_bundle(db, 5, review_note="broken")

    assert bundle.validation_report_json == {
        "valid": False,
        "errors": ["rule[0]: unsupported method FETCH"],
    }



def test_activate_bundle_requires_reviewed_status() -> None:
    db = MagicMock()
    repository = MagicMock()
    repository.get_bundle.return_value = SimpleNamespace(id=5, status="draft")

    service = RouteSpecService()

    with patch("webarchiver.routes.spec_service.RouteSpecRepository", return_value=repository), pytest.raises(
        RouteSpecServiceError,
        match="only reviewed bundles may be activated",
    ):
        service.activate_bundle(db, 5, review_note="activate")



def test_rollback_to_reviewed_reactivates_requested_bundle() -> None:
    db = MagicMock()
    bundle = SimpleNamespace(id=9, status="reviewed")
    repository = MagicMock()
    repository.get_bundle.return_value = bundle
    repository.activate_bundle.return_value = bundle

    service = RouteSpecService()

    with patch("webarchiver.routes.spec_service.RouteSpecRepository", return_value=repository):
        result = service.rollback_to_reviewed(db, 9)

    repository.activate_bundle.assert_called_once_with(bundle_id=9, review_note="rollback")
    assert result is bundle
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_route_spec_service.py -v
```

Expected: FAIL with `ModuleNotFoundError` for `webarchiver.routes.spec_service`.

- [ ] **Step 3: Implement the service**

Create `src/webarchiver/routes/spec_service.py`:

```python
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.routes.spec_repository import RouteSpecRepository
from webarchiver.routes.spec_validator import validate_bundle_rules


class RouteSpecServiceError(RuntimeError):
    pass


@dataclass(slots=True)
class RouteSpecService:
    def review_bundle(self, db: Session, bundle_id: int, *, review_note: str | None) -> object:
        repository = RouteSpecRepository(db)
        bundle = repository.get_bundle(bundle_id)
        if bundle is None:
            raise RouteSpecServiceError(f"unknown route spec bundle: {bundle_id}")

        target_script_ids = {rule.target_script_id for rule in bundle.rules}
        existing_script_ids = {
            row.id
            for row in db.query(CrawlerScript).filter(CrawlerScript.id.in_(target_script_ids)).all()
        }
        errors = validate_bundle_rules(bundle.rules, existing_script_ids=existing_script_ids)
        bundle.validation_report_json = {"valid": not errors, "errors": errors}
        if errors:
            db.commit()
            db.refresh(bundle)
            raise RouteSpecServiceError("bundle failed validation")

        now = datetime.now(UTC)
        bundle.status = "reviewed"
        bundle.reviewed_at = now
        bundle.review_note = review_note
        db.commit()
        db.refresh(bundle)
        return bundle

    def activate_bundle(self, db: Session, bundle_id: int, *, review_note: str | None) -> object:
        repository = RouteSpecRepository(db)
        bundle = repository.get_bundle(bundle_id)
        if bundle is None:
            raise RouteSpecServiceError(f"unknown route spec bundle: {bundle_id}")
        if bundle.status != "reviewed":
            raise RouteSpecServiceError("only reviewed bundles may be activated")
        return repository.activate_bundle(bundle_id=bundle_id, review_note=review_note)

    def rollback_to_reviewed(self, db: Session, bundle_id: int) -> object:
        repository = RouteSpecRepository(db)
        bundle = repository.get_bundle(bundle_id)
        if bundle is None:
            raise RouteSpecServiceError(f"unknown route spec bundle: {bundle_id}")
        if bundle.status not in {"reviewed", "active", "disabled"}:
            raise RouteSpecServiceError(f"unsupported rollback status: {bundle.status}")
        return repository.activate_bundle(bundle_id=bundle_id, review_note="rollback")
```

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_route_spec_service.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/routes/spec_service.py tests/unit/test_route_spec_service.py
git commit -m "feat: add governed route spec service"
```

## Task 6: Add active route-spec resolution and adapter output

**Files:**
- Create: `src/webarchiver/routes/spec_resolver.py`
- Create: `tests/unit/test_route_spec_resolver.py`
- Modify: `src/webarchiver/routes/__init__.py`

- [ ] **Step 1: Write the failing resolver tests**

Create `tests/unit/test_route_spec_resolver.py`:

```python
from types import SimpleNamespace

import pytest

from webarchiver.routes.spec_resolver import RouteSpecResolver


class DummyRepository:
    def __init__(self, bundle_by_domain):
        self.bundle_by_domain = bundle_by_domain

    def get_active_bundle_for_domain(self, apex_domain: str):
        return self.bundle_by_domain.get(apex_domain)



def _bundle(*rules):
    return SimpleNamespace(apex_domain="example.com", id=11, rules=list(rules))



def _rule(**overrides):
    payload = {
        "id": 21,
        "match_kind": "exact",
        "pattern": "/article/1",
        "methods_json": ["GET"],
        "priority": 100,
        "order_index": 0,
        "target_script_id": 7,
        "is_terminal": True,
    }
    payload.update(overrides)
    return SimpleNamespace(**payload)



def test_resolve_returns_highest_priority_exact_match() -> None:
    resolver = RouteSpecResolver(repository=DummyRepository({
        "example.com": _bundle(
            _rule(match_kind="prefix", pattern="/article/", priority=80, order_index=1, id=22),
            _rule(match_kind="exact", pattern="/article/1", priority=100, order_index=0, id=21),
            _rule(match_kind="regex", pattern=r"^/article/\\d+$", priority=60, order_index=2, id=23),
        )
    }))

    result = resolver.resolve(url="https://example.com/article/1", method="GET")

    assert result == {
        "bundle_id": 11,
        "rule_id": 21,
        "script_id": 7,
        "apex_domain": "example.com",
        "match_kind": "exact",
        "priority": 100,
    }



def test_resolve_continues_past_non_terminal_match() -> None:
    resolver = RouteSpecResolver(repository=DummyRepository({
        "example.com": _bundle(
            _rule(match_kind="prefix", pattern="/article/", priority=100, order_index=0, id=21, is_terminal=False, target_script_id=7),
            _rule(match_kind="exact", pattern="/article/1", priority=100, order_index=1, id=22, is_terminal=True, target_script_id=9),
        )
    }))

    result = resolver.resolve(url="https://example.com/article/1", method="GET")

    assert result["script_id"] == 9
    assert result["rule_id"] == 22



def test_resolve_returns_none_when_domain_has_no_active_bundle() -> None:
    resolver = RouteSpecResolver(repository=DummyRepository({}))
    assert resolver.resolve(url="https://missing.com/", method="GET") is None



def test_resolve_respects_method_filtering_before_matching() -> None:
    resolver = RouteSpecResolver(repository=DummyRepository({
        "example.com": _bundle(_rule(methods_json=["POST"]))
    }))

    with pytest.raises(LookupError, match="No route spec rule matched URL"):
        resolver.resolve(url="https://example.com/article/1", method="GET")
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_route_spec_resolver.py -v
```

Expected: FAIL with `ModuleNotFoundError` for `webarchiver.routes.spec_resolver`.

- [ ] **Step 3: Implement the resolver**

Create `src/webarchiver/routes/spec_resolver.py`:

```python
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

from webarchiver.routes.resolver import extract_apex_domain


@dataclass(slots=True)
class RouteSpecResolver:
    repository: object

    def resolve(self, *, url: str, method: str) -> dict[str, object] | None:
        parsed = urlparse(url)
        apex_domain = extract_apex_domain(url)
        bundle = self.repository.get_active_bundle_for_domain(apex_domain)
        if bundle is None:
            return None

        path = parsed.path or "/"
        ordered_rules = sorted(bundle.rules, key=lambda rule: (-rule.priority, rule.order_index, rule.id))
        matched_result: dict[str, object] | None = None

        for rule in ordered_rules:
            if method not in rule.methods_json:
                continue
            if rule.match_kind == "exact" and path != rule.pattern:
                continue
            if rule.match_kind == "prefix" and not path.startswith(rule.pattern):
                continue
            if rule.match_kind == "regex" and re.match(rule.pattern, path) is None:
                continue

            matched_result = {
                "bundle_id": bundle.id,
                "rule_id": rule.id,
                "script_id": rule.target_script_id,
                "apex_domain": apex_domain,
                "match_kind": rule.match_kind,
                "priority": rule.priority,
            }
            if rule.is_terminal:
                return matched_result

        if matched_result is not None:
            return matched_result
        raise LookupError(f"No route spec rule matched URL for apex domain: {apex_domain}")
```

Update `src/webarchiver/routes/__init__.py`:

```python
from .spec_resolver import RouteSpecResolver
```

and include it in `__all__`.

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_route_spec_resolver.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/routes/spec_resolver.py src/webarchiver/routes/__init__.py tests/unit/test_route_spec_resolver.py
git commit -m "feat: resolve active route spec bundles"
```

## Task 7: Cut `ScriptExecutionService.execute_url()` over to route specs first

**Files:**
- Modify: `src/webarchiver/script_service.py`
- Modify: `tests/unit/test_script_service.py`

- [ ] **Step 1: Write the failing script-service tests**

Add to `tests/unit/test_script_service.py`:

```python
import pytest

from webarchiver.script_loader import ScriptNotFoundError



def test_execute_url_prefers_active_route_spec_bundle(monkeypatch) -> None:
    service = ScriptExecutionService()
    db = MagicMock()
    expected = object()

    resolver = MagicMock()
    resolver.resolve.return_value = {"script_id": 9}
    monkeypatch.setattr("webarchiver.script_service.RouteSpecResolver", lambda repository: resolver)
    monkeypatch.setattr("webarchiver.script_service.RouteSpecRepository", lambda db_arg: object())
    monkeypatch.setattr(
        service,
        "execute_with_script",
        lambda db_arg, *, url, script_id: expected if (db_arg, url, script_id) == (db, "https://example.com/x", 9) else None,
    )

    result = service.execute_url(db, "https://example.com/x")

    assert result is expected



def test_execute_url_falls_back_to_legacy_router_when_no_active_route_spec(monkeypatch) -> None:
    service = ScriptExecutionService()
    db = MagicMock()
    module = type("Module", (), {"__file__": "/tmp/script.py"})()
    script = SimpleNamespace(id=5)
    expected = object()

    resolver = MagicMock()
    resolver.resolve.return_value = None
    monkeypatch.setattr("webarchiver.script_service.RouteSpecResolver", lambda repository: resolver)
    monkeypatch.setattr("webarchiver.script_service.RouteSpecRepository", lambda db_arg: object())
    monkeypatch.setattr("webarchiver.script_service.resolve_script_for_url", lambda url: module)
    db.query.return_value.filter.return_value.one_or_none.return_value = script
    monkeypatch.setattr(
        service,
        "execute_with_script",
        lambda db_arg, *, url, script_id: expected if script_id == 5 else None,
    )

    result = service.execute_url(db, "https://example.com")

    assert result is expected



def test_execute_url_raises_when_active_route_spec_domain_has_no_matching_rule(monkeypatch) -> None:
    service = ScriptExecutionService()
    db = MagicMock()

    resolver = MagicMock()
    resolver.resolve.side_effect = LookupError("No route spec rule matched URL for apex domain: example.com")
    monkeypatch.setattr("webarchiver.script_service.RouteSpecResolver", lambda repository: resolver)
    monkeypatch.setattr("webarchiver.script_service.RouteSpecRepository", lambda db_arg: object())

    with pytest.raises(ScriptNotFoundError, match="No route spec rule matched URL for apex domain: example.com"):
        service.execute_url(db, "https://example.com/missing")
```

- [ ] **Step 2: Run the focused tests to verify they fail**

Run:

```bash
python3 -m pytest tests/unit/test_script_service.py::test_execute_url_prefers_active_route_spec_bundle tests/unit/test_script_service.py::test_execute_url_falls_back_to_legacy_router_when_no_active_route_spec tests/unit/test_script_service.py::test_execute_url_raises_when_active_route_spec_domain_has_no_matching_rule -v
```

Expected: FAIL because `script_service.py` does not yet import or use the new route-spec resolver.

- [ ] **Step 3: Implement route-spec-first execution with legacy fallback**

Modify `src/webarchiver/script_service.py` imports:

```python
from webarchiver.routes.spec_repository import RouteSpecRepository
from webarchiver.routes.spec_resolver import RouteSpecResolver
```

Replace `execute_url()` in `src/webarchiver/script_service.py` with:

```python
    def execute_url(self, db: Session, url: str) -> ScriptExecutionResult:
        resolver = RouteSpecResolver(repository=RouteSpecRepository(db))
        try:
            route_spec_result = resolver.resolve(url=url, method="GET")
        except LookupError as exc:
            raise ScriptNotFoundError(str(exc)) from exc

        if route_spec_result is not None:
            return self.execute_with_script(db, url=url, script_id=int(route_spec_result["script_id"]))

        module = resolve_script_for_url(url)
        script = db.query(CrawlerScript).filter(CrawlerScript.script_path == (module.__file__ or "")).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Script not registered for path: {module.__file__}")
        return self.execute_with_script(db, url=url, script_id=script.id)
```

- [ ] **Step 4: Run the focused tests to verify they pass**

Run:

```bash
python3 -m pytest tests/unit/test_script_service.py::test_execute_url_prefers_active_route_spec_bundle tests/unit/test_script_service.py::test_execute_url_falls_back_to_legacy_router_when_no_active_route_spec tests/unit/test_script_service.py::test_execute_url_raises_when_active_route_spec_domain_has_no_matching_rule -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/script_service.py tests/unit/test_script_service.py
git commit -m "feat: cut execute_url over to route specs"
```

## Task 8: Run the merged regression slice

**Files:**
- Modify: none
- Test: `tests/unit/test_route_spec_models.py`
- Test: `tests/unit/test_route_spec_validator.py`
- Test: `tests/unit/test_route_spec_repository.py`
- Test: `tests/unit/test_route_spec_service.py`
- Test: `tests/unit/test_route_spec_resolver.py`
- Test: `tests/unit/test_script_service.py`
- Test: `tests/unit/test_db_models.py`
- Test: `tests/unit/test_route_repository.py`
- Test: `tests/unit/test_route_resolver.py`
- Test: `tests/unit/test_router.py`
- Test: `tests/unit/test_generated_workflow.py`

- [ ] **Step 1: Run the route-spec regression slice**

Run:

```bash
python3 -m pytest tests/unit/test_route_spec_models.py tests/unit/test_route_spec_validator.py tests/unit/test_route_spec_repository.py tests/unit/test_route_spec_service.py tests/unit/test_route_spec_resolver.py tests/unit/test_script_service.py tests/unit/test_db_models.py tests/unit/test_route_repository.py tests/unit/test_route_resolver.py tests/unit/test_router.py tests/unit/test_generated_workflow.py -v
```

Expected: PASS.

- [ ] **Step 2: Run the full unit suite**

Run:

```bash
python3 -m pytest tests/unit -v
```

Expected: PASS.

- [ ] **Step 3: Commit the plan document checkpoint**

```bash
git add docs/superpowers/plans/2026-04-23-active-governed-route-spec-runtime-cutover-mvp.md
git commit -m "docs: record route spec cutover plan"
```
