# Single-Topic Cross-Site Frontier Design

## Goal

Build a continuous frontier for one theme only, where the crawler may discover
new domains across the web, but every discovered URL is ranked by its expected
chance of matching the target topic.

The topic is initially defined by hand, then expanded through human-reviewed
candidate terms. The system must also surface the most uncertain pages for
manual review, record those judgments as durable training data, and let the
operator pause or ban individual domains at any time.

This is a crawler frontier and review loop, not a full search engine.

## Context

The current repository already has most of the needed scaffolding:

- `src/webarchiver/application/frontier.py` projects frontier candidates from
  the `urls` table and already records frontier audits and leases.
- `src/webarchiver/scheduler/path_heuristics.py` computes path-level priority
  and suppression hints.
- `src/webarchiver/scoring/link_features.py` and
  `src/webarchiver/scoring/link_scorer.py` already provide a thin scoring layer.
- `src/webarchiver/parsing/links.py` currently extracts only resolved URLs from
  `<a href>`.
- `src/webarchiver/api/routes_frontier.py` already exposes frontier diagnostics and
  decision-audit endpoints.
- `ApexDomain`, `Url`, and `FrontierDecisionAudit` already exist in the schema.

The current frontier is generic. This design adds a topic layer on top of it,
without replacing the existing URL state model.

## Recommended Approach

Use a two-stage design:

1. Stage 1: rule-based topic frontier with human review and manual term approval
2. Stage 2: DB-backed topic profiles plus a lightweight learned reranker trained
   from the human labels

No machine learning is required for Stage 1. The first version should rely on
rules, evidence, and reviewer feedback.

## Scope

In scope:

- single-topic frontier ranking for cross-site discovery
- topic-aware link scoring using anchor text, surrounding text, URL tokens, and
  source-page context
- open-ended crawling until the operator stops it manually
- domain controls for `allow`, `pause`, and `ban`
- review queue for uncertain or high-value unlabeled pages
- three-class page labels: `strong`, `weak`, `irrelevant`
- term candidate mining from strong pages versus weak/irrelevant pages
- human approval of candidate terms before they enter the active topic profile
- training-set export from operator judgments

Out of scope:

- full search engine indexing
- autonomous stopping criteria
- multi-topic scheduling in the first slice
- end-to-end ML training pipeline in Stage 1
- replacing the existing frontier state model

## Architecture

### Topic Profile

Stage 1 stores the active topic in a config file.

Recommended default:

- `config/topic-profile.json`
- override via `WEBARCHIVER_TOPIC_PROFILE_PATH`

The profile should include:

- canonical topic name
- aliases in multiple languages and scripts
- transliterations
- known negative terms
- seed URLs
- approved high-signal terms
- optional domain hints

Stage 2 can move this into a `topic_profiles` table and an API surface, but the
first implementation should keep the profile file-based and easy to edit.

### Link Evidence Extractor

`src/webarchiver/parsing/links.py` should evolve from URL-only extraction to
evidence extraction.

Each discovered link should carry:

- `source_url`
- `target_url`
- `raw_href`
- `anchor_text`
- `surrounding_text`
- `dom_region` such as `main`, `nav`, `footer`, `sidebar`, `comment`, `related`
- `rel`
- source-page topic score
- source-page label if available

The extractor must preserve enough context to explain why a URL was ranked up
or down.

### Topic Scorer

The scoring layer should keep two separate numbers:

- `hit_score`: how likely the URL is to match the topic
- `uncertainty_score`: how useful the URL is for manual review

The score should combine:

- anchor-text matches
- surrounding-text matches
- URL token matches
- source-page strength
- same-domain or same-section support
- historical repeated hits from already-strong pages
- negative signals from nav/footer/search/login/trap-like regions

The first version should remain rule-based. The output should include a
breakdown so operator decisions are explainable.

### Frontier Projection

The frontier should continue to read from the `urls` table.

Selection order should be driven by:

1. domain status
2. topic hit score
3. uncertainty score
4. existing path heuristics
5. recrawl and failure state

The system should not add a hard completion state. It runs until the operator
stops the process or pauses the topic profile.

## Data Model

### Existing tables to reuse

- `apex_domains`: use `status` as the domain control surface
- `urls`: keep URL-level crawl state here
- `frontier_decision_audits`: record ranking and decision evidence

Recommended domain statuses:

- `active`
- `paused`
- `banned`

### New review and learning records

Add small durable records for topic work:

- `topic_page_labels`
- `topic_link_observations`
- `topic_term_candidates`
- `topic_term_approvals`
- `topic_training_examples`

Stage 2 may add a `topic_profiles` table once the config-driven version is
validated.

Minimal semantics:

- `topic_page_labels` is append-only reviewer truth for a URL
- `topic_link_observations` records discovered edges and their context
- `topic_term_candidates` stores proposed new terms and their evidence
- `topic_term_approvals` stores the human decision for each candidate term
- `topic_training_examples` is the exportable dataset for later learning

## Data Flow

```text
seed URL
  -> crawl
  -> extract links with context
  -> score page and links against topic profile
  -> enqueue discovered URLs into the existing frontier state
  -> project frontier with topic + path + recrawl scores
  -> surface uncertain or unlabeled pages in review queue
  -> record human label and domain decision
  -> mine candidate terms from strong pages
  -> require human approval before terms enter the active profile
```

## Review Queue

The review queue should prefer pages that are:

- close to the decision boundary
- high `hit_score` but still unlabeled
- high `hit_score` with mixed positive and negative evidence
- from a new domain with weak support
- likely topic-related but not yet confirmed

The review queue should also expose likely false positives, so the operator can
train the system on what not to chase.

## Term Mining

Terms should be mined by enrichment, not raw frequency.

Candidate terms should be:

- much more common in `strong` pages than in `irrelevant` pages
- supported by a minimum number of strong examples
- normalized across scripts and transliterations
- biased toward proper nouns, aliases, titles, character names, volume names,
  and other topic-specific entities

`weak` pages should be treated as lower-confidence evidence, not as hard
negatives.

## Human Control Surface

The operator needs three controls:

1. Domain control
   - pause a domain
   - ban a domain
   - re-enable a paused domain

2. Page review
   - inspect the most uncertain pages
   - inspect high-score unlabeled pages
   - label each page as `strong`, `weak`, or `irrelevant`

3. Term review
   - approve or reject candidate terms
   - see which strong pages generated each candidate

The domain control can be backed by direct edits to `apex_domains.status` in
Stage 1, with API support added for operator ergonomics.

## Stage 2 Learning Loop

Once enough labels exist, the system can train a lightweight reranker from:

- page labels
- link observations
- approved term history
- domain outcomes

The learned component should only help rank uncertain candidates. It should not
replace the explicit topic rules or the human approval gate for new terms.

## Error Handling

The system should fail loudly for:

- missing or malformed topic profile config
- invalid candidate-term approval state
- domain control conflicts
- label persistence failures
- extractor failures on malformed HTML

If the frontier cannot score a page, it should record the failure and keep the
row visible for inspection rather than silently dropping it.

## Testing Strategy

Required coverage:

- link extraction preserves anchor and surrounding context
- topic scoring rewards explicit topic matches and penalizes trap regions
- review queue returns the highest-uncertainty unlabeled pages
- domain pause/ban suppresses frontier eligibility
- label writes are append-only and exportable
- candidate term mining prefers strong-over-irrelevant enrichment
- approved terms affect subsequent scoring
- frontier audits capture score breakdowns for operator diagnosis

## Completion Criteria

This design is complete when:

- one topic can run indefinitely until manually stopped
- the operator can pause or ban domains
- uncertain pages are easy to surface and review
- human labels are preserved as durable training data
- candidate terms require approval before they affect scoring
- Stage 1 ships without requiring machine learning
