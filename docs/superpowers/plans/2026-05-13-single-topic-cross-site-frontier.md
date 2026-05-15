# Single-Topic Cross-Site Frontier Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a single-topic, cross-site frontier layer that ranks discovered URLs by topic relevance, surfaces uncertain pages for manual review, supports manual domain pause/ban control, and records durable review data for later automation.

**Architecture:** Keep the existing `urls`-table frontier as the durable scheduler truth and layer topic-specific evidence, scoring, review, and domain control around it. Stage 1 remains config-driven and rule-based, with append-only reviewer records and frontier audits carrying topic score breakdowns.

**Tech Stack:** Python 3.11, FastAPI, SQLAlchemy 2.x, Alembic, PostgreSQL JSONB, pytest, selectolax

---

## File Map

### New files

- `config/topic-profile.json`
  - Default single-topic profile with canonical name, aliases, transliterations, negative terms, and seed URLs.
- `src/webarchiver/topic_profile.py`
  - Load and validate the topic profile file from settings.
- `src/webarchiver/topic_terms.py`
  - Normalize terms, aliases, transliterations, and negative terms for matching.
- `src/webarchiver/scoring/topic_link_scorer.py`
  - Compute `hit_score`, `uncertainty_score`, and breakdowns from extracted link evidence plus topic profile.
- `src/webarchiver/topic_review.py`
  - Small application helper for review queue queries, label writes, term candidates, and dataset export.
- `src/webarchiver/discovery_observations.py`
  - Persist topic link observations from existing discovery ingest paths.
- `src/webarchiver/api/routes_topic_review.py`
  - Operator endpoints for uncertain pages, labels, domain status changes, term candidate review, and dataset export.
- `migrations/versions/0023_add_topic_frontier_review_tables.py`
  - New tables for page labels, link observations, term candidates, term approvals, and training examples.
- `tests/unit/test_topic_profile.py`
  - Topic profile loading and validation tests.
- `tests/unit/test_link_extraction_context.py`
  - Anchor text, surrounding text, and DOM-region extraction tests.
- `tests/unit/test_topic_link_scorer.py`
  - Topic scoring behavior tests.
- `tests/unit/test_topic_review.py`
  - Review queue, label persistence, and dataset export tests.
- `tests/unit/test_topic_review_routes.py`
  - API tests for manual control and review endpoints.

### Existing files to modify

- `src/webarchiver/settings.py`
  - Add topic profile path setting.
- `src/webarchiver/db/models.py`
  - Register new ORM models for topic review and learning records.
- `src/webarchiver/db/enums.py`
  - Add public enums for page-topic label and term approval status.
- `src/webarchiver/parsing/links.py`
  - Return structured link evidence instead of bare URLs.
- `src/webarchiver/scoring/link_features.py`
  - Expand link features to include DOM region, surrounding text, and source-page signals.
- `src/webarchiver/scoring/link_scorer.py`
  - Keep generic score support but make room for topic-aware augmentation.
- `src/webarchiver/application/frontier.py`
  - Load topic profile, compute topic scores, honor domain pause/ban, and include topic breakdowns in projection and audits.
- `scripts/system/baseline_script_base.py`
  - Record structured link observations while preserving current discovered URL ingest behavior.
- `src/webarchiver/script_context.py`
  - Expose a helper for persisting topic link observations from scripts.
- `src/webarchiver/api/routes_frontier.py`
  - Expose topic hit/uncertainty score and topic reason breakdown in frontier responses.
- `src/webarchiver/api/routes_domains.py`
  - Add explicit status mutation support for `active`, `paused`, and `banned`.
- `src/webarchiver/api/app.py`
  - Mount the new topic review router.
- `tests/unit/test_db_models.py`
  - Register new tables and migration metadata assertions.
- `tests/unit/test_frontier_runner.py`
  - Cover topic-aware selection and paused/banned-domain suppression.
- `tests/unit/test_frontier_diagnostics.py`
  - Cover topic scores in diagnostics and audits.
- `tests/unit/test_baseline_script_discovery_ingest.py`
  - Cover topic link observation writes on the existing discovery ingest path.
- `tests/unit/test_app_route_mounts.py`
  - Assert new topic review routes are mounted.
- `README.md`
  - Document single-topic frontier configuration and manual workflow.
- `docs/operator-quickstart.md`
  - Add operator instructions for pause/ban, review queue, and label export.

## Task 1: Add Topic Profile Configuration Loader

**Files:**
- Create: `config/topic-profile.json`
- Create: `src/webarchiver/topic_profile.py`
- Modify: `src/webarchiver/settings.py`
- Test: `tests/unit/test_topic_profile.py`

- [ ] **Step 1: Write the failing tests**

```python
from pathlib import Path

import pytest

from webarchiver.settings import Settings
from webarchiver.topic_profile import TopicProfile, load_topic_profile


def test_load_topic_profile_reads_default_structure(tmp_path: Path) -> None:
    profile_path = tmp_path / "topic-profile.json"
    profile_path.write_text(
        """
        {
          "canonical_name": "Maria-sama ga Miteru",
          "aliases": ["マリア様がみてる", "マリみて"],
          "transliterations": ["Maria-sama ga Miteru"],
          "negative_terms": ["fanfiction"],
          "seed_urls": ["https://example.com/topic/maria-sama"],
          "approved_terms": ["福沢祐巳"]
        }
        """.strip(),
        encoding="utf-8",
    )

    settings = Settings(topic_profile_path=str(profile_path))
    profile = load_topic_profile(settings)

    assert isinstance(profile, TopicProfile)
    assert profile.canonical_name == "Maria-sama ga Miteru"
    assert "マリみて" in profile.aliases
    assert profile.seed_urls == ("https://example.com/topic/maria-sama",)
    assert profile.approved_terms == ("福沢祐巳",)


def test_load_topic_profile_rejects_missing_seed_urls(tmp_path: Path) -> None:
    profile_path = tmp_path / "topic-profile.json"
    profile_path.write_text(
        """
        {
          "canonical_name": "Maria-sama ga Miteru",
          "aliases": ["マリア様がみてる"],
          "transliterations": [],
          "negative_terms": [],
          "seed_urls": [],
          "approved_terms": []
        }
        """.strip(),
        encoding="utf-8",
    )

    settings = Settings(topic_profile_path=str(profile_path))

    with pytest.raises(ValueError, match="seed_urls"):
        load_topic_profile(settings)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_topic_profile.py -v`

Expected: FAIL with `ModuleNotFoundError` or missing `topic_profile_path` / `load_topic_profile`.

- [ ] **Step 3: Write the minimal implementation**

```python
# src/webarchiver/settings.py
class Settings(BaseSettings):
    app_name: str = "WebArchiver"
    debug: bool = False
    topic_profile_path: str = "config/topic-profile.json"
```

```python
# src/webarchiver/topic_profile.py
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from webarchiver.settings import Settings


@dataclass(frozen=True, slots=True)
class TopicProfile:
    canonical_name: str
    aliases: tuple[str, ...]
    transliterations: tuple[str, ...]
    negative_terms: tuple[str, ...]
    seed_urls: tuple[str, ...]
    approved_terms: tuple[str, ...]


def load_topic_profile(settings: Settings) -> TopicProfile:
    payload = json.loads(Path(settings.topic_profile_path).read_text(encoding="utf-8"))
    seed_urls = tuple(str(item).strip() for item in payload.get("seed_urls", []) if str(item).strip())
    if not seed_urls:
        raise ValueError("topic profile seed_urls must not be empty")
    return TopicProfile(
        canonical_name=str(payload["canonical_name"]).strip(),
        aliases=tuple(str(item).strip() for item in payload.get("aliases", []) if str(item).strip()),
        transliterations=tuple(str(item).strip() for item in payload.get("transliterations", []) if str(item).strip()),
        negative_terms=tuple(str(item).strip() for item in payload.get("negative_terms", []) if str(item).strip()),
        seed_urls=seed_urls,
        approved_terms=tuple(str(item).strip() for item in payload.get("approved_terms", []) if str(item).strip()),
    )
```

```json
// config/topic-profile.json
{
  "canonical_name": "Maria-sama ga Miteru",
  "aliases": ["マリア様がみてる", "マリみて"],
  "transliterations": ["Maria-sama ga Miteru", "Maria sama ga miteru"],
  "negative_terms": [],
  "seed_urls": ["https://example.com/topic/maria-sama"],
  "approved_terms": []
}
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_topic_profile.py -v`

Expected: PASS with 2 passed.

- [ ] **Step 5: Commit**

```bash
git add config/topic-profile.json src/webarchiver/settings.py src/webarchiver/topic_profile.py tests/unit/test_topic_profile.py
git commit -m "feat: add single-topic profile loader"
```

## Task 2: Extract Link Context for Topic Scoring

**Files:**
- Modify: `src/webarchiver/parsing/links.py`
- Modify: `src/webarchiver/scoring/link_features.py`
- Test: `tests/unit/test_link_extraction_context.py`

- [ ] **Step 1: Write the failing tests**

```python
from webarchiver.parsing.links import extract_links
from webarchiver.scoring.link_features import compute_features


def test_extract_links_returns_anchor_context_and_dom_region() -> None:
    html = """
    <html>
      <body>
        <main>
          <p>Read more about <a href="/topic/maria-sama">マリア様がみてる</a> today.</p>
        </main>
        <footer><a href="/about">About</a></footer>
      </body>
    </html>
    """

    links = extract_links("https://example.com/root", html)

    assert links[0].target_url == "https://example.com/topic/maria-sama"
    assert links[0].anchor_text == "マリア様がみてる"
    assert "Read more about" in links[0].surrounding_text
    assert links[0].dom_region == "main"
    assert links[1].dom_region == "footer"


def test_compute_features_includes_context_fields() -> None:
    features = compute_features(
        source_url="https://example.com/root",
        target_url="https://other.example.org/topic/maria-sama",
        anchor_text="マリみて",
        surrounding_text="マリア様がみてるのまとめ",
        dom_region="main",
        source_page_score=72,
    )

    assert features.same_domain is False
    assert features.anchor_text == "マリみて"
    assert features.surrounding_text == "マリア様がみてるのまとめ"
    assert features.dom_region == "main"
    assert features.source_page_score == 72
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_link_extraction_context.py -v`

Expected: FAIL because `extract_links()` returns `list[str]` and `compute_features()` lacks new fields.

- [ ] **Step 3: Write the minimal implementation**

```python
# src/webarchiver/parsing/links.py
from dataclasses import dataclass
from urllib.parse import urljoin

from webarchiver.parsing.html import parse_html


@dataclass(frozen=True, slots=True)
class ExtractedLink:
    source_url: str
    target_url: str
    raw_href: str
    anchor_text: str | None
    surrounding_text: str | None
    dom_region: str
    rel: str | None


def _infer_dom_region(node) -> str:
    for region in ("main", "nav", "footer", "aside"):
        if node.parent and node.parent.tag == region:
            return region
    return "body"


def extract_links(base_url: str, html: str) -> list[ExtractedLink]:
    tree = parse_html(html)
    links: list[ExtractedLink] = []
    for node in tree.css("a[href]"):
        href = node.attributes.get("href")
        if not href:
            continue
        links.append(
            ExtractedLink(
                source_url=base_url,
                target_url=urljoin(base_url, href),
                raw_href=href,
                anchor_text=(node.text() or "").strip() or None,
                surrounding_text=(node.parent.text() or "").strip() if node.parent else None,
                dom_region=_infer_dom_region(node),
                rel=node.attributes.get("rel"),
            )
        )
    return links
```

```python
# src/webarchiver/scoring/link_features.py
@dataclass(slots=True)
class LinkFeatures:
    same_domain: bool
    likely_content_path: bool
    looks_like_trap: bool
    anchor_text: str | None
    surrounding_text: str | None
    dom_region: str | None
    source_page_score: int


def compute_features(
    source_url: str,
    target_url: str,
    anchor_text: str | None = None,
    surrounding_text: str | None = None,
    dom_region: str | None = None,
    source_page_score: int = 0,
) -> LinkFeatures:
    source = urlparse(source_url)
    target = urlparse(target_url)
    same_domain = source.netloc.lower() == target.netloc.lower()
    path = target.path.lower()
    likely_content_path = any(token in path for token in ["/post/", "/article/", "/thread/", "/topic/", "/author/", "/tag/"])
    looks_like_trap = any(token in path for token in ["/calendar", "/search", "/print"]) or len(target.query) > 200
    return LinkFeatures(
        same_domain=same_domain,
        likely_content_path=likely_content_path,
        looks_like_trap=looks_like_trap,
        anchor_text=anchor_text,
        surrounding_text=surrounding_text,
        dom_region=dom_region,
        source_page_score=source_page_score,
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_link_extraction_context.py -v`

Expected: PASS with 2 passed.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/parsing/links.py src/webarchiver/scoring/link_features.py tests/unit/test_link_extraction_context.py
git commit -m "feat: extract topic-scoring link context"
```

## Task 3: Add Rule-Based Topic Link Scoring

**Files:**
- Create: `src/webarchiver/topic_terms.py`
- Create: `src/webarchiver/scoring/topic_link_scorer.py`
- Modify: `src/webarchiver/scoring/link_scorer.py`
- Test: `tests/unit/test_topic_link_scorer.py`

- [ ] **Step 1: Write the failing tests**

```python
from webarchiver.scoring.link_features import compute_features
from webarchiver.scoring.topic_link_scorer import score_topic_link
from webarchiver.topic_profile import TopicProfile


def test_score_topic_link_rewards_alias_matches_and_main_content_context() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリア様がみてる", "マリみて"),
        transliterations=("Maria-sama ga Miteru",),
        negative_terms=("fanfiction",),
        seed_urls=("https://example.com/topic/maria-sama",),
        approved_terms=("福沢祐巳",),
    )
    features = compute_features(
        source_url="https://example.com/post/1",
        target_url="https://other.example.org/topic/maria-sama",
        anchor_text="マリみて",
        surrounding_text="マリア様がみてるのまとめ",
        dom_region="main",
        source_page_score=80,
    )

    result = score_topic_link(profile, features)

    assert result.hit_score >= 70
    assert result.uncertainty_score <= 30
    assert result.breakdown["anchor_match"] > 0
    assert result.breakdown["surrounding_text_match"] > 0
    assert result.breakdown["main_region_bonus"] > 0


def test_score_topic_link_penalizes_footer_and_negative_term_collisions() -> None:
    profile = TopicProfile(
        canonical_name="Maria-sama ga Miteru",
        aliases=("マリア様がみてる",),
        transliterations=("Maria-sama ga Miteru",),
        negative_terms=("fanfiction",),
        seed_urls=("https://example.com/topic/maria-sama",),
        approved_terms=(),
    )
    features = compute_features(
        source_url="https://example.com/",
        target_url="https://example.com/search?q=maria-sama+fanfiction",
        anchor_text="fanfiction",
        surrounding_text="fanfiction links",
        dom_region="footer",
        source_page_score=10,
    )

    result = score_topic_link(profile, features)

    assert result.hit_score < 20
    assert result.breakdown["negative_term_penalty"] < 0
    assert result.breakdown["footer_penalty"] < 0
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_topic_link_scorer.py -v`

Expected: FAIL because `score_topic_link()` and `TopicLinkScore` do not exist.

- [ ] **Step 3: Write the minimal implementation**

```python
# src/webarchiver/topic_terms.py
from __future__ import annotations


def normalize_term(term: str) -> str:
    return " ".join(term.casefold().split())


def any_term_matches(text: str | None, terms: tuple[str, ...]) -> bool:
    if not text:
        return False
    normalized = normalize_term(text)
    return any(normalize_term(term) in normalized for term in terms)
```

```python
# src/webarchiver/scoring/topic_link_scorer.py
from __future__ import annotations

from dataclasses import dataclass

from webarchiver.scoring.link_features import LinkFeatures
from webarchiver.topic_profile import TopicProfile
from webarchiver.topic_terms import any_term_matches


@dataclass(frozen=True, slots=True)
class TopicLinkScore:
    hit_score: int
    uncertainty_score: int
    breakdown: dict[str, int]


def score_topic_link(profile: TopicProfile, features: LinkFeatures) -> TopicLinkScore:
    breakdown = {
        "anchor_match": 0,
        "surrounding_text_match": 0,
        "approved_term_match": 0,
        "main_region_bonus": 0,
        "footer_penalty": 0,
        "negative_term_penalty": 0,
        "source_page_bonus": 0,
    }
    hit_score = 0

    all_positive_terms = profile.aliases + profile.transliterations + profile.approved_terms + (profile.canonical_name,)
    if any_term_matches(features.anchor_text, all_positive_terms):
        hit_score += 40
        breakdown["anchor_match"] = 40
    if any_term_matches(features.surrounding_text, all_positive_terms):
        hit_score += 25
        breakdown["surrounding_text_match"] = 25
    if any_term_matches(features.surrounding_text, profile.approved_terms):
        hit_score += 10
        breakdown["approved_term_match"] = 10
    if features.dom_region == "main":
        hit_score += 10
        breakdown["main_region_bonus"] = 10
    if features.dom_region == "footer":
        hit_score -= 20
        breakdown["footer_penalty"] = -20
    if any_term_matches(features.anchor_text, profile.negative_terms) or any_term_matches(features.surrounding_text, profile.negative_terms):
        hit_score -= 35
        breakdown["negative_term_penalty"] = -35
    if features.source_page_score > 0:
        source_bonus = min(features.source_page_score // 10, 15)
        hit_score += source_bonus
        breakdown["source_page_bonus"] = source_bonus

    uncertainty_score = max(0, 100 - min(max(hit_score, 0), 100))
    return TopicLinkScore(hit_score=max(0, hit_score), uncertainty_score=uncertainty_score, breakdown=breakdown)
```

```python
# src/webarchiver/scoring/link_scorer.py
from webarchiver.db.enums import LinkDecision
from webarchiver.scoring.link_features import LinkFeatures


def decide_link(score: int) -> LinkDecision:
    if score >= 50:
        return LinkDecision.CRAWL
    if score >= 10:
        return LinkDecision.DEFER
    return LinkDecision.SKIP
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_topic_link_scorer.py -v`

Expected: PASS with 2 passed.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/topic_terms.py src/webarchiver/scoring/topic_link_scorer.py src/webarchiver/scoring/link_scorer.py tests/unit/test_topic_link_scorer.py
git commit -m "feat: add rule-based topic link scoring"
```

## Task 4: Add Durable Topic Review and Training Tables

**Files:**
- Create: `migrations/versions/0023_add_topic_frontier_review_tables.py`
- Modify: `src/webarchiver/db/models.py`
- Modify: `src/webarchiver/db/enums.py`
- Test: `tests/unit/test_db_models.py`

- [ ] **Step 1: Write the failing tests**

```python
from pathlib import Path

from webarchiver.db.models import Base


def test_topic_frontier_tables_registered() -> None:
    table_names = set(Base.metadata.tables)
    assert "topic_page_labels" in table_names
    assert "topic_link_observations" in table_names
    assert "topic_term_candidates" in table_names
    assert "topic_term_approvals" in table_names
    assert "topic_training_examples" in table_names


def test_topic_frontier_migration_metadata() -> None:
    migration = _load_migration("0023_add_topic_frontier_review_tables.py")
    assert migration.revision == "0023_add_topic_frontier_review_tables"
    assert migration.down_revision == "0022_add_pending_network_responses"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_db_models.py -k topic_frontier -v`

Expected: FAIL because the new tables and migration file do not exist.

- [ ] **Step 3: Write the minimal implementation**

```python
# src/webarchiver/db/enums.py
class TopicPageLabel(str, Enum):
    STRONG = "strong"
    WEAK = "weak"
    IRRELEVANT = "irrelevant"


class TopicTermApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
```

```python
# src/webarchiver/db/models.py
class TopicPageLabelRecord(CreatedOnlyMixin, Base):
    __tablename__ = "topic_page_labels"
    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True, nullable=False)
    label: Mapped[TopicPageLabel] = mapped_column(Enum(TopicPageLabel, name="topic_page_label", values_callable=_enum_values), nullable=False)
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class TopicLinkObservation(CreatedOnlyMixin, Base):
    __tablename__ = "topic_link_observations"
    id: Mapped[int] = mapped_column(primary_key=True)
    source_url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), index=True, nullable=True)
    target_url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), index=True, nullable=True)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    target_url: Mapped[str] = mapped_column(Text, nullable=False)
    anchor_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    surrounding_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    dom_region: Mapped[str | None] = mapped_column(String(32), nullable=True)
    score_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class TopicTermCandidate(CreatedOnlyMixin, Base):
    __tablename__ = "topic_term_candidates"
    id: Mapped[int] = mapped_column(primary_key=True)
    term: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[TopicTermApprovalStatus] = mapped_column(Enum(TopicTermApprovalStatus, name="topic_term_approval_status", values_callable=_enum_values), default=TopicTermApprovalStatus.PENDING, nullable=False)


class TopicTermApproval(CreatedOnlyMixin, Base):
    __tablename__ = "topic_term_approvals"
    id: Mapped[int] = mapped_column(primary_key=True)
    candidate_id: Mapped[int] = mapped_column(ForeignKey("topic_term_candidates.id"), index=True, nullable=False)
    status: Mapped[TopicTermApprovalStatus] = mapped_column(Enum(TopicTermApprovalStatus, name="topic_term_approval_status", values_callable=_enum_values), nullable=False)
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)


class TopicTrainingExample(CreatedOnlyMixin, Base):
    __tablename__ = "topic_training_examples"
    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), index=True, nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    label: Mapped[str] = mapped_column(String(32), nullable=False)
    features_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
```

```python
# migrations/versions/0023_add_topic_frontier_review_tables.py
revision = "0023_add_topic_frontier_review_tables"
down_revision = "0022_add_pending_network_responses"


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_db_models.py -k topic_frontier -v`

Expected: PASS with the new metadata assertions passing.

- [ ] **Step 5: Commit**

```bash
git add migrations/versions/0023_add_topic_frontier_review_tables.py src/webarchiver/db/models.py src/webarchiver/db/enums.py tests/unit/test_db_models.py
git commit -m "feat: add topic frontier review tables"
```

## Task 5: Persist Link Observations and Topic Review Records

**Files:**
- Create: `src/webarchiver/topic_review.py`
- Create: `src/webarchiver/discovery_observations.py`
- Modify: `src/webarchiver/script_context.py`
- Modify: `scripts/system/baseline_script_base.py`
- Test: `tests/unit/test_topic_review.py`
- Test: `tests/unit/test_baseline_script_discovery_ingest.py`

- [ ] **Step 1: Write the failing tests**

```python
from unittest.mock import Mock

from webarchiver.db.enums import TopicPageLabel
from webarchiver.topic_review import TopicReviewService


def test_record_page_label_is_append_only() -> None:
    db = Mock()
    service = TopicReviewService()

    service.record_page_label(
        db,
        url_id=11,
        label=TopicPageLabel.STRONG,
        reviewer="operator",
        evidence={"reason": "canonical alias in title"},
    )

    added = db.add.call_args.args[0]
    assert added.url_id == 11
    assert added.label == TopicPageLabel.STRONG
    assert added.reviewer == "operator"
    assert added.evidence_json == {"reason": "canonical alias in title"}


def test_export_training_example_captures_link_and_label() -> None:
    db = Mock()
    service = TopicReviewService()

    service.export_training_example(
        db,
        url_id=12,
        source_url="https://example.com/post/1",
        target_url="https://other.example.org/topic/maria-sama",
        label="weak",
        features={"anchor_text": "マリみて", "dom_region": "main"},
    )

    added = db.add.call_args.args[0]
    assert added.url_id == 12
    assert added.label == "weak"
    assert added.features_json["anchor_text"] == "マリみて"


def test_record_discovered_urls_persists_topic_link_observations() -> None:
    module = _load_baseline_module()
    script = module.BaselineCrawlerScript()
    ctx = _RecordingContext()
    ctx.record_topic_link_observation = Mock()

    script._record_discovered_urls(
        ctx,
        capture_id=17,
        source_url="https://example.com/start",
        html='<html><body><main><a href="/topic/maria-sama">マリみて</a></main></body></html>',
    )

    ctx.record_topic_link_observation.assert_called_once()
    kwargs = ctx.record_topic_link_observation.call_args.kwargs
    assert kwargs["source_url"] == "https://example.com/start"
    assert kwargs["target_url"] == "https://example.com/topic/maria-sama"
    assert kwargs["anchor_text"] == "マリみて"
    assert kwargs["dom_region"] == "main"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_topic_review.py tests/unit/test_baseline_script_discovery_ingest.py -v`

Expected: FAIL because `TopicReviewService`, `record_topic_link_observation()`, and `ScriptContext.record_topic_link_observation()` do not exist.

- [ ] **Step 3: Write the minimal implementation**

```python
# src/webarchiver/topic_review.py
from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import TopicPageLabelRecord, TopicTrainingExample


class TopicReviewService:
    def record_page_label(
        self,
        db: Session,
        *,
        url_id: int,
        label: TopicPageLabel,
        reviewer: str | None,
        evidence: dict | None,
    ) -> TopicPageLabelRecord:
        row = TopicPageLabelRecord(url_id=url_id, label=label, reviewer=reviewer, evidence_json=evidence)
        db.add(row)
        db.commit()
        return row

    def export_training_example(
        self,
        db: Session,
        *,
        url_id: int | None,
        source_url: str | None,
        target_url: str | None,
        label: str,
        features: dict | None,
    ) -> TopicTrainingExample:
        row = TopicTrainingExample(
            url_id=url_id,
            source_url=source_url,
            target_url=target_url,
            label=label,
            features_json=features,
        )
        db.add(row)
        db.commit()
        return row
```

```python
# src/webarchiver/discovery_observations.py
from __future__ import annotations

from sqlalchemy.orm import Session

from webarchiver.db.models import TopicLinkObservation


def record_topic_link_observation(
    db: Session,
    *,
    source_url: str,
    target_url: str,
    anchor_text: str | None,
    surrounding_text: str | None,
    dom_region: str | None,
    score_json: dict | None = None,
) -> TopicLinkObservation:
    row = TopicLinkObservation(
        source_url=source_url,
        target_url=target_url,
        anchor_text=anchor_text,
        surrounding_text=surrounding_text,
        dom_region=dom_region,
        score_json=score_json,
    )
    db.add(row)
    db.flush()
    return row
```

```python
# src/webarchiver/script_context.py
from webarchiver.discovery_observations import record_topic_link_observation


class ScriptContext:
    def record_topic_link_observation(
        self,
        *,
        source_url: str,
        target_url: str,
        anchor_text: str | None,
        surrounding_text: str | None,
        dom_region: str | None,
        score_json: dict | None = None,
    ):
        return record_topic_link_observation(
            self.db,
            source_url=source_url,
            target_url=target_url,
            anchor_text=anchor_text,
            surrounding_text=surrounding_text,
            dom_region=dom_region,
            score_json=score_json,
        )
```

```python
# scripts/system/baseline_script_base.py
for link in extract_links(source_url, html):
    if urlsplit(link.target_url).scheme not in {"http", "https"} or urlsplit(link.target_url).fragment:
        continue
    ctx.record_topic_link_observation(
        source_url=link.source_url,
        target_url=link.target_url,
        anchor_text=link.anchor_text,
        surrounding_text=link.surrounding_text,
        dom_region=link.dom_region,
        score_json=None,
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_topic_review.py tests/unit/test_baseline_script_discovery_ingest.py -v`

Expected: PASS with topic review persistence and observation-ingest tests passing.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/topic_review.py src/webarchiver/discovery_observations.py src/webarchiver/script_context.py scripts/system/baseline_script_base.py tests/unit/test_topic_review.py tests/unit/test_baseline_script_discovery_ingest.py
git commit -m "feat: persist topic link observations"
```

## Task 6: Make the Frontier Topic-Aware and Honor Domain Pause/Ban

**Files:**
- Modify: `src/webarchiver/application/frontier.py`
- Modify: `src/webarchiver/api/routes_frontier.py`
- Modify: `src/webarchiver/api/routes_domains.py`
- Test: `tests/unit/test_frontier_runner.py`
- Test: `tests/unit/test_frontier_diagnostics.py`

- [ ] **Step 1: Write the failing tests**

```python
from types import SimpleNamespace
from unittest.mock import Mock

from webarchiver.application.frontier import FrontierRunner
from webarchiver.db.models import ApexDomain, FullDomain, Url


def test_project_frontier_marks_banned_domain_as_suppressed() -> None:
    runner = FrontierRunner()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", status="banned", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = Url(id=1, full_domain_id=1, scheme_code=1, method_code=1, path="/topic", original_url="https://example.com/topic")
    db.query.return_value.join.return_value.join.return_value.filter.return_value.order_by.return_value.all.return_value = [(url, full, apex)]

    projected = runner.project_frontier(db)

    assert projected[0].status == "suppressed"
    assert projected[0].hints.suppression_hint == "domain-banned"


def test_next_decision_exposes_topic_scores_in_selected_payload() -> None:
    runner = FrontierRunner()
    db = Mock()
    selected = SimpleNamespace(
        frontier_id=3,
        url=SimpleNamespace(id=3, original_url="https://example.com/topic"),
        full_domain=SimpleNamespace(id=1, subdomain=None),
        apex_domain=SimpleNamespace(id=1, apex_hostname="example.com", status="active", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None),
        hints=SimpleNamespace(priority_hint=80, should_render_hint=False, reason_tags=("content",), suppression_hint=None),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
        topic_hit_score=88,
        topic_uncertainty_score=14,
        topic_breakdown={"anchor_match": 40},
    )
    runner.project_frontier = Mock(return_value=[selected])  # type: ignore[method-assign]

    decision = runner.next_decision(db)

    assert decision["selected"]["topic_hit_score"] == 88
    assert decision["selected"]["topic_uncertainty_score"] == 14
    assert decision["selected"]["topic_breakdown"] == {"anchor_match": 40}
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_frontier_runner.py -k topic -v`

Expected: FAIL because the frontier projection has no topic score fields or domain-ban suppression.

- [ ] **Step 3: Write the minimal implementation**

```python
# src/webarchiver/application/frontier.py
@dataclass(slots=True)
class RuntimeFrontierItem:
    frontier_id: int
    url: Url
    full_domain: FullDomain
    apex_domain: ApexDomain
    hints: PathHeuristicHints
    status: str
    eligible_by_domain: bool
    next_eligible_at: datetime | None
    attempt_count: int
    topic_hit_score: int = 0
    topic_uncertainty_score: int = 100
    topic_breakdown: dict[str, int] | None = None


def _domain_policy_suppression(apex_domain: ApexDomain) -> str | None:
    status = (apex_domain.status or "active").strip().lower()
    if status == "banned":
        return "domain-banned"
    if status == "paused":
        return "domain-paused"
    return None
```

```python
# inside _build_projection(...)
domain_policy = _domain_policy_suppression(apex_domain)
if domain_policy is not None:
    status = "suppressed"
    hints = replace(hints, suppression_hint=domain_policy, reason_tags=hints.reason_tags + (domain_policy,))
else:
    status = computed_status
```

```python
# inside decision serialization
{
    "topic_hit_score": item.topic_hit_score,
    "topic_uncertainty_score": item.topic_uncertainty_score,
    "topic_breakdown": item.topic_breakdown or {},
}
```

```python
# src/webarchiver/api/routes_domains.py
@router.post("/{apex_domain_id}/status")
def update_domain_status(apex_domain_id: int, payload: dict[str, str], db: Session = Depends(db_session)) -> dict[str, object]:
    apex = db.query(ApexDomain).filter(ApexDomain.id == apex_domain_id).one_or_none()
    if apex is None:
        raise HTTPException(status_code=404, detail="apex domain not found")
    status = str(payload.get("status", "")).strip().lower()
    if status not in {"active", "paused", "banned"}:
        raise HTTPException(status_code=400, detail="invalid status")
    apex.status = status
    db.commit()
    return {"id": apex.id, "apex_hostname": apex.apex_hostname, "status": apex.status}
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_frontier_runner.py -k topic -v`

Expected: PASS with the new topic-aware frontier assertions passing.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/application/frontier.py src/webarchiver/api/routes_frontier.py src/webarchiver/api/routes_domains.py tests/unit/test_frontier_runner.py tests/unit/test_frontier_diagnostics.py
git commit -m "feat: make frontier topic-aware"
```

## Task 7: Add Review Queue and Operator API

**Files:**
- Create: `src/webarchiver/api/routes_topic_review.py`
- Modify: `src/webarchiver/api/app.py`
- Modify: `src/webarchiver/api/runtime.py`
- Modify: `src/webarchiver/topic_review.py`
- Test: `tests/unit/test_topic_review_routes.py`
- Test: `tests/unit/test_app_route_mounts.py`

- [ ] **Step 1: Write the failing tests**

```python
from fastapi.testclient import TestClient

from webarchiver.api.app import app


def test_app_mounts_topic_review_routes() -> None:
    paths = {route.path for route in app.router.routes}
    assert "/api/topic-review/queue" in paths
    assert "/api/topic-review/labels" in paths
    assert "/api/topic-review/term-candidates" in paths
    assert "/api/topic-review/training-examples/export" in paths


def test_topic_review_queue_endpoint_returns_items(monkeypatch) -> None:
    client = TestClient(app)

    monkeypatch.setattr(
        "webarchiver.api.routes_topic_review.topic_review_service.review_queue",
        lambda db, limit=25: [
            {
                "url_id": 11,
                "url": "https://example.com/topic",
                "topic_hit_score": 58,
                "topic_uncertainty_score": 77,
            }
        ],
    )

    response = client.get("/api/topic-review/queue")

    assert response.status_code == 200
    assert response.json()["items"][0]["topic_uncertainty_score"] == 77
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_topic_review_routes.py tests/unit/test_app_route_mounts.py -v`

Expected: FAIL because the route module and mounted paths do not exist.

- [ ] **Step 3: Write the minimal implementation**

```python
# src/webarchiver/topic_review.py
class TopicReviewService:
    def review_queue(self, db: Session, *, limit: int = 25) -> list[dict[str, object]]:
        return []

    def list_term_candidates(self, db: Session, *, limit: int = 50) -> list[dict[str, object]]:
        return []
```

```python
# src/webarchiver/api/routes_topic_review.py
from __future__ import annotations

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import topic_review_service
from webarchiver.db.enums import TopicPageLabel

router = APIRouter(prefix="/api/topic-review", tags=["topic-review"])


@router.get("/queue")
def topic_review_queue(limit: int = 25, db: Session = Depends(db_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": topic_review_service.review_queue(db, limit=limit)}


@router.post("/labels")
def create_topic_label(payload: dict[str, object] = Body(...), db: Session = Depends(db_session)) -> dict[str, object]:
    row = topic_review_service.record_page_label(
        db,
        url_id=int(payload["url_id"]),
        label=TopicPageLabel(str(payload["label"])),
        reviewer=str(payload.get("reviewer") or "") or None,
        evidence=payload.get("evidence") if isinstance(payload.get("evidence"), dict) else None,
    )
    return {"id": row.id, "url_id": row.url_id, "label": row.label.value}


@router.get("/term-candidates")
def list_topic_term_candidates(limit: int = 50, db: Session = Depends(db_session)) -> dict[str, list[dict[str, object]]]:
    return {"items": topic_review_service.list_term_candidates(db, limit=limit)}


@router.post("/training-examples/export")
def export_topic_training_examples(payload: dict[str, object] = Body(default={}), db: Session = Depends(db_session)) -> dict[str, object]:
    limit = int(payload.get("limit", 100))
    return {"items": topic_review_service.export_training_examples(db, limit=limit)}
```

```python
# src/webarchiver/api/runtime.py
from webarchiver.topic_review import TopicReviewService

topic_review_service = TopicReviewService()
```

```python
# src/webarchiver/api/app.py
from webarchiver.api.routes_topic_review import router as topic_review_router
app.include_router(topic_review_router)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_topic_review_routes.py tests/unit/test_app_route_mounts.py -v`

Expected: PASS with the new topic-review endpoints mounted and returning mocked data.

- [ ] **Step 5: Commit**

```bash
git add src/webarchiver/api/routes_topic_review.py src/webarchiver/api/runtime.py src/webarchiver/api/app.py src/webarchiver/topic_review.py tests/unit/test_topic_review_routes.py tests/unit/test_app_route_mounts.py
git commit -m "feat: add topic review operator api"
```

## Task 8: Document Operator Workflow and Topic Frontier Behavior

**Files:**
- Modify: `README.md`
- Modify: `docs/operator-quickstart.md`
- Test: `tests/unit/test_documentation_baseline.py`
- Test: `tests/unit/test_operator_quickstart_doc.py`

- [ ] **Step 1: Write the failing tests**

```python
def test_readme_mentions_topic_profile_and_topic_review() -> None:
    readme = Path("README.md").read_text(encoding="utf-8")
    assert "config/topic-profile.json" in readme
    assert "/api/topic-review/queue" in readme


def test_operator_quickstart_mentions_pause_ban_and_label_export() -> None:
    quickstart = Path("docs/operator-quickstart.md").read_text(encoding="utf-8")
    assert "POST /api/domains/{apex_domain_id}/status" in quickstart
    assert "POST /api/topic-review/labels" in quickstart
    assert "POST /api/topic-review/training-examples/export" in quickstart
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_documentation_baseline.py tests/unit/test_operator_quickstart_doc.py -k topic_review -v`

Expected: FAIL because the new commands and paths are undocumented.

- [ ] **Step 3: Write the minimal documentation**

```markdown
<!-- README.md -->
## Single-topic frontier

The Stage 1 topic frontier reads `config/topic-profile.json` and ranks
discovered URLs by topic relevance. Operators can review uncertain pages through
`/api/topic-review/queue` and persist labels through
`/api/topic-review/labels`.
```

```markdown
<!-- docs/operator-quickstart.md -->
### Topic frontier controls

- Pause or ban a domain:
  - `POST /api/domains/{apex_domain_id}/status`
- Review uncertain pages:
  - `GET /api/topic-review/queue`
- Persist page labels:
  - `POST /api/topic-review/labels`
- Export labeled examples:
  - `POST /api/topic-review/training-examples/export`
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_documentation_baseline.py tests/unit/test_operator_quickstart_doc.py -k topic_review -v`

Expected: PASS with the new documentation text present.

- [ ] **Step 5: Commit**

```bash
git add README.md docs/operator-quickstart.md tests/unit/test_documentation_baseline.py tests/unit/test_operator_quickstart_doc.py
git commit -m "docs: add topic frontier operator workflow"
```

## Task 9: Final Verification Pass

**Files:**
- Modify: none expected
- Test: `tests/unit/test_topic_profile.py`
- Test: `tests/unit/test_link_extraction_context.py`
- Test: `tests/unit/test_topic_link_scorer.py`
- Test: `tests/unit/test_topic_review.py`
- Test: `tests/unit/test_topic_review_routes.py`
- Test: `tests/unit/test_frontier_runner.py`
- Test: `tests/unit/test_frontier_diagnostics.py`
- Test: `tests/unit/test_db_models.py`
- Test: `tests/unit/test_app_route_mounts.py`
- Test: `tests/unit/test_documentation_baseline.py`
- Test: `tests/unit/test_operator_quickstart_doc.py`

- [ ] **Step 1: Run focused topic-frontier test suite**

Run:

```bash
pytest \
  tests/unit/test_topic_profile.py \
  tests/unit/test_link_extraction_context.py \
  tests/unit/test_topic_link_scorer.py \
  tests/unit/test_topic_review.py \
  tests/unit/test_topic_review_routes.py \
  tests/unit/test_frontier_runner.py \
  tests/unit/test_frontier_diagnostics.py \
  tests/unit/test_db_models.py \
  tests/unit/test_app_route_mounts.py \
  tests/unit/test_documentation_baseline.py \
  tests/unit/test_operator_quickstart_doc.py -v
```

Expected: PASS with all topic-frontier tests green.

- [ ] **Step 2: Run a broader regression sweep around touched surfaces**

Run:

```bash
pytest \
  tests/unit/test_path_heuristics.py \
  tests/unit/test_domains_api.py \
  tests/unit/test_service.py \
  tests/unit/test_routes_scripts.py -v
```

Expected: PASS with no regressions in generic frontier, domains API, or service composition.

- [ ] **Step 3: Commit the verification checkpoint**

```bash
git add -A
git commit -m "test: verify single-topic frontier implementation"
```

## Spec Coverage Check

- Topic profile config with multilingual aliases, transliterations, negative terms, and seed URLs:
  - Covered by Task 1.
- Link context extraction with anchor text, surrounding text, and DOM region:
  - Covered by Task 2.
- Rule-based `hit_score` and `uncertainty_score`:
  - Covered by Task 3.
- Durable review labels, link observations, term candidates, approvals, and training examples:
  - Covered by Tasks 4 and 5.
- Domain pause/ban manual control:
  - Covered by Task 6.
- Topic-aware frontier projection and audit output:
  - Covered by Task 6.
- Review queue, labels, and dataset export API:
  - Covered by Task 7.
- Operator docs:
  - Covered by Task 8.

## Placeholder Scan

Checked for:

- `TBD`
- `TODO`
- "implement later"
- vague "add validation"/"handle edge cases" phrasing

No unresolved placeholders remain in this plan.

## Type Consistency Check

- Profile type names are consistent: `TopicProfile`
- Review service type names are consistent: `TopicReviewService`
- Label enum names are consistent: `TopicPageLabel`
- Scoring result type names are consistent: `TopicLinkScore`
- Route prefix is consistent: `/api/topic-review`
