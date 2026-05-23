# Frontier Ready Queue Topic-Aware Claim Ordering Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Persist `topic_score_bucket` and `branch_yield_score` on `frontier_ready_queue` rows and use them as primary claim ordering signals so URL selection inside a ready bucket favors topic-relevant, high-yield candidates.

**Architecture:** Add two integer columns to `frontier_ready_queue`. `sync_frontier_ready_queue_item()` populates them from the already-available `RuntimeFrontierItem.topic_hit_score` and `RuntimeFrontierItem.branch_yield_score`. `claim_next_frontier_ready_queue_item()` and `frontier_ready_queue_claim_preview()` insert the two new columns into the existing `ORDER BY` clause between `ready_bucket` and `ready_at`. A new composite index supports the updated ordering. `row_key_json.claim_ordering_evidence` records the bucketed values for operator visibility.

**Tech Stack:** Python, SQLAlchemy 2.x, Alembic, PostgreSQL (JSONB), pytest.

Spec: `docs/superpowers/specs/2026-05-22-frontier-ready-queue-topic-aware-claim-ordering-design.md`

---

### Task 1: Add helper functions for bucketing

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/application/frontier.py`

- [ ] **Step 1: Write failing tests for both helpers**

Add to `tests/unit/test_frontier_runner.py` (place near other module-level helper tests; pick a unique location near top of file or near similar `_topic_score_bucket` references):

```python
from webarchiver.application.frontier import (
    _ready_queue_topic_score_bucket,
    _ready_queue_branch_yield_score,
)


def test_ready_queue_topic_score_bucket_clamps_score_to_zero_through_ten() -> None:
    assert _ready_queue_topic_score_bucket(0) == 0
    assert _ready_queue_topic_score_bucket(9) == 0
    assert _ready_queue_topic_score_bucket(10) == 1
    assert _ready_queue_topic_score_bucket(55) == 5
    assert _ready_queue_topic_score_bucket(99) == 9
    assert _ready_queue_topic_score_bucket(100) == 10
    assert _ready_queue_topic_score_bucket(150) == 10
    assert _ready_queue_topic_score_bucket(-5) == 0


def test_ready_queue_topic_score_bucket_treats_invalid_inputs_as_zero() -> None:
    assert _ready_queue_topic_score_bucket(None) == 0
    assert _ready_queue_topic_score_bucket(True) == 0
    assert _ready_queue_topic_score_bucket(False) == 0
    assert _ready_queue_topic_score_bucket("75") == 0
    assert _ready_queue_topic_score_bucket(float("nan")) == 0


def test_ready_queue_branch_yield_score_rounds_and_clamps_to_postgres_int_range() -> None:
    assert _ready_queue_branch_yield_score(0) == 0
    assert _ready_queue_branch_yield_score(12) == 12
    assert _ready_queue_branch_yield_score(-7) == -7
    assert _ready_queue_branch_yield_score(12.4) == 12
    assert _ready_queue_branch_yield_score(12.6) == 13
    assert _ready_queue_branch_yield_score(2_147_483_648) == 2_147_483_647
    assert _ready_queue_branch_yield_score(-2_147_483_649) == -2_147_483_648


def test_ready_queue_branch_yield_score_treats_invalid_inputs_as_zero() -> None:
    assert _ready_queue_branch_yield_score(None) == 0
    assert _ready_queue_branch_yield_score(True) == 0
    assert _ready_queue_branch_yield_score(False) == 0
    assert _ready_queue_branch_yield_score("12") == 0
    assert _ready_queue_branch_yield_score(float("nan")) == 0
    assert _ready_queue_branch_yield_score(float("inf")) == 0
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/unit/test_frontier_runner.py::test_ready_queue_topic_score_bucket_clamps_score_to_zero_through_ten tests/unit/test_frontier_runner.py::test_ready_queue_topic_score_bucket_treats_invalid_inputs_as_zero tests/unit/test_frontier_runner.py::test_ready_queue_branch_yield_score_rounds_and_clamps_to_postgres_int_range tests/unit/test_frontier_runner.py::test_ready_queue_branch_yield_score_treats_invalid_inputs_as_zero -q`

Expected: FAIL with `ImportError` because the helpers don't exist.

- [ ] **Step 3: Implement helpers**

Add to `src/webarchiver/application/frontier.py` immediately after the existing `_topic_score_bucket()` (currently around line 229). Do not rename or modify the existing string-bucket helper.

```python
import math

_POSTGRES_INT_MIN = -2_147_483_648
_POSTGRES_INT_MAX = 2_147_483_647


def _ready_queue_topic_score_bucket(value: object) -> int:
    """Map a 0-100 topic hit score to a 0-10 integer bucket for ready queue ordering.

    Returns 0 for None, bool, NaN, or non-numeric input. Numeric input is clamped to
    [0, 100] before integer-dividing by 10, then clamped to [0, 10].
    """
    if value is None or isinstance(value, bool):
        return 0
    if not isinstance(value, (int, float)):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    score = int(value)
    if score < 0:
        score = 0
    elif score > 100:
        score = 100
    bucket = score // 10
    if bucket < 0:
        bucket = 0
    elif bucket > 10:
        bucket = 10
    return bucket


def _ready_queue_branch_yield_score(value: object) -> int:
    """Coerce a branch yield score to a PostgreSQL-safe integer for ready queue ordering.

    Returns 0 for None, bool, NaN, infinity, or non-numeric input. Otherwise rounds to
    the nearest integer and clamps to PostgreSQL INTEGER range.
    """
    if value is None or isinstance(value, bool):
        return 0
    if not isinstance(value, (int, float)):
        return 0
    if isinstance(value, float) and not math.isfinite(value):
        return 0
    rounded = int(round(value))
    if rounded < _POSTGRES_INT_MIN:
        return _POSTGRES_INT_MIN
    if rounded > _POSTGRES_INT_MAX:
        return _POSTGRES_INT_MAX
    return rounded
```

If `import math` is already imported at the top of the module, do not add a duplicate import.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/unit/test_frontier_runner.py::test_ready_queue_topic_score_bucket_clamps_score_to_zero_through_ten tests/unit/test_frontier_runner.py::test_ready_queue_topic_score_bucket_treats_invalid_inputs_as_zero tests/unit/test_frontier_runner.py::test_ready_queue_branch_yield_score_rounds_and_clamps_to_postgres_int_range tests/unit/test_frontier_runner.py::test_ready_queue_branch_yield_score_treats_invalid_inputs_as_zero -q`

Expected: PASS (4 passed).

- [ ] **Step 5: Commit**

```bash
git add tests/unit/test_frontier_runner.py src/webarchiver/application/frontier.py
git commit -m "feat: add ready queue topic-bucket and branch-yield helpers"
```

---

### Task 2: Add columns and composite index to FrontierReadyQueue model

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/db/models.py`

- [ ] **Step 1: Write failing model attribute test**

Add to `tests/unit/test_frontier_runner.py`:

```python
from webarchiver.db.models import FrontierReadyQueue


def test_frontier_ready_queue_model_exposes_topic_aware_claim_columns() -> None:
    columns = {c.name for c in FrontierReadyQueue.__table__.columns}
    assert "topic_score_bucket" in columns
    assert "branch_yield_score" in columns

    topic_col = FrontierReadyQueue.__table__.columns["topic_score_bucket"]
    yield_col = FrontierReadyQueue.__table__.columns["branch_yield_score"]
    assert topic_col.nullable is False
    assert yield_col.nullable is False

    index_names = {ix.name for ix in FrontierReadyQueue.__table__.indexes}
    assert "ix_frontier_ready_queue_topic_claim_ordering" in index_names

    topic_index = next(
        ix
        for ix in FrontierReadyQueue.__table__.indexes
        if ix.name == "ix_frontier_ready_queue_topic_claim_ordering"
    )
    column_names = [c.name for c in topic_index.columns]
    assert column_names == [
        "shard_id",
        "ready_bucket",
        "topic_score_bucket",
        "branch_yield_score",
        "ready_at",
        "priority_desc",
        "url_id",
    ]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/test_frontier_runner.py::test_frontier_ready_queue_model_exposes_topic_aware_claim_columns -q`

Expected: FAIL because the columns and index do not exist.

- [ ] **Step 3: Add columns and index to model**

In `src/webarchiver/db/models.py`, modify the `FrontierReadyQueue` class (currently at line 726). Add the new index to `__table_args__` and the new columns after `priority_score`:

```python
class FrontierReadyQueue(TimestampMixin, Base):
    __tablename__ = "frontier_ready_queue"
    __table_args__ = (
        UniqueConstraint("url_id", name="uq_frontier_ready_queue_url"),
        Index(
            "ix_frontier_ready_queue_ready_claim",
            "shard_id",
            "ready_bucket",
            "ready_at",
            "priority_desc",
            "url_id",
        ),
        Index(
            "ix_frontier_ready_queue_topic_claim_ordering",
            "shard_id",
            "ready_bucket",
            sa.desc("topic_score_bucket"),
            sa.desc("branch_yield_score"),
            "ready_at",
            "priority_desc",
            "url_id",
        ),
        Index("ix_frontier_ready_queue_state", "crawl_status", "ready_at"),
        Index("ix_frontier_ready_queue_apex", "apex_domain_id", "ready_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), nullable=False)
    topic_frontier_state_id: Mapped[int | None] = mapped_column(ForeignKey("topic_frontier_states.id"), nullable=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), nullable=False)
    full_domain_id: Mapped[int] = mapped_column(ForeignKey("full_domains.id"), nullable=False)
    shard_id: Mapped[int] = mapped_column(Integer, nullable=False)
    ready_bucket: Mapped[int] = mapped_column(Integer, nullable=False)
    ready_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    priority_desc: Mapped[int] = mapped_column(Integer, nullable=False)
    priority_score: Mapped[int] = mapped_column(Integer, nullable=False)
    topic_score_bucket: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    branch_yield_score: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    crawl_status: Mapped[str] = mapped_column(String(32), nullable=False)
    eligible_by_domain: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    suppression_hint: Mapped[str | None] = mapped_column(String(120), nullable=True)
    should_render: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    canonical_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    host_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    row_key_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
```

If `sa` is not imported in this module, check the existing imports at the top — the file already imports SQLAlchemy. If `Index` and `desc` need a different syntax, adapt to the existing pattern: most similar codebases use either `sa.desc(col)` or `sa.text("topic_score_bucket DESC")`. If unsure, run `grep -n "import sqlalchemy\|from sqlalchemy" src/webarchiver/db/models.py | head -5` to confirm the available alias, and use `sa.desc("topic_score_bucket")` if `sa` is the alias or `desc("topic_score_bucket")` if `desc` is imported directly.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/test_frontier_runner.py::test_frontier_ready_queue_model_exposes_topic_aware_claim_columns -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add tests/unit/test_frontier_runner.py src/webarchiver/db/models.py
git commit -m "feat: add topic-aware claim columns and index to FrontierReadyQueue model"
```

---

### Task 3: Create Alembic migration for the new columns and index

**Files:**
- Create: `migrations/versions/0044_add_frontier_ready_queue_topic_claim_columns.py`
- Modify: `tests/unit/test_alembic_version_table.py`

- [ ] **Step 1: Write failing migration test**

Open `tests/unit/test_alembic_version_table.py` and locate the test that asserts the migration chain. Search for the existing `down_revision` chain or migration count assertion. If the test enumerates known revisions, add `"0044_add_frontier_ready_queue_topic_claim_columns"` to the expected list. If the test only counts migrations or asserts the head revision, update it to reference `"0044_add_frontier_ready_queue_topic_claim_columns"` as the new head.

Concrete edit pattern: find the highest existing revision string (`"0043_add_generated_crawler_automation_request_completion"`) in the test file. Add a new assertion or extend the chain to include the 0044 revision. Do not change unrelated test logic. If the test file does not enumerate revisions, instead add a new test:

```python
def test_alembic_chain_includes_frontier_ready_queue_topic_claim_columns() -> None:
    from migrations.versions import (
        _0044_add_frontier_ready_queue_topic_claim_columns as migration,
    )

    assert migration.revision == "0044_add_frontier_ready_queue_topic_claim_columns"
    assert migration.down_revision == "0043_add_generated_crawler_automation_request_completion"
```

(Module names with leading digits are not legal Python identifiers, so this import will not work directly. If you go the test route, instead use `importlib.util.spec_from_file_location` to load the migration file from disk. Otherwise, simply update the existing chain assertion.)

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/test_alembic_version_table.py -q`

Expected: FAIL because the new migration file does not exist or is not in the chain.

- [ ] **Step 3: Create the migration file**

Create `migrations/versions/0044_add_frontier_ready_queue_topic_claim_columns.py`:

```python
"""Add topic-aware claim ordering columns to frontier_ready_queue."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0044_add_frontier_ready_queue_topic_claim_columns"
down_revision = "0043_add_generated_crawler_automation_request_completion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "frontier_ready_queue",
        sa.Column(
            "topic_score_bucket",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "frontier_ready_queue",
        sa.Column(
            "branch_yield_score",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.create_index(
        "ix_frontier_ready_queue_topic_claim_ordering",
        "frontier_ready_queue",
        [
            "shard_id",
            "ready_bucket",
            sa.text("topic_score_bucket DESC"),
            sa.text("branch_yield_score DESC"),
            "ready_at",
            "priority_desc",
            "url_id",
        ],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_frontier_ready_queue_topic_claim_ordering",
        table_name="frontier_ready_queue",
    )
    op.drop_column("frontier_ready_queue", "branch_yield_score")
    op.drop_column("frontier_ready_queue", "topic_score_bucket")
```

Verify the down_revision matches the current head by running `ls migrations/versions/ | sort | tail -5` and confirming `0043_add_generated_crawler_automation_request_completion.py` is the highest-numbered file. If a different file is the head, update `down_revision` accordingly.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/test_alembic_version_table.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add migrations/versions/0044_add_frontier_ready_queue_topic_claim_columns.py tests/unit/test_alembic_version_table.py
git commit -m "feat: migrate frontier_ready_queue with topic-aware claim columns"
```

---

### Task 4: Sync writes topic_score_bucket and branch_yield_score

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/application/frontier.py`

- [ ] **Step 1: Write failing test for sync writing new columns**

Open `tests/unit/test_frontier_runner.py` and find `test_sync_frontier_ready_queue_item_materializes_compact_ready_row` (line ~10344). Read it to understand the existing fixtures. Then add a new test immediately after it:

```python
def test_sync_frontier_ready_queue_item_persists_topic_score_bucket_and_branch_yield_score() -> None:
    db, runner, item = _make_runner_with_ready_queue_item(
        topic_hit_score=72,
        branch_yield_score=18,
    )

    row = runner.sync_frontier_ready_queue_item(db, item)
    db.flush()

    assert row.topic_score_bucket == 7
    assert row.branch_yield_score == 18

    evidence = (row.row_key_json or {}).get("claim_ordering_evidence") or {}
    assert evidence.get("profile") == "frontier-ready-queue-topic-aware-claim-ordering-v1"
    assert evidence.get("topic_score_bucket") == 7
    assert evidence.get("branch_yield_score") == 18
    limitations = evidence.get("limitations") or []
    assert "bucketed_topic_score_only" in limitations
    assert "not_runtime_recompute_at_claim" in limitations
    assert "not_replacement_for_priority_score" in limitations


def test_sync_frontier_ready_queue_item_clamps_invalid_topic_and_branch_yield_inputs() -> None:
    db, runner, item = _make_runner_with_ready_queue_item(
        topic_hit_score=None,
        branch_yield_score=float("nan"),
    )

    row = runner.sync_frontier_ready_queue_item(db, item)
    db.flush()

    assert row.topic_score_bucket == 0
    assert row.branch_yield_score == 0


def test_sync_frontier_ready_queue_item_refreshes_existing_row_topic_columns() -> None:
    db, runner, item = _make_runner_with_ready_queue_item(
        topic_hit_score=20,
        branch_yield_score=5,
    )
    runner.sync_frontier_ready_queue_item(db, item)
    db.flush()

    item.topic_hit_score = 95
    item.branch_yield_score = 30

    row = runner.sync_frontier_ready_queue_item(db, item)
    db.flush()

    assert row.topic_score_bucket == 9
    assert row.branch_yield_score == 30
```

`_make_runner_with_ready_queue_item` is a hypothetical fixture name. Look in `tests/unit/test_frontier_runner.py` near `test_sync_frontier_ready_queue_item_materializes_compact_ready_row` for the actual fixture pattern used by that test. Replicate that pattern for the new tests, parametrizing the `topic_hit_score` and `branch_yield_score` on the `RuntimeFrontierItem`. If the existing test inlines its setup, inline the same setup in the new tests rather than introducing a fixture.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/unit/test_frontier_runner.py::test_sync_frontier_ready_queue_item_persists_topic_score_bucket_and_branch_yield_score tests/unit/test_frontier_runner.py::test_sync_frontier_ready_queue_item_clamps_invalid_topic_and_branch_yield_inputs tests/unit/test_frontier_runner.py::test_sync_frontier_ready_queue_item_refreshes_existing_row_topic_columns -q`

Expected: FAIL — `topic_score_bucket` is 0 (default) and `claim_ordering_evidence` does not exist in `row_key_json`.

- [ ] **Step 3: Update sync to write new columns and evidence**

In `src/webarchiver/application/frontier.py`, locate `sync_frontier_ready_queue_item` (line ~1766). The function body assigns to `row.priority_score = int(item.hints.priority_hint)` (line ~1811) and writes `row.row_key_json = ready_key` (line ~1818). Modify the body so that:

1. Before assigning columns, compute the bucketed values:

```python
        topic_score_bucket = _ready_queue_topic_score_bucket(
            getattr(item, "topic_hit_score", 0)
        )
        branch_yield_score_int = _ready_queue_branch_yield_score(
            getattr(item, "branch_yield_score", None)
        )
```

2. Assign the new columns alongside `priority_score` and the others:

```python
        row.priority_score = int(item.hints.priority_hint)
        row.topic_score_bucket = topic_score_bucket
        row.branch_yield_score = branch_yield_score_int
```

3. Inject claim ordering evidence into the `ready_key` dict before assigning to `row.row_key_json`. Replace `row.row_key_json = ready_key` with:

```python
        ready_key_with_evidence = dict(ready_key)
        ready_key_with_evidence["claim_ordering_evidence"] = {
            "profile": "frontier-ready-queue-topic-aware-claim-ordering-v1",
            "topic_score_bucket": topic_score_bucket,
            "branch_yield_score": branch_yield_score_int,
            "limitations": [
                "bucketed_topic_score_only",
                "not_runtime_recompute_at_claim",
                "not_replacement_for_priority_score",
            ],
        }
        row.row_key_json = ready_key_with_evidence
```

The `dict(ready_key)` copy is important: `ready_key` is reused by the caller, and mutating it directly would leak the evidence field into other consumers of `frontier_ready_row_key()`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/unit/test_frontier_runner.py::test_sync_frontier_ready_queue_item_persists_topic_score_bucket_and_branch_yield_score tests/unit/test_frontier_runner.py::test_sync_frontier_ready_queue_item_clamps_invalid_topic_and_branch_yield_inputs tests/unit/test_frontier_runner.py::test_sync_frontier_ready_queue_item_refreshes_existing_row_topic_columns -q`

Expected: PASS (3 passed).

- [ ] **Step 5: Run the full sync test group to catch regressions**

Run: `pytest tests/unit/test_frontier_runner.py -k "sync_frontier_ready_queue or reconcile_frontier_ready_queue" -q`

Expected: PASS. If any pre-existing test fails because it now sees a `claim_ordering_evidence` key in `row_key_json`, update the assertion to accept the new key (the existing test should not assert exact `row_key_json` equality; if it does, narrow the assertion to specific subkeys).

- [ ] **Step 6: Commit**

```bash
git add tests/unit/test_frontier_runner.py src/webarchiver/application/frontier.py
git commit -m "feat: persist topic and branch yield evidence on ready queue rows"
```

---

### Task 5: Claim ordering uses topic_score_bucket DESC then branch_yield_score DESC

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/application/frontier.py`

- [ ] **Step 1: Write failing test for topic-aware claim order**

Add to `tests/unit/test_frontier_runner.py`. Look near `test_claim_next_frontier_ready_queue_item_claims_first_ready_row_by_hot_key_order` (line ~11259) for the existing fixture pattern. Replicate it to seed three rows with the same `shard_id` and `ready_bucket` but different `topic_score_bucket` and `branch_yield_score` values:

```python
def test_claim_next_frontier_ready_queue_item_prefers_higher_topic_score_bucket_within_ready_bucket() -> None:
    db, runner = _make_runner_with_three_ready_rows(
        rows=[
            {
                "url_id": 101,
                "shard_id": 0,
                "ready_bucket": 5,
                "topic_score_bucket": 2,
                "branch_yield_score": 50,
                "ready_at_seconds_ago": 30,
                "priority_desc": -100,
            },
            {
                "url_id": 102,
                "shard_id": 0,
                "ready_bucket": 5,
                "topic_score_bucket": 8,
                "branch_yield_score": 0,
                "ready_at_seconds_ago": 10,
                "priority_desc": 0,
            },
            {
                "url_id": 103,
                "shard_id": 0,
                "ready_bucket": 5,
                "topic_score_bucket": 5,
                "branch_yield_score": 30,
                "ready_at_seconds_ago": 60,
                "priority_desc": -200,
            },
        ]
    )

    result = runner.claim_next_frontier_ready_queue_item(db, limit=10)

    assert result.get("status") == "claimed"
    assert result.get("ready_queue_id") is not None
    claimed_url_id = (result.get("claim") or {}).get("url_id")
    assert claimed_url_id == 102


def test_claim_next_frontier_ready_queue_item_breaks_topic_bucket_ties_with_branch_yield_score() -> None:
    db, runner = _make_runner_with_three_ready_rows(
        rows=[
            {
                "url_id": 201,
                "shard_id": 0,
                "ready_bucket": 5,
                "topic_score_bucket": 7,
                "branch_yield_score": 5,
                "ready_at_seconds_ago": 5,
                "priority_desc": 0,
            },
            {
                "url_id": 202,
                "shard_id": 0,
                "ready_bucket": 5,
                "topic_score_bucket": 7,
                "branch_yield_score": 40,
                "ready_at_seconds_ago": 90,
                "priority_desc": 0,
            },
            {
                "url_id": 203,
                "shard_id": 0,
                "ready_bucket": 5,
                "topic_score_bucket": 7,
                "branch_yield_score": 20,
                "ready_at_seconds_ago": 30,
                "priority_desc": 0,
            },
        ]
    )

    result = runner.claim_next_frontier_ready_queue_item(db, limit=10)

    claimed_url_id = (result.get("claim") or {}).get("url_id")
    assert claimed_url_id == 202


def test_claim_next_frontier_ready_queue_item_falls_back_to_ready_at_when_topic_and_yield_tie() -> None:
    db, runner = _make_runner_with_three_ready_rows(
        rows=[
            {
                "url_id": 301,
                "shard_id": 0,
                "ready_bucket": 5,
                "topic_score_bucket": 5,
                "branch_yield_score": 10,
                "ready_at_seconds_ago": 30,
                "priority_desc": 0,
            },
            {
                "url_id": 302,
                "shard_id": 0,
                "ready_bucket": 5,
                "topic_score_bucket": 5,
                "branch_yield_score": 10,
                "ready_at_seconds_ago": 60,
                "priority_desc": 0,
            },
            {
                "url_id": 303,
                "shard_id": 0,
                "ready_bucket": 5,
                "topic_score_bucket": 5,
                "branch_yield_score": 10,
                "ready_at_seconds_ago": 90,
                "priority_desc": 0,
            },
        ]
    )

    result = runner.claim_next_frontier_ready_queue_item(db, limit=10)

    claimed_url_id = (result.get("claim") or {}).get("url_id")
    assert claimed_url_id == 303
```

`_make_runner_with_three_ready_rows` is a helper you will need to write or adapt. Look at `test_claim_next_frontier_ready_queue_item_claims_first_ready_row_by_hot_key_order` for the existing pattern. The helper should seed `FrontierReadyQueue` rows with `crawl_status="queued"`, `eligible_by_domain=True`, `suppression_hint=None`, FK references to URLs / domains / topic states, and the parametrized columns. Reuse the fixture style already in the file rather than introducing a new pattern.

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/unit/test_frontier_runner.py::test_claim_next_frontier_ready_queue_item_prefers_higher_topic_score_bucket_within_ready_bucket tests/unit/test_frontier_runner.py::test_claim_next_frontier_ready_queue_item_breaks_topic_bucket_ties_with_branch_yield_score tests/unit/test_frontier_runner.py::test_claim_next_frontier_ready_queue_item_falls_back_to_ready_at_when_topic_and_yield_tie -q`

Expected: FAIL — current order is `ready_at ASC, priority_desc ASC`, so the first test claims url 102 only by accident if its `ready_at` happens to be first; the second test claims url 201 (earliest ready_at) instead of 202.

- [ ] **Step 3: Update claim ordering**

In `src/webarchiver/application/frontier.py`, locate the `order_by(...)` call inside `claim_next_frontier_ready_queue_item` (line ~2332). Replace:

```python
            query.order_by(
                FrontierReadyQueue.shard_id.asc(),
                FrontierReadyQueue.ready_bucket.asc(),
                FrontierReadyQueue.ready_at.asc(),
                FrontierReadyQueue.priority_desc.asc(),
                FrontierReadyQueue.url_id.asc(),
            )
```

with:

```python
            query.order_by(
                FrontierReadyQueue.shard_id.asc(),
                FrontierReadyQueue.ready_bucket.asc(),
                FrontierReadyQueue.topic_score_bucket.desc(),
                FrontierReadyQueue.branch_yield_score.desc(),
                FrontierReadyQueue.ready_at.asc(),
                FrontierReadyQueue.priority_desc.asc(),
                FrontierReadyQueue.url_id.asc(),
            )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/unit/test_frontier_runner.py::test_claim_next_frontier_ready_queue_item_prefers_higher_topic_score_bucket_within_ready_bucket tests/unit/test_frontier_runner.py::test_claim_next_frontier_ready_queue_item_breaks_topic_bucket_ties_with_branch_yield_score tests/unit/test_frontier_runner.py::test_claim_next_frontier_ready_queue_item_falls_back_to_ready_at_when_topic_and_yield_tie -q`

Expected: PASS (3 passed).

- [ ] **Step 5: Run the full claim test group to catch regressions**

Run: `pytest tests/unit/test_frontier_runner.py -k "claim_next_frontier_ready_queue or claim_frontier_ready_queue" -q`

Expected: PASS. If a pre-existing claim test fails because it relied on `ready_at` being the third sort key, update the test to seed equal `topic_score_bucket` and `branch_yield_score` values across rows so its `ready_at` ordering still applies.

- [ ] **Step 6: Commit**

```bash
git add tests/unit/test_frontier_runner.py src/webarchiver/application/frontier.py
git commit -m "feat: order ready queue claims by topic bucket and branch yield first"
```

---

### Task 6: Claim preview ordering matches claim ordering

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/application/frontier.py`

- [ ] **Step 1: Write failing test for preview ordering**

Add to `tests/unit/test_frontier_runner.py`:

```python
def test_frontier_ready_queue_claim_preview_orders_by_topic_score_bucket_within_ready_bucket() -> None:
    db, runner = _make_runner_with_three_ready_rows(
        rows=[
            {
                "url_id": 401,
                "shard_id": 0,
                "ready_bucket": 5,
                "topic_score_bucket": 3,
                "branch_yield_score": 0,
                "ready_at_seconds_ago": 5,
                "priority_desc": 0,
            },
            {
                "url_id": 402,
                "shard_id": 0,
                "ready_bucket": 5,
                "topic_score_bucket": 9,
                "branch_yield_score": 0,
                "ready_at_seconds_ago": 90,
                "priority_desc": 0,
            },
            {
                "url_id": 403,
                "shard_id": 0,
                "ready_bucket": 5,
                "topic_score_bucket": 6,
                "branch_yield_score": 0,
                "ready_at_seconds_ago": 30,
                "priority_desc": 0,
            },
        ]
    )

    result = runner.frontier_ready_queue_claim_preview(db, limit=10)

    items = result.get("items") or []
    url_ids = [item.get("url_id") for item in items]
    assert url_ids[:3] == [402, 403, 401]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/unit/test_frontier_runner.py::test_frontier_ready_queue_claim_preview_orders_by_topic_score_bucket_within_ready_bucket -q`

Expected: FAIL.

- [ ] **Step 3: Update preview ordering**

In `src/webarchiver/application/frontier.py`, locate `frontier_ready_queue_claim_preview` (line ~1879). Find the `order_by(...)` call inside the function. Update it to match the new claim ordering:

```python
            FrontierReadyQueue.shard_id.asc(),
            FrontierReadyQueue.ready_bucket.asc(),
            FrontierReadyQueue.topic_score_bucket.desc(),
            FrontierReadyQueue.branch_yield_score.desc(),
            FrontierReadyQueue.ready_at.asc(),
            FrontierReadyQueue.priority_desc.asc(),
            FrontierReadyQueue.url_id.asc(),
```

If the function uses a shared helper for the order key (e.g. a tuple constant), check whether claim and preview already share it. If they do, the previous task already updated both; in that case this step is a no-op and the new test should already pass. Verify by re-running the test.

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/unit/test_frontier_runner.py::test_frontier_ready_queue_claim_preview_orders_by_topic_score_bucket_within_ready_bucket -q`

Expected: PASS.

- [ ] **Step 5: Run the full preview test group**

Run: `pytest tests/unit/test_frontier_runner.py -k "claim_preview" -q`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add tests/unit/test_frontier_runner.py src/webarchiver/application/frontier.py
git commit -m "feat: align ready queue claim preview with topic-aware ordering"
```

---

### Task 7: Update synthesis doc and external research README

**Files:**
- Modify: `docs/2026-05-16-external-research-synthesis-and-decisions.md`
- Modify: `docs/external-project-research/README.md`

- [ ] **Step 1: Append a new bullet to section 5.1 of the synthesis doc**

In `docs/2026-05-16-external-research-synthesis-and-decisions.md`, find section 5.1 "Frontier 状态模型与调度事实分层". Append a new "本轮继续补齐" bullet that documents the topic-aware claim ordering. Match the existing voice and length of nearby bullets:

```markdown
- 本轮继续补齐：对照 ACHE focused crawler 的 page/link relevance signal 和 Apache Nutch OPIC scoring 后，`frontier_ready_queue` 新增 `topic_score_bucket`（0-10 整数桶，由 `topic_hit_score // 10` clamp 得到）和 `branch_yield_score`（整数）两列，并新增 `ix_frontier_ready_queue_topic_claim_ordering` 复合索引。`sync_frontier_ready_queue_item()` 写入两列并把 `claim_ordering_evidence.profile=frontier-ready-queue-topic-aware-claim-ordering-v1` 注入 `row_key_json`，limitations 包含 `bucketed_topic_score_only`、`not_runtime_recompute_at_claim` 和 `not_replacement_for_priority_score`。`claim_next_frontier_ready_queue_item()` 与 `frontier_ready_queue_claim_preview()` 把排序键从 `(shard_id, ready_bucket, ready_at, priority_desc, url_id)` 升级为 `(shard_id, ready_bucket, topic_score_bucket DESC, branch_yield_score DESC, ready_at, priority_desc, url_id)`，让同 ready bucket 内主题相关性高、branch yield 高的 URL 优先被 claim。`ready_bucket` 仍是排序键第二位，避免低主题分 URL 被无限期插队。该改动不引入运行时主题重算、bandit 调度或 ML 训练，分桶证据也不替代 `priority_score`。
```

- [ ] **Step 2: Append a brief mention to the external research README index**

In `docs/external-project-research/README.md`, find the section that lists or indexes recent external project notes. Add bullet entries for the six new notes created earlier this session if they are not already listed:

```markdown
- [url-frontier](url-frontier/README.md) — language-neutral gRPC frontier API
- [scrapy-redis](scrapy-redis/README.md) — Redis sorted-set frontier for distributed Scrapy
- [opic](opic/README.md) — Online Page Importance Computation
- [zstandard-dictionary](zstandard-dictionary/README.md) — zstd dictionary-trained WARC compression
- [clickhouse](clickhouse/README.md) — columnar OLAP for trillion-row attempt analytics
- [mab-adaptive-scheduling](mab-adaptive-scheduling/README.md) — multi-armed bandit URL selection
```

If `docs/external-project-research/README.md` uses a different listing format (e.g. categorized by archival vs scheduling vs AI), insert each bullet under the most appropriate category. Read the file first to match the existing structure.

- [ ] **Step 3: Commit**

```bash
git add docs/2026-05-16-external-research-synthesis-and-decisions.md docs/external-project-research/README.md
git commit -m "docs: record topic-aware ready queue claim ordering and new external notes"
```

---

### Task 8: Final verification

**Files:** all of the above

- [ ] **Step 1: Run the full frontier runner test suite**

Run: `pytest tests/unit/test_frontier_runner.py -q`

Expected: PASS. If any test fails, diagnose and fix before claiming completion. Do not skip or xfail.

- [ ] **Step 2: Run the full alembic and frontier integration test groups**

Run: `pytest tests/unit/test_alembic_version_table.py tests/unit/test_application_frontier_and_execution.py tests/unit/test_frontier_diagnostics.py -q`

Expected: PASS.

- [ ] **Step 3: Run the entire unit test suite to catch unanticipated regressions**

Run: `pytest tests/unit -q`

Expected: PASS. If unrelated tests fail, investigate — they may depend on `row_key_json` shape or claim ordering in subtle ways.

- [ ] **Step 4: Push the branch to GitHub**

The user's goal-block requires "每次完成大目标push到github". Push the current branch:

```bash
git push -u origin HEAD
```

If pushing to `main` is blocked or feels risky, check the user's git workflow first by reading recent commit history. If the workflow is to create a PR, do that instead via `gh pr create`.

---

## Self-Review

**Spec coverage check:**
- Section 4.1 Schema → Tasks 2 and 3.
- Section 4.2 Sync path → Task 4.
- Section 4.3 Claim ordering → Task 5.
- Section 4.4 Fairness — implicit; assertion that `ready_bucket` stays in second position is covered by Task 5 ordering test.
- Section 4.5 Compatibility — server_default="0" in migration covers existing rows; no separate test required.
- Section 4.6 Observability (`claim_ordering_evidence`) → Task 4.
- Section 5 Testing strategy items 1-8 → Tasks 1, 4, 5, 6.
- All non-goals are excluded from the plan.

**Placeholder scan:** No "TBD"/"TODO" entries. Each step contains the actual code or command needed.

**Type consistency:** Both helpers (`_ready_queue_topic_score_bucket`, `_ready_queue_branch_yield_score`) are referenced by the same names in Task 1 (definition), Task 4 (call site), and Task 5 (indirectly via the columns those helpers wrote). Column names (`topic_score_bucket`, `branch_yield_score`) and index name (`ix_frontier_ready_queue_topic_claim_ordering`) are spelled identically in spec, tests, model, migration, and synthesis-doc bullet.

**One known fragility:** the test fixture name `_make_runner_with_ready_queue_item` and `_make_runner_with_three_ready_rows` are placeholders for whatever pattern the existing test file uses. The plan flags this explicitly in Task 4 Step 1 and Task 5 Step 1, instructing the implementer to replicate the pattern from the named existing test. This is the right tradeoff — without reading the actual fixture in this session we cannot bind the name precisely, but the implementer has a concrete neighbour test to copy.
