# Topic Relevance Learning Loop v1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a versioned, rule-based topic relevance learning loop with scorer versions, learning runs, branch yield metrics, activation APIs, and bounded frontier ranking feedback.

**Architecture:** Add first-class persistence for scorer versions, learning runs, and branch yield metrics. Introduce a parameterized scorer that reproduces `topic-link-rule-v1`, then add a learning service under topic review that builds snapshots, evaluates candidate weights, activates safe candidates, records learning events, and exposes review APIs. Integrate branch yield into frontier ranking as a bounded priority adjustment after metrics exist and are test-covered.

**Tech Stack:** Python 3.11, SQLAlchemy 2.x ORM, Alembic migrations, FastAPI routes, pytest unit tests.

---

## File Structure

- Create `src/webarchiver/scoring/topic_scorer_versions.py`: default rule scorer parameters, parameter normalization, scorer version serialization helpers.
- Modify `src/webarchiver/scoring/topic_link_scorer.py`: add parameterized scoring while preserving `score_topic_link(profile, features)` compatibility.
- Create `src/webarchiver/topic_learning.py`: learning-run orchestration, candidate generation, evaluation report creation, branch yield aggregation.
- Modify `src/webarchiver/topic_review.py`: delegate learning/scorer/branch-yield operations to `TopicLearningService`.
- Modify `src/webarchiver/api/routes_topic_review.py`: add scorer version, learning run, activation, and branch yield endpoints.
- Modify `src/webarchiver/application/frontier.py`: apply active branch yield priority adjustment in projection sorting.
- Modify `src/webarchiver/db/models.py`: add `TopicScorerVersion`, `TopicLearningRun`, and `BranchYieldMetric`.
- Create `migrations/versions/0028_add_topic_learning_loop_tables.py`: add the three new tables and indexes.
- Modify tests in `tests/unit/test_db_models.py`, `tests/unit/test_topic_link_scorer.py`, `tests/unit/test_topic_review.py`, `tests/unit/test_topic_review_routes.py`, `tests/unit/test_app_route_mounts.py`, and `tests/unit/test_frontier_runner.py`.
- Modify docs `docs/operator-quickstart.md` and `docs/2026-05-16-external-research-synthesis-and-decisions.md` after implementation.

## Task 1: Database Contract

**Files:**
- Modify: `tests/unit/test_db_models.py`
- Modify: `src/webarchiver/db/models.py`
- Create: `migrations/versions/0028_add_topic_learning_loop_tables.py`

- [ ] **Step 1: Write failing ORM metadata tests**

Add this to `tests/unit/test_db_models.py`:

```python
def test_topic_learning_loop_tables_are_registered() -> None:
    table_names = set(Base.metadata.tables)
    assert "topic_scorer_versions" in table_names
    assert "topic_learning_runs" in table_names
    assert "branch_yield_metrics" in table_names


def test_topic_learning_loop_table_columns() -> None:
    scorer = Base.metadata.tables["topic_scorer_versions"]
    assert {
        "version",
        "status",
        "base_version",
        "scorer_kind",
        "weights_json",
        "thresholds_json",
        "evaluation_report_json",
        "created_by_event_id",
        "activated_at",
        "metadata_json",
    }.issubset(set(scorer.c))

    run = Base.metadata.tables["topic_learning_runs"]
    assert {
        "status",
        "base_scorer_version",
        "candidate_scorer_version",
        "training_snapshot_json",
        "evaluation_report_json",
        "auto_activation_decision_json",
        "created_event_id",
        "finished_at",
        "error_json",
    }.issubset(set(run.c))

    metric = Base.metadata.tables["branch_yield_metrics"]
    assert {
        "scope_type",
        "scope_key",
        "source_url_id",
        "host_key",
        "path_signature",
        "selected_count",
        "success_count",
        "failure_count",
        "strong_label_count",
        "weak_label_count",
        "irrelevant_label_count",
        "average_topic_score",
        "yield_score",
        "last_observed_at",
        "scorer_version",
        "metadata_json",
    }.issubset(set(metric.c))


def test_topic_learning_loop_migration_metadata() -> None:
    migration = _load_migration("0028_add_topic_learning_loop_tables.py")
    assert migration.revision == "0028_add_topic_learning_loop_tables"
    assert migration.down_revision == "0027_add_frontier_learning_events"
```

- [ ] **Step 2: Run failing metadata tests**

Run:

```bash
pytest tests/unit/test_db_models.py::test_topic_learning_loop_tables_are_registered tests/unit/test_db_models.py::test_topic_learning_loop_table_columns tests/unit/test_db_models.py::test_topic_learning_loop_migration_metadata -q
```

Expected: FAIL because the tables and migration do not exist.

- [ ] **Step 3: Add ORM models**

Add imports if missing in `src/webarchiver/db/models.py`:

```python
from sqlalchemy import UniqueConstraint
```

Add these classes after `FrontierLearningEvent`:

```python
class TopicScorerVersion(TimestampMixin, Base):
    __tablename__ = "topic_scorer_versions"
    __table_args__ = (
        UniqueConstraint("version", name="uq_topic_scorer_versions_version"),
        Index("ix_topic_scorer_versions_kind_status", "scorer_kind", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="candidate", nullable=False)
    base_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    scorer_kind: Mapped[str] = mapped_column(String(64), default="rule_weighted_topic_link", nullable=False)
    weights_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    thresholds_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    evaluation_report_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_by_event_id: Mapped[int | None] = mapped_column(ForeignKey("frontier_learning_events.id"), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class TopicLearningRun(TimestampMixin, Base):
    __tablename__ = "topic_learning_runs"
    __table_args__ = (
        Index("ix_topic_learning_runs_status_created", "status", "created_at"),
        Index("ix_topic_learning_runs_candidate", "candidate_scorer_version"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(32), default="created", nullable=False)
    base_scorer_version: Mapped[str] = mapped_column(String(120), nullable=False)
    candidate_scorer_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    training_snapshot_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    evaluation_report_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    auto_activation_decision_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_event_id: Mapped[int | None] = mapped_column(ForeignKey("frontier_learning_events.id"), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class BranchYieldMetric(TimestampMixin, Base):
    __tablename__ = "branch_yield_metrics"
    __table_args__ = (
        UniqueConstraint("scope_type", "scope_key", "scorer_version", name="uq_branch_yield_metrics_scope_version"),
        Index("ix_branch_yield_metrics_scope", "scope_type", "scope_key"),
        Index("ix_branch_yield_metrics_yield", "yield_score"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    scope_type: Mapped[str] = mapped_column(String(32), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(512), nullable=False)
    source_url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), nullable=True)
    host_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    path_signature: Mapped[str | None] = mapped_column(String(255), nullable=True)
    selected_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    success_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failure_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    strong_label_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    weak_label_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    irrelevant_label_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    average_topic_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    yield_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scorer_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
```

- [ ] **Step 4: Add Alembic migration**

Create `migrations/versions/0028_add_topic_learning_loop_tables.py`:

```python
"""Add topic learning loop tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "0028_add_topic_learning_loop_tables"
down_revision = "0027_add_frontier_learning_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "topic_scorer_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("version", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="candidate"),
        sa.Column("base_version", sa.String(length=120), nullable=True),
        sa.Column("scorer_kind", sa.String(length=64), nullable=False, server_default="rule_weighted_topic_link"),
        sa.Column("weights_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("thresholds_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("evaluation_report_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_by_event_id", sa.Integer(), sa.ForeignKey("frontier_learning_events.id"), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("version", name="uq_topic_scorer_versions_version"),
    )
    op.create_index("ix_topic_scorer_versions_kind_status", "topic_scorer_versions", ["scorer_kind", "status"])

    op.create_table(
        "topic_learning_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="created"),
        sa.Column("base_scorer_version", sa.String(length=120), nullable=False),
        sa.Column("candidate_scorer_version", sa.String(length=120), nullable=True),
        sa.Column("training_snapshot_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("evaluation_report_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("auto_activation_decision_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_event_id", sa.Integer(), sa.ForeignKey("frontier_learning_events.id"), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_topic_learning_runs_status_created", "topic_learning_runs", ["status", "created_at"])
    op.create_index("ix_topic_learning_runs_candidate", "topic_learning_runs", ["candidate_scorer_version"])

    op.create_table(
        "branch_yield_metrics",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("scope_type", sa.String(length=32), nullable=False),
        sa.Column("scope_key", sa.String(length=512), nullable=False),
        sa.Column("source_url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=True),
        sa.Column("host_key", sa.String(length=255), nullable=True),
        sa.Column("path_signature", sa.String(length=255), nullable=True),
        sa.Column("selected_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("success_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("strong_label_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("weak_label_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("irrelevant_label_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("average_topic_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("yield_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scorer_version", sa.String(length=120), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("scope_type", "scope_key", "scorer_version", name="uq_branch_yield_metrics_scope_version"),
    )
    op.create_index("ix_branch_yield_metrics_scope", "branch_yield_metrics", ["scope_type", "scope_key"])
    op.create_index("ix_branch_yield_metrics_yield", "branch_yield_metrics", ["yield_score"])


def downgrade() -> None:
    op.drop_index("ix_branch_yield_metrics_yield", table_name="branch_yield_metrics")
    op.drop_index("ix_branch_yield_metrics_scope", table_name="branch_yield_metrics")
    op.drop_table("branch_yield_metrics")
    op.drop_index("ix_topic_learning_runs_candidate", table_name="topic_learning_runs")
    op.drop_index("ix_topic_learning_runs_status_created", table_name="topic_learning_runs")
    op.drop_table("topic_learning_runs")
    op.drop_index("ix_topic_scorer_versions_kind_status", table_name="topic_scorer_versions")
    op.drop_table("topic_scorer_versions")
```

- [ ] **Step 5: Run metadata tests**

Run:

```bash
pytest tests/unit/test_db_models.py::test_topic_learning_loop_tables_are_registered tests/unit/test_db_models.py::test_topic_learning_loop_table_columns tests/unit/test_db_models.py::test_topic_learning_loop_migration_metadata -q
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add tests/unit/test_db_models.py src/webarchiver/db/models.py migrations/versions/0028_add_topic_learning_loop_tables.py
git commit -m "feat: add topic learning loop tables"
```

## Task 2: Parameterized Topic Scorer

**Files:**
- Modify: `tests/unit/test_topic_link_scorer.py`
- Create: `src/webarchiver/scoring/topic_scorer_versions.py`
- Modify: `src/webarchiver/scoring/topic_link_scorer.py`

- [ ] **Step 1: Write failing scorer tests**

Add to `tests/unit/test_topic_link_scorer.py`:

```python
from webarchiver.scoring.topic_link_scorer import TopicScorerParameters, score_topic_link_with_parameters
from webarchiver.scoring.topic_scorer_versions import DEFAULT_TOPIC_SCORER_PARAMETERS, scorer_parameters_from_json


def test_parameterized_scorer_reproduces_default_rule_version() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリみて",),
        transliterations=(),
        negative_terms=("fanfiction",),
        seed_urls=("https://example.com/topic/maria-sama",),
        approved_terms=("福沢祐巳",),
    )
    features = compute_features(
        source_url="https://example.com/post/1",
        target_url="https://example.com/wiki/Fukuzawa-Yumi",
        anchor_text="マリみて",
        surrounding_text="福沢祐巳",
        dom_region="main",
        source_page_score=80,
    )

    legacy = score_topic_link(profile, features)
    parameterized = score_topic_link_with_parameters(profile, features, DEFAULT_TOPIC_SCORER_PARAMETERS)

    assert parameterized == legacy


def test_scorer_parameters_from_json_bounds_weight_values() -> None:
    params = scorer_parameters_from_json(
        {
            "weights": {
                "anchor_match": 999,
                "footer_penalty": -999,
            },
            "thresholds": {
                "strong": 150,
                "weak": -1,
            },
        }
    )

    assert params.weights["anchor_match"] == 100
    assert params.weights["footer_penalty"] == -100
    assert params.thresholds["strong"] == 100
    assert params.thresholds["weak"] == 0


def test_custom_parameters_change_score_breakdown() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリみて",),
        transliterations=(),
        negative_terms=(),
        seed_urls=("https://example.com/topic/maria-sama",),
        approved_terms=(),
    )
    features = compute_features(
        source_url="https://example.com/post/1",
        target_url="https://example.com/topic/maria-sama",
        anchor_text="マリみて",
    )
    params = TopicScorerParameters(
        version="custom",
        weights={**DEFAULT_TOPIC_SCORER_PARAMETERS.weights, "anchor_match": 55},
        thresholds=DEFAULT_TOPIC_SCORER_PARAMETERS.thresholds,
    )

    result = score_topic_link_with_parameters(profile, features, params)

    assert result.breakdown["anchor_match"] == 55
    assert result.hit_score == 55
```

- [ ] **Step 2: Run failing scorer tests**

Run:

```bash
pytest tests/unit/test_topic_link_scorer.py -q
```

Expected: FAIL because `TopicScorerParameters`, `score_topic_link_with_parameters`, and `topic_scorer_versions.py` do not exist.

- [ ] **Step 3: Add scorer parameter helpers**

Create `src/webarchiver/scoring/topic_scorer_versions.py`:

```python
from __future__ import annotations

from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION, TopicScorerParameters


DEFAULT_TOPIC_SCORER_PARAMETERS = TopicScorerParameters(
    version=TOPIC_LINK_SCORER_VERSION,
    weights={
        "anchor_match": 40,
        "surrounding_text_match": 25,
        "url_token_match": 20,
        "approved_term_match": 10,
        "main_region_bonus": 10,
        "footer_penalty": -20,
        "negative_term_penalty": -35,
        "source_page_bonus_cap": 15,
        "trap_penalty": -25,
    },
    thresholds={
        "strong": 70,
        "weak": 35,
        "irrelevant": 20,
    },
)


def scorer_parameters_from_json(payload: dict | None) -> TopicScorerParameters:
    payload = payload or {}
    weights = dict(DEFAULT_TOPIC_SCORER_PARAMETERS.weights)
    thresholds = dict(DEFAULT_TOPIC_SCORER_PARAMETERS.thresholds)
    raw_weights = payload.get("weights")
    if isinstance(raw_weights, dict):
        for key, value in raw_weights.items():
            if key in weights:
                weights[key] = _bounded_int(value, minimum=-100, maximum=100)
    raw_thresholds = payload.get("thresholds")
    if isinstance(raw_thresholds, dict):
        for key, value in raw_thresholds.items():
            if key in thresholds:
                thresholds[key] = _bounded_int(value, minimum=0, maximum=100)
    version = str(payload.get("version") or DEFAULT_TOPIC_SCORER_PARAMETERS.version)
    return TopicScorerParameters(version=version, weights=weights, thresholds=thresholds)


def scorer_parameters_to_json(parameters: TopicScorerParameters) -> dict[str, object]:
    return {
        "version": parameters.version,
        "weights": dict(parameters.weights),
        "thresholds": dict(parameters.thresholds),
    }


def _bounded_int(value: object, *, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = minimum
    return max(minimum, min(maximum, parsed))
```

- [ ] **Step 4: Add parameterized scorer**

Modify `src/webarchiver/scoring/topic_link_scorer.py`:

```python
from dataclasses import dataclass
```

Add after `TopicLinkScore`:

```python
@dataclass(frozen=True, slots=True)
class TopicScorerParameters:
    version: str
    weights: dict[str, int]
    thresholds: dict[str, int]
```

Replace the body of `score_topic_link()` with:

```python
def score_topic_link(profile: TopicProfile, features: LinkFeatures) -> TopicLinkScore:
    from webarchiver.scoring.topic_scorer_versions import DEFAULT_TOPIC_SCORER_PARAMETERS

    return score_topic_link_with_parameters(profile, features, DEFAULT_TOPIC_SCORER_PARAMETERS)
```

Add `score_topic_link_with_parameters()` using the current scoring logic but replacing constants with `parameters.weights[...]`:

```python
def score_topic_link_with_parameters(
    profile: TopicProfile,
    features: LinkFeatures,
    parameters: TopicScorerParameters,
) -> TopicLinkScore:
    topic_terms = (*profile.aliases, *profile.transliterations, *profile.approved_terms, profile.canonical_name)
    source_page_bonus = 0
    if features.source_page_score > 0:
        source_page_bonus = min(features.source_page_score // 10, parameters.weights["source_page_bonus_cap"])

    breakdown = {
        "anchor_match": 0,
        "surrounding_text_match": 0,
        "url_token_match": 0,
        "approved_term_match": 0,
        "main_region_bonus": 0,
        "footer_penalty": 0,
        "negative_term_penalty": 0,
        "source_page_bonus": source_page_bonus,
        "trap_penalty": 0,
    }

    if any_term_matches(features.anchor_text, topic_terms):
        breakdown["anchor_match"] = parameters.weights["anchor_match"]
    if any_term_matches(features.surrounding_text, topic_terms):
        breakdown["surrounding_text_match"] = parameters.weights["surrounding_text_match"]
    if any_term_matches(features.target_url_text, topic_terms):
        breakdown["url_token_match"] = parameters.weights["url_token_match"]
    if any_term_matches(features.anchor_text, profile.approved_terms) or any_term_matches(
        features.surrounding_text,
        profile.approved_terms,
    ):
        breakdown["approved_term_match"] = parameters.weights["approved_term_match"]
    if features.dom_region == "main":
        breakdown["main_region_bonus"] = parameters.weights["main_region_bonus"]
    if features.dom_region == "footer":
        breakdown["footer_penalty"] = parameters.weights["footer_penalty"]
    if features.looks_like_trap:
        breakdown["trap_penalty"] = parameters.weights["trap_penalty"]
    if (
        any_term_matches(features.anchor_text, profile.negative_terms)
        or any_term_matches(features.surrounding_text, profile.negative_terms)
    ):
        breakdown["negative_term_penalty"] = parameters.weights["negative_term_penalty"]

    hit_score = max(0, sum(breakdown.values()))
    uncertainty_score = max(0, 100 - min(max(hit_score, 0), 100))
    return TopicLinkScore(hit_score=hit_score, uncertainty_score=uncertainty_score, breakdown=breakdown)
```

- [ ] **Step 5: Run scorer tests**

Run:

```bash
pytest tests/unit/test_topic_link_scorer.py -q
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add tests/unit/test_topic_link_scorer.py src/webarchiver/scoring/topic_scorer_versions.py src/webarchiver/scoring/topic_link_scorer.py
git commit -m "feat: parameterize topic link scorer"
```

## Task 3: Learning Service Snapshot, Candidate, and Evaluation

**Files:**
- Create: `tests/unit/test_topic_learning.py`
- Create: `src/webarchiver/topic_learning.py`

- [ ] **Step 1: Write failing learning service tests**

Create `tests/unit/test_topic_learning.py`:

```python
from __future__ import annotations

from types import SimpleNamespace

from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import TopicFrontierState, TopicPageLabelRecord, Url
from webarchiver.topic_learning import TopicLearningService


class _FakeQuery:
    def __init__(self, rows):
        self.rows = rows

    def join(self, *args, **kwargs):
        return self

    def outerjoin(self, *args, **kwargs):
        return self

    def filter(self, *args, **kwargs):
        return self

    def order_by(self, *args, **kwargs):
        return self

    def limit(self, *args, **kwargs):
        return self

    def all(self):
        return self.rows


class _FakeDb:
    def __init__(self, rows):
        self.rows = rows
        self.added = []
        self.committed = False

    def query(self, *models):
        return _FakeQuery(self.rows)

    def add(self, row):
        self.added.append(row)

    def commit(self):
        self.committed = True

    def flush(self):
        for index, row in enumerate(self.added, start=1):
            if getattr(row, "id", None) is None:
                row.id = index


def _url(url_id: int, original_url: str) -> Url:
    return Url(id=url_id, original_url=original_url, normalized_url=original_url, is_deleted=False)


def _state(url_id: int, *, topic_score: int, uncertainty_score: int, breakdown: dict) -> TopicFrontierState:
    return TopicFrontierState(
        id=url_id,
        url_id=url_id,
        crawl_status="queued",
        priority_score=topic_score,
        topic_score=topic_score,
        uncertainty_score=uncertainty_score,
        score_breakdown_json=breakdown,
    )


def test_create_learning_run_rejects_too_few_examples() -> None:
    rows = [
        (
            TopicPageLabelRecord(id=1, url_id=1, label=TopicPageLabel.STRONG),
            _url(1, "https://example.com/topic"),
            _state(1, topic_score=80, uncertainty_score=20, breakdown={"anchor_match": 40}),
        )
    ]
    db = _FakeDb(rows)
    service = TopicLearningService(min_examples_for_auto_activation=2)

    result = service.create_learning_run(db, limit=10, auto_activate=True)

    assert result["status"] == "rejected"
    assert result["evaluation_report"]["activation_decision"]["activated"] is False
    assert result["evaluation_report"]["activation_decision"]["reason"] == "too_few_examples"
    assert db.committed is True


def test_create_learning_run_generates_candidate_and_auto_activates_when_thresholds_pass() -> None:
    rows = [
        (
            TopicPageLabelRecord(id=1, url_id=1, label=TopicPageLabel.STRONG),
            _url(1, "https://example.com/topic"),
            _state(1, topic_score=80, uncertainty_score=20, breakdown={"anchor_match": 40, "main_region_bonus": 10}),
        ),
        (
            TopicPageLabelRecord(id=2, url_id=2, label=TopicPageLabel.IRRELEVANT),
            _url(2, "https://example.com/search?q=noise"),
            _state(2, topic_score=5, uncertainty_score=95, breakdown={"trap_penalty": -25}),
        ),
    ]
    db = _FakeDb(rows)
    service = TopicLearningService(min_examples_for_auto_activation=2)

    result = service.create_learning_run(db, limit=10, auto_activate=True)

    assert result["status"] == "auto_activated"
    assert result["candidate_scorer_version"].startswith("topic-link-rule-v")
    assert result["evaluation_report"]["example_count"] == 2
    assert result["evaluation_report"]["activation_decision"]["activated"] is True
    event_types = [getattr(row, "event_type", None) for row in db.added]
    assert "topic_learning_run_created" in event_types
    assert "topic_scorer_candidate_created" in event_types
    assert "topic_scorer_auto_activated" in event_types
```

- [ ] **Step 2: Run failing learning tests**

Run:

```bash
pytest tests/unit/test_topic_learning.py -q
```

Expected: FAIL because `webarchiver.topic_learning` does not exist.

- [ ] **Step 3: Implement learning service**

Create `src/webarchiver/topic_learning.py` with:

```python
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import (
    BranchYieldMetric,
    FrontierLearningEvent,
    TopicFrontierState,
    TopicLearningRun,
    TopicPageLabelRecord,
    TopicScorerVersion,
    Url,
)
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION
from webarchiver.scoring.topic_scorer_versions import DEFAULT_TOPIC_SCORER_PARAMETERS, scorer_parameters_to_json


class TopicLearningService:
    def __init__(self, *, min_examples_for_auto_activation: int = 5) -> None:
        self.min_examples_for_auto_activation = min_examples_for_auto_activation

    def create_learning_run(
        self,
        db: Session,
        *,
        limit: int = 100,
        auto_activate: bool = True,
        base_scorer_version: str | None = None,
    ) -> dict[str, object]:
        base_version = (base_scorer_version or TOPIC_LINK_SCORER_VERSION).strip() or TOPIC_LINK_SCORER_VERSION
        run = TopicLearningRun(status="created", base_scorer_version=base_version)
        db.add(run)
        self._flush(db)
        created_event = self._add_event(
            db,
            event_type="topic_learning_run_created",
            source="evaluation",
            reviewed=False,
            evidence_json={"limit": limit, "base_scorer_version": base_version},
        )
        self._flush(db)
        run.created_event_id = created_event.id

        examples = self._training_examples(db, limit=limit)
        candidate_version = self._candidate_version(base_version, run.id)
        candidate_parameters = self._candidate_parameters(examples, candidate_version)
        report = self._evaluation_report(
            examples,
            base_scorer_version=base_version,
            candidate_scorer_version=candidate_version,
        )
        decision = self._activation_decision(report, auto_activate=auto_activate)
        report["activation_decision"] = decision

        run.training_snapshot_json = {"examples": examples}
        run.evaluation_report_json = report
        run.auto_activation_decision_json = decision
        run.candidate_scorer_version = candidate_version
        run.finished_at = datetime.now(UTC)
        run.status = "auto_activated" if decision["activated"] else "rejected"

        scorer = TopicScorerVersion(
            version=candidate_version,
            status="active" if decision["activated"] else "rejected",
            base_version=base_version,
            scorer_kind="rule_weighted_topic_link",
            weights_json=dict(candidate_parameters["weights"]),
            thresholds_json=dict(candidate_parameters["thresholds"]),
            evaluation_report_json=report,
            activated_at=run.finished_at if decision["activated"] else None,
            metadata_json={"learning_run_id": run.id},
        )
        db.add(scorer)
        self._add_event(
            db,
            event_type="topic_scorer_candidate_created",
            source="evaluation",
            reviewed=False,
            scorer_version=candidate_version,
            evidence_json={"learning_run_id": run.id, "evaluation_report": report},
        )
        if decision["activated"]:
            self._add_event(
                db,
                event_type="topic_scorer_auto_activated",
                source="auto",
                reviewed=False,
                scorer_version=candidate_version,
                before_json={"active_scorer_version": base_version},
                after_json={"active_scorer_version": candidate_version},
                evidence_json={"learning_run_id": run.id, "decision": decision},
                effective_at=run.finished_at,
            )
        db.commit()
        return self._serialize_learning_run(run)

    def list_learning_runs(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = db.query(TopicLearningRun).order_by(TopicLearningRun.id.desc()).limit(limit).all()
        return [self._serialize_learning_run(row) for row in rows]

    def list_scorer_versions(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = db.query(TopicScorerVersion).order_by(TopicScorerVersion.id.desc()).limit(limit).all()
        return [self._serialize_scorer_version(row) for row in rows]

    def _training_examples(self, db: Session, *, limit: int) -> list[dict[str, object]]:
        rows = (
            db.query(TopicPageLabelRecord, Url, TopicFrontierState)
            .join(Url, Url.id == TopicPageLabelRecord.url_id)
            .outerjoin(TopicFrontierState, TopicFrontierState.url_id == TopicPageLabelRecord.url_id)
            .filter(Url.is_deleted.is_(False))
            .order_by(TopicPageLabelRecord.created_at.desc(), TopicPageLabelRecord.id.desc())
            .limit(limit)
            .all()
        )
        examples: list[dict[str, object]] = []
        for label, url, state in rows:
            features = {}
            if state is not None:
                features = {
                    "topic_hit_score": int(state.topic_score or 0),
                    "topic_uncertainty_score": int(state.uncertainty_score or 0),
                    "score_breakdown": state.score_breakdown_json or {},
                }
            examples.append(
                {
                    "label_id": label.id,
                    "url_id": label.url_id,
                    "url": url.original_url,
                    "label": label.label.value if hasattr(label.label, "value") else str(label.label),
                    "features": features,
                }
            )
        return examples

    def _candidate_parameters(self, examples: list[dict[str, object]], version: str) -> dict[str, object]:
        parameters = scorer_parameters_to_json(DEFAULT_TOPIC_SCORER_PARAMETERS)
        parameters["version"] = version
        weights = dict(parameters["weights"])
        strong_examples = [example for example in examples if example["label"] == TopicPageLabel.STRONG.value]
        irrelevant_examples = [example for example in examples if example["label"] == TopicPageLabel.IRRELEVANT.value]
        if strong_examples:
            weights["anchor_match"] = min(100, int(weights["anchor_match"]) + 5)
        if irrelevant_examples:
            weights["trap_penalty"] = max(-100, int(weights["trap_penalty"]) - 5)
            weights["negative_term_penalty"] = max(-100, int(weights["negative_term_penalty"]) - 5)
        parameters["weights"] = weights
        return parameters

    def _evaluation_report(
        self,
        examples: list[dict[str, object]],
        *,
        base_scorer_version: str,
        candidate_scorer_version: str,
    ) -> dict[str, object]:
        label_counts: dict[str, int] = {}
        totals: dict[str, int] = {}
        false_positive_count = 0
        false_negative_count = 0
        for example in examples:
            label = str(example.get("label") or "unknown")
            features = example.get("features") if isinstance(example.get("features"), dict) else {}
            score = int(features.get("topic_hit_score") or 0)
            label_counts[label] = label_counts.get(label, 0) + 1
            totals[label] = totals.get(label, 0) + score
            if label == TopicPageLabel.IRRELEVANT.value and score >= 50:
                false_positive_count += 1
            if label == TopicPageLabel.STRONG.value and score < 50:
                false_negative_count += 1
        return {
            "example_count": len(examples),
            "label_counts": dict(sorted(label_counts.items())),
            "average_topic_hit_score_by_label": {
                label: round(totals[label] / label_counts[label]) for label in sorted(label_counts)
            },
            "baseline_scorer_version": base_scorer_version,
            "candidate_scorer_version": candidate_scorer_version,
            "false_positive_count": false_positive_count,
            "false_negative_count": false_negative_count,
        }

    def _activation_decision(self, report: dict[str, object], *, auto_activate: bool) -> dict[str, object]:
        if not auto_activate:
            return {"activated": False, "reason": "auto_activation_disabled"}
        if int(report["example_count"]) < self.min_examples_for_auto_activation:
            return {"activated": False, "reason": "too_few_examples"}
        if int(report["false_positive_count"]) > int(report["false_negative_count"]) + 1:
            return {"activated": False, "reason": "false_positive_regression"}
        return {"activated": True, "reason": "evaluation_thresholds_passed"}

    def _candidate_version(self, base_version: str, run_id: int | None) -> str:
        suffix = run_id if run_id is not None else int(datetime.now(UTC).timestamp())
        return f"{base_version}-learned-{suffix}"

    def _serialize_learning_run(self, row: TopicLearningRun) -> dict[str, object]:
        return {
            "id": row.id,
            "status": row.status,
            "base_scorer_version": row.base_scorer_version,
            "candidate_scorer_version": row.candidate_scorer_version,
            "training_snapshot": row.training_snapshot_json or {},
            "evaluation_report": row.evaluation_report_json or {},
            "auto_activation_decision": row.auto_activation_decision_json or {},
            "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        }

    def _serialize_scorer_version(self, row: TopicScorerVersion) -> dict[str, object]:
        return {
            "id": row.id,
            "version": row.version,
            "status": row.status,
            "base_version": row.base_version,
            "scorer_kind": row.scorer_kind,
            "weights": row.weights_json,
            "thresholds": row.thresholds_json,
            "evaluation_report": row.evaluation_report_json or {},
            "activated_at": row.activated_at.isoformat() if row.activated_at else None,
            "metadata": row.metadata_json or {},
        }

    def _add_event(self, db: Session, **kwargs) -> FrontierLearningEvent:
        event = FrontierLearningEvent(**kwargs)
        db.add(event)
        return event

    def _flush(self, db: Session) -> None:
        flush = getattr(db, "flush", None)
        if callable(flush):
            flush()
```

- [ ] **Step 4: Run learning service tests**

Run:

```bash
pytest tests/unit/test_topic_learning.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add tests/unit/test_topic_learning.py src/webarchiver/topic_learning.py
git commit -m "feat: add topic learning run service"
```

## Task 4: Branch Yield Aggregation

**Files:**
- Modify: `tests/unit/test_topic_learning.py`
- Modify: `src/webarchiver/topic_learning.py`

- [ ] **Step 1: Write failing branch yield tests**

Add to `tests/unit/test_topic_learning.py`:

```python
from webarchiver.db.models import BranchYieldMetric, TopicLinkObservation


def test_recompute_branch_yield_metrics_groups_by_source_host_and_path_signature() -> None:
    observations = [
        TopicLinkObservation(
            source_url_id=10,
            target_url_id=1,
            source_url="https://example.com/index",
            target_url="https://target.example.com/post/123",
            score_json={"hit_score": 80, "scorer_version": "topic-link-rule-v1"},
        ),
        TopicLinkObservation(
            source_url_id=10,
            target_url_id=2,
            source_url="https://example.com/index",
            target_url="https://target.example.com/search?q=noise",
            score_json={"hit_score": 5, "scorer_version": "topic-link-rule-v1"},
        ),
    ]
    labels = {
        1: TopicPageLabel.STRONG.value,
        2: TopicPageLabel.IRRELEVANT.value,
    }
    db = _FakeDb(observations)
    service = TopicLearningService()

    result = service.recompute_branch_yield_metrics(db, observations=observations, labels_by_url_id=labels)

    metrics = [row for row in db.added if isinstance(row, BranchYieldMetric)]
    assert result["metric_count"] == len(metrics)
    source_metric = next(row for row in metrics if row.scope_type == "source_url")
    host_metric = next(row for row in metrics if row.scope_type == "host")
    path_metric = next(row for row in metrics if row.scope_type == "path_signature" and row.scope_key == "/post/:id")
    assert source_metric.strong_label_count == 1
    assert source_metric.irrelevant_label_count == 1
    assert host_metric.host_key == "target.example.com"
    assert path_metric.yield_score > 0
```

- [ ] **Step 2: Run failing branch yield test**

Run:

```bash
pytest tests/unit/test_topic_learning.py::test_recompute_branch_yield_metrics_groups_by_source_host_and_path_signature -q
```

Expected: FAIL because `recompute_branch_yield_metrics()` does not exist.

- [ ] **Step 3: Implement branch yield aggregation**

Add imports to `src/webarchiver/topic_learning.py`:

```python
import re
from urllib.parse import urlsplit
from webarchiver.db.models import TopicLinkObservation
```

Add methods to `TopicLearningService`:

```python
    def recompute_branch_yield_metrics(
        self,
        db: Session,
        *,
        observations: list[TopicLinkObservation] | None = None,
        labels_by_url_id: dict[int, str] | None = None,
        scorer_version: str | None = None,
    ) -> dict[str, object]:
        scorer_version = scorer_version or TOPIC_LINK_SCORER_VERSION
        if observations is None:
            observations = db.query(TopicLinkObservation).order_by(TopicLinkObservation.id.desc()).limit(1000).all()
        labels_by_url_id = labels_by_url_id or {}
        groups: dict[tuple[str, str], dict[str, object]] = {}
        for observation in observations:
            for scope_type, scope_key, host_key, path_signature in self._branch_scopes(observation):
                group = groups.setdefault(
                    (scope_type, scope_key),
                    {
                        "scope_type": scope_type,
                        "scope_key": scope_key,
                        "source_url_id": observation.source_url_id if scope_type == "source_url" else None,
                        "host_key": host_key,
                        "path_signature": path_signature,
                        "selected_count": 0,
                        "success_count": 0,
                        "failure_count": 0,
                        "strong_label_count": 0,
                        "weak_label_count": 0,
                        "irrelevant_label_count": 0,
                        "score_total": 0,
                    },
                )
                group["selected_count"] = int(group["selected_count"]) + 1
                label = labels_by_url_id.get(int(observation.target_url_id or 0))
                if label == TopicPageLabel.STRONG.value:
                    group["strong_label_count"] = int(group["strong_label_count"]) + 1
                    group["success_count"] = int(group["success_count"]) + 1
                elif label == TopicPageLabel.WEAK.value:
                    group["weak_label_count"] = int(group["weak_label_count"]) + 1
                elif label == TopicPageLabel.IRRELEVANT.value:
                    group["irrelevant_label_count"] = int(group["irrelevant_label_count"]) + 1
                    group["failure_count"] = int(group["failure_count"]) + 1
                score_json = observation.score_json or {}
                if isinstance(score_json, dict):
                    group["score_total"] = int(group["score_total"]) + int(score_json.get("hit_score") or 0)

        for group in groups.values():
            selected_count = max(1, int(group["selected_count"]))
            average_topic_score = round(int(group["score_total"]) / selected_count)
            yield_score = self._branch_yield_score(group, average_topic_score=average_topic_score)
            db.add(
                BranchYieldMetric(
                    scope_type=str(group["scope_type"]),
                    scope_key=str(group["scope_key"]),
                    source_url_id=group["source_url_id"],
                    host_key=group["host_key"],
                    path_signature=group["path_signature"],
                    selected_count=int(group["selected_count"]),
                    success_count=int(group["success_count"]),
                    failure_count=int(group["failure_count"]),
                    strong_label_count=int(group["strong_label_count"]),
                    weak_label_count=int(group["weak_label_count"]),
                    irrelevant_label_count=int(group["irrelevant_label_count"]),
                    average_topic_score=average_topic_score,
                    yield_score=yield_score,
                    last_observed_at=datetime.now(UTC),
                    scorer_version=scorer_version,
                    metadata_json={"source": "topic_learning"},
                )
            )
        self._add_event(
            db,
            event_type="branch_yield_metrics_updated",
            source="evaluation",
            reviewed=False,
            scorer_version=scorer_version,
            evidence_json={"metric_count": len(groups)},
            effective_at=datetime.now(UTC),
        )
        db.commit()
        return {"metric_count": len(groups)}

    def _branch_scopes(self, observation: TopicLinkObservation) -> list[tuple[str, str, str | None, str | None]]:
        parts = urlsplit(observation.target_url)
        host_key = parts.netloc.lower() or None
        path_signature = self._path_signature(parts.path)
        scopes = []
        if observation.source_url_id is not None:
            scopes.append(("source_url", str(observation.source_url_id), None, None))
        if host_key is not None:
            scopes.append(("host", host_key, host_key, None))
        if path_signature:
            scopes.append(("path_signature", path_signature, host_key, path_signature))
        return scopes

    def _path_signature(self, path: str) -> str:
        normalized = re.sub(r"/\\d+", "/:id", path or "/")
        normalized = re.sub(r"/[0-9a-fA-F]{8,}", "/:hex", normalized)
        return normalized.rstrip("/") or "/"

    def _branch_yield_score(self, group: dict[str, object], *, average_topic_score: int) -> int:
        score = average_topic_score
        score += int(group["strong_label_count"]) * 20
        score += int(group["weak_label_count"]) * 5
        score -= int(group["irrelevant_label_count"]) * 25
        score -= int(group["failure_count"]) * 10
        return max(-100, min(100, score))
```

- [ ] **Step 4: Run branch yield tests**

Run:

```bash
pytest tests/unit/test_topic_learning.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add tests/unit/test_topic_learning.py src/webarchiver/topic_learning.py
git commit -m "feat: aggregate topic branch yield metrics"
```

## Task 5: Topic Review APIs

**Files:**
- Modify: `tests/unit/test_topic_review_routes.py`
- Modify: `tests/unit/test_app_route_mounts.py`
- Modify: `src/webarchiver/api/routes_topic_review.py`
- Modify: `src/webarchiver/api/runtime.py`

- [ ] **Step 1: Write failing route tests**

Add to `tests/unit/test_topic_review_routes.py`:

```python
def test_topic_review_learning_runs_endpoint_creates_run(monkeypatch) -> None:
    client = TestClient(app)

    def fake_create(db, *, limit=100, auto_activate=True, base_scorer_version=None):
        return {
            "id": 7,
            "status": "auto_activated",
            "base_scorer_version": base_scorer_version,
            "candidate_scorer_version": "topic-link-rule-v1-learned-7",
        }

    monkeypatch.setattr("webarchiver.api.routes_topic_review.topic_learning_service.create_learning_run", fake_create)

    response = client.post(
        "/api/topic-review/learning-runs",
        json={"limit": 25, "auto_activate": True, "base_scorer_version": "topic-link-rule-v1"},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "auto_activated"


def test_topic_review_scorer_versions_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.list_scorer_versions",
        lambda db, limit=50: [{"version": "topic-link-rule-v1", "status": "active"}],
    )

    response = client.get("/api/topic-review/scorer-versions")

    assert response.status_code == 200
    assert response.json() == {"items": [{"version": "topic-link-rule-v1", "status": "active"}]}


def test_topic_review_branch_yield_metrics_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_learning_service.list_branch_yield_metrics",
        lambda db, limit=50: [{"scope_type": "host", "scope_key": "example.com", "yield_score": 42}],
    )

    response = client.get("/api/topic-review/branch-yield-metrics")

    assert response.status_code == 200
    assert response.json()["items"][0]["yield_score"] == 42
```

Add to `tests/unit/test_app_route_mounts.py`:

```python
    assert "/api/topic-review/learning-runs" in paths
    assert "/api/topic-review/scorer-versions" in paths
    assert "/api/topic-review/scorer-versions/{scorer_version_id}/activate" in paths
    assert "/api/topic-review/branch-yield-metrics" in paths
```

- [ ] **Step 2: Run failing route tests**

Run:

```bash
pytest tests/unit/test_topic_review_routes.py tests/unit/test_app_route_mounts.py -q
```

Expected: FAIL because route handlers and runtime service do not exist.

- [ ] **Step 3: Add runtime service**

Modify `src/webarchiver/api/runtime.py`:

```python
from webarchiver.topic_learning import TopicLearningService
```

Add near existing service singletons:

```python
topic_learning_service = TopicLearningService()
```

- [ ] **Step 4: Add route handlers**

Modify imports in `src/webarchiver/api/routes_topic_review.py`:

```python
from webarchiver.api.runtime import topic_learning_service, topic_review_service
```

Add handlers:

```python
@router.post("/learning-runs")
def create_learning_run(payload: dict[str, object] | None = None, db: Session = Depends(db_session)) -> dict[str, object]:
    body = payload or {}
    limit = _required_int(body.get("limit", 100), field_name="limit")
    auto_activate = bool(body.get("auto_activate", True))
    raw_base = body.get("base_scorer_version")
    base_scorer_version = str(raw_base).strip() if raw_base is not None else None
    return topic_learning_service.create_learning_run(
        db,
        limit=limit,
        auto_activate=auto_activate,
        base_scorer_version=base_scorer_version,
    )


@router.get("/learning-runs")
def learning_runs(limit: int = 50, db: Session = Depends(db_session)) -> dict[str, object]:
    return {"items": topic_learning_service.list_learning_runs(db, limit=limit)}


@router.get("/scorer-versions")
def scorer_versions(limit: int = 50, db: Session = Depends(db_session)) -> dict[str, object]:
    return {"items": topic_learning_service.list_scorer_versions(db, limit=limit)}


@router.post("/scorer-versions/{scorer_version_id}/activate")
def activate_scorer_version(
    scorer_version_id: int,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    row = topic_learning_service.activate_scorer_version(
        db,
        scorer_version_id=scorer_version_id,
        reviewer=str(body.get("reviewer")).strip() or None if body.get("reviewer") is not None else None,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="scorer version not found")
    return row


@router.get("/branch-yield-metrics")
def branch_yield_metrics(limit: int = 50, db: Session = Depends(db_session)) -> dict[str, object]:
    return {"items": topic_learning_service.list_branch_yield_metrics(db, limit=limit)}
```

- [ ] **Step 5: Add missing service methods**

Add to `TopicLearningService`:

```python
    def activate_scorer_version(
        self,
        db: Session,
        *,
        scorer_version_id: int,
        reviewer: str | None,
    ) -> dict[str, object] | None:
        row = db.query(TopicScorerVersion).filter(TopicScorerVersion.id == scorer_version_id).one_or_none()
        if row is None:
            return None
        active_rows = (
            db.query(TopicScorerVersion)
            .filter(TopicScorerVersion.scorer_kind == row.scorer_kind, TopicScorerVersion.status == "active")
            .all()
        )
        for active in active_rows:
            active.status = "inactive"
        row.status = "active"
        row.activated_at = datetime.now(UTC)
        self._add_event(
            db,
            event_type="topic_scorer_manually_activated",
            source="human",
            reviewed=True,
            reviewed_at=row.activated_at,
            reviewer=reviewer,
            review_status="accepted",
            scorer_version=row.version,
            after_json={"active_scorer_version": row.version},
            evidence_json={"scorer_version_id": scorer_version_id},
            effective_at=row.activated_at,
        )
        db.commit()
        return self._serialize_scorer_version(row)

    def list_branch_yield_metrics(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        rows = db.query(BranchYieldMetric).order_by(BranchYieldMetric.yield_score.desc()).limit(limit).all()
        return [
            {
                "id": row.id,
                "scope_type": row.scope_type,
                "scope_key": row.scope_key,
                "source_url_id": row.source_url_id,
                "host_key": row.host_key,
                "path_signature": row.path_signature,
                "selected_count": row.selected_count,
                "success_count": row.success_count,
                "failure_count": row.failure_count,
                "strong_label_count": row.strong_label_count,
                "weak_label_count": row.weak_label_count,
                "irrelevant_label_count": row.irrelevant_label_count,
                "average_topic_score": row.average_topic_score,
                "yield_score": row.yield_score,
                "scorer_version": row.scorer_version,
                "metadata": row.metadata_json or {},
            }
            for row in rows
        ]
```

- [ ] **Step 6: Run route tests**

Run:

```bash
pytest tests/unit/test_topic_review_routes.py tests/unit/test_app_route_mounts.py -q
```

Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add tests/unit/test_topic_review_routes.py tests/unit/test_app_route_mounts.py src/webarchiver/api/routes_topic_review.py src/webarchiver/api/runtime.py src/webarchiver/topic_learning.py
git commit -m "feat: expose topic learning review APIs"
```

## Task 6: Frontier Branch Yield Ranking Feedback

**Files:**
- Modify: `tests/unit/test_frontier_runner.py`
- Modify: `src/webarchiver/application/frontier.py`

- [ ] **Step 1: Write failing frontier ranking test**

Add to `tests/unit/test_frontier_runner.py` near existing projection/ranking tests:

```python
def test_project_frontier_applies_bounded_branch_yield_priority_adjustment() -> None:
    runner = FrontierRunner()
    high = _url(1, "https://high.example.com/post/1")
    low = _url(2, "https://low.example.com/post/1")
    high_domain = _apex_domain(1, "high.example.com")
    low_domain = _apex_domain(2, "low.example.com")
    db = _FrontierDb(
        rows=[
            (high, _full_domain(1, high_domain), high_domain, _topic_state(1, topic_score=50, priority_score=50)),
            (low, _full_domain(2, low_domain), low_domain, _topic_state(2, topic_score=55, priority_score=55)),
        ],
        branch_yield_by_host={
            "high.example.com": 80,
            "low.example.com": -80,
        },
    )

    items = runner.project_frontier(db, limit=2)

    assert items[0].url.original_url == "https://high.example.com/post/1"
    assert items[0].topic_breakdown["branch_yield_adjustment"] == 10
    assert items[1].topic_breakdown["branch_yield_adjustment"] == -10
```

If existing fake DB helpers do not support `branch_yield_by_host`, extend them in the test file so `db.query(BranchYieldMetric)` returns host rows with `scope_type="host"`, `scope_key=host`, and `yield_score=score`.

- [ ] **Step 2: Run failing frontier test**

Run:

```bash
pytest tests/unit/test_frontier_runner.py::test_project_frontier_applies_bounded_branch_yield_priority_adjustment -q
```

Expected: FAIL because frontier projection does not load or apply branch yield metrics.

- [ ] **Step 3: Add branch yield adjustment to projection**

Modify imports in `src/webarchiver/application/frontier.py`:

```python
from webarchiver.db.models import BranchYieldMetric
```

Add field to `RuntimeFrontierItem`:

```python
    branch_yield_adjustment: int = 0
```

In `project_frontier()`, before building projections, load metrics:

```python
        branch_yield_by_host = self._branch_yield_by_host(db)
```

Pass `branch_yield_by_host=branch_yield_by_host` to `_build_projection()`.

Update `_build_projection()` signature and body:

```python
        branch_yield_by_host: dict[str, int] | None = None,
```

Before returning `RuntimeFrontierItem`:

```python
        branch_yield_adjustment = self._branch_yield_adjustment(
            branch_yield_by_host,
            host_key=apex_domain.apex_hostname,
        )
        topic_breakdown = dict(frontier_state.score_breakdown_json or {}) if frontier_state is not None else {}
        if branch_yield_adjustment:
            topic_breakdown["branch_yield_adjustment"] = branch_yield_adjustment
```

Set return fields:

```python
            topic_breakdown=topic_breakdown,
            branch_yield_adjustment=branch_yield_adjustment,
```

Update `_projection_sort_key()` to include bounded adjustment in topic score:

```python
            -(item.topic_hit_score + item.branch_yield_adjustment),
```

Add helper methods:

```python
    def _branch_yield_by_host(self, db: Session) -> dict[str, int]:
        try:
            rows = (
                db.query(BranchYieldMetric)
                .filter(BranchYieldMetric.scope_type == "host")
                .order_by(BranchYieldMetric.updated_at.desc())
                .limit(1000)
                .all()
            )
        except Exception:
            return {}
        return {str(row.scope_key): int(row.yield_score or 0) for row in rows}

    def _branch_yield_adjustment(self, branch_yield_by_host: dict[str, int] | None, *, host_key: str) -> int:
        if not branch_yield_by_host:
            return 0
        raw_score = int(branch_yield_by_host.get(host_key, 0) or 0)
        return max(-10, min(10, round(raw_score / 8)))
```

- [ ] **Step 4: Run frontier tests**

Run:

```bash
pytest tests/unit/test_frontier_runner.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add tests/unit/test_frontier_runner.py src/webarchiver/application/frontier.py
git commit -m "feat: apply branch yield in frontier ranking"
```

## Task 7: Documentation and Operator Notes

**Files:**
- Modify: `docs/operator-quickstart.md`
- Modify: `docs/2026-05-16-external-research-synthesis-and-decisions.md`

- [ ] **Step 1: Update operator quickstart**

Under `Topic frontier controls` in `docs/operator-quickstart.md`, add:

```markdown
- Create a versioned topic learning run:
  - `POST /api/topic-review/learning-runs`
- List topic scorer versions:
  - `GET /api/topic-review/scorer-versions`
- Manually activate a scorer version:
  - `POST /api/topic-review/scorer-versions/{scorer_version_id}/activate`
- Inspect branch yield feedback:
  - `GET /api/topic-review/branch-yield-metrics`
```

- [ ] **Step 2: Update synthesis decision record**

In `docs/2026-05-16-external-research-synthesis-and-decisions.md`, update 5.3 to say implementation now includes:

```markdown
- `topic_scorer_versions` stores candidate/active/rejected rule scorer versions.
- `topic_learning_runs` stores training snapshots, candidate evaluation reports, and activation decisions.
- `branch_yield_metrics` stores bounded source/host/path-signature yield signals for frontier ranking.
- Frontier ranking applies branch yield as a bounded adjustment, not as a replacement for topic relevance.
```

- [ ] **Step 3: Run docs-related tests**

Run:

```bash
pytest tests/unit/test_operator_quickstart_doc.py tests/unit/test_documentation_baseline.py -q
```

Expected: PASS.

- [ ] **Step 4: Commit**

```bash
git add docs/operator-quickstart.md docs/2026-05-16-external-research-synthesis-and-decisions.md
git commit -m "docs: document topic learning loop controls"
```

## Task 8: Final Verification

**Files:**
- Verify all modified files.

- [ ] **Step 1: Run focused test suite**

Run:

```bash
pytest tests/unit/test_db_models.py tests/unit/test_topic_link_scorer.py tests/unit/test_topic_learning.py tests/unit/test_topic_review.py tests/unit/test_topic_review_routes.py tests/unit/test_app_route_mounts.py tests/unit/test_frontier_runner.py -q
```

Expected: PASS.

- [ ] **Step 2: Run full test suite**

Run:

```bash
pytest -q
```

Expected: PASS.

- [ ] **Step 3: Inspect git status**

Run:

```bash
git status --short
```

Expected: only intentional changes remain. If unrelated pre-existing changes are present, leave them untouched and mention them in the handoff.

- [ ] **Step 4: Commit any final test/doc fix**

If Step 1 or Step 2 required minor fixes, commit them:

```bash
git add <changed-files>
git commit -m "test: verify topic learning loop v1"
```

If no fixes were needed, do not create an empty commit.
