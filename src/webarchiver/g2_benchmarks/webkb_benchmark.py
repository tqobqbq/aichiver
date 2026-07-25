"""End-to-end G2 benchmarks on the official CMU WebKB corpus.

The benchmark is deliberately replay-only: no network, database, browser, or
LLM is needed once the WebKB ILP archive has been downloaded and extracted.
Every fold holds one university out, which makes lexical and frontier scores
measure cross-site transfer instead of memorisation of one site's templates.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
import math
import random
import re
from statistics import mean
from typing import Iterable, Sequence

from webarchiver.candidate_discovery.config import cached_url_filter_policy
from webarchiver.candidate_discovery.hard_filters import apply_hard_filters
from webarchiver.candidate_discovery.priority import NEUTRAL_EXPECTED_REWARD, fuse_priority
from webarchiver.candidate_discovery.rule_scorer import score_candidate
from webarchiver.candidate_discovery.types import UrlCandidate
from webarchiver.extract.readable_text import readable_text_preview
from webarchiver.g2_benchmarks.metrics import (
    aggregate_reports,
    classification_metrics,
    ranking_metrics,
)
from webarchiver.g2_benchmarks.webkb import WebKBDataset, WebKBLink, WebKBPage
from webarchiver.parsing.html import parse_html
from webarchiver.scoring.lexical import term_matches
from webarchiver.scoring.link_features import compute_features
from webarchiver.scoring.link_context import LinkDomContext
from webarchiver.scoring.term_mining import MinedDocument, TermMiningParameters, mine_terms
from webarchiver.scoring.topic_link_scorer import score_topic_link
from webarchiver.scoring.topic_profile import TopicProfile, TopicSeedUrl
from webarchiver.scoring.topic_terms import any_term_matches
from webarchiver.scoring.topic_page_scorer import score_topic_page


BENCHMARK_PROFILE = "g2-webkb-visible-dom-frontier-v2"
DEFAULT_SEED = 20260714
DEFAULT_TOPICS = ("course", "faculty", "student")
DEFAULT_BUDGETS = (5, 10, 25, 50, 100, 200)

# These are deliberately small, human-readable zero-shot profiles.  The gold
# labels still come only from page-text directories; aliases are the model
# input and are recorded in the report for auditability.
TOPIC_TERMS: dict[str, tuple[str, tuple[str, ...]]] = {
    "course": (
        "course",
        ("courses", "class", "classes", "lecture", "syllabus", "assignment", "curriculum"),
    ),
    "faculty": (
        "faculty",
        ("professor", "prof", "instructor", "researcher", "advisor", "faculty"),
    ),
    "student": (
        "student",
        ("students", "graduate", "undergraduate", "phd", "doctoral", "fellow"),
    ),
    "staff": (
        "staff",
        ("staff", "administration", "administrator", "office", "secretary"),
    ),
    "department": (
        "department",
        ("department", "computer science", "school", "university"),
    ),
    "research.project": (
        "research project",
        ("research", "project", "laboratory", "laboratory", "lab", "group"),
    ),
    "other": ("other", ()),
}


@dataclass(frozen=True, slots=True)
class BenchmarkConfig:
    topics: tuple[str, ...] = DEFAULT_TOPICS
    folds: tuple[str, ...] = ()
    budgets: tuple[int, ...] = DEFAULT_BUDGETS
    seed: int = DEFAULT_SEED
    include_rows: bool = False
    term_top_k: int = 20


def topic_profile(topic: str) -> TopicProfile:
    """Construct the audited zero-shot profile used by all G2 tasks."""

    canonical, aliases = TOPIC_TERMS.get(topic, (topic, ()))
    return TopicProfile(
        canonical_name=canonical,
        aliases=tuple(aliases),
        transliterations=(),
        negative_terms=(),
        seed_urls=(TopicSeedUrl("https://webkb.invalid/seed", source="benchmark"),),
        approved_terms=(),
    )


def run_webkb_benchmark(dataset: WebKBDataset, config: BenchmarkConfig | None = None) -> dict[str, object]:
    """Run page, link, term-mining, and fixed-budget frontier evaluations."""

    config = config or BenchmarkConfig()
    topics = tuple(config.topics)
    unknown_topics = sorted(set(topics) - set(TOPIC_TERMS))
    if unknown_topics:
        raise ValueError(f"unknown topic(s): {', '.join(unknown_topics)}")
    folds = tuple(config.folds) or dataset.universities
    unknown_folds = sorted(set(folds) - set(dataset.universities))
    if unknown_folds:
        raise ValueError(f"unknown fold university(ies): {', '.join(unknown_folds)}")
    budgets = tuple(sorted({int(value) for value in config.budgets if int(value) > 0}))
    if not budgets:
        raise ValueError("budgets must contain at least one positive integer")

    tasks: dict[str, object] = {}
    for topic in topics:
        page_folds = [evaluate_page_fold(dataset, topic, fold, include_rows=config.include_rows) for fold in folds]
        link_folds = [evaluate_link_fold(dataset, topic, fold, include_rows=config.include_rows) for fold in folds]
        term_folds = [
            evaluate_term_fold(dataset, topic, fold, top_k=config.term_top_k, include_rows=config.include_rows)
            for fold in folds
        ]
        frontier_folds = [
            evaluate_frontier_fold(
                dataset,
                topic,
                fold,
                budgets=budgets,
                seed=config.seed,
                include_rows=config.include_rows,
            )
            for fold in folds
        ]
        tasks[topic] = {
            "profile": _profile_manifest(topic),
            "page_scorer": {"folds": page_folds, "aggregate": aggregate_reports(page_folds)},
            "link_scorer": {"folds": link_folds, "aggregate": aggregate_reports(link_folds)},
            "term_mining": {"folds": term_folds, "aggregate": aggregate_reports(term_folds)},
            "frontier_replay": {
                "folds": frontier_folds,
                "aggregate": _aggregate_frontier(frontier_folds, budgets),
            },
        }

    runtime_policy = cached_url_filter_policy()
    report: dict[str, object] = {
        "profile": BENCHMARK_PROFILE,
        "status": "ok" if dataset.pages else "failed",
        "uses_real_llm": False,
        "seed": config.seed,
        "runtime_policy": {
            "version": runtime_policy.version,
            "admit_threshold": runtime_policy.admit_threshold,
            "admit_floor": runtime_policy.admit_floor,
            "probabilistic_admit_per_page": runtime_policy.probabilistic_admit_per_page,
            "ml_priority_scale": runtime_policy.ml_priority_scale,
            "empty_model_prediction": NEUTRAL_EXPECTED_REWARD,
        },
        "parameters": {
            "topics": list(topics),
            "folds": list(folds),
            "budgets": list(budgets),
            "include_rows": config.include_rows,
            "term_top_k": config.term_top_k,
            "split_protocol": "leave_one_university_out",
        },
        "dataset": {
            "name": "CMU WebKB ILP 1998 / four university corpus",
            "page_count": len(dataset.pages),
            "link_count": len(dataset.links),
            "universities": list(dataset.universities),
            "labels": list(dataset.labels),
            "fingerprint_sha256": dataset.fingerprint_sha256,
            "gold_sources": {
                "page_labels": "page-text/<label>/<university>/ directory",
                "links": "background-relations/common.gz link-to relation",
                "anchor_context": "anchor-text/<university>/<link_id>",
                "neighborhood_context": "neighborhood-text/<university>/<link_id>",
            },
            "leakage_controls": [
                "MIME headers are removed before page scoring and term mining.",
                "page-classes.sans-* predicted labels are never read.",
                "each fold evaluates one held-out university; profile terms are fixed before evaluation.",
            ],
        },
        "tasks": tasks,
        "improvements": _find_improvements(tasks),
        "scope_limits": [
            "WebKB supplies captured HTML bodies and anchor/neighborhood fragments, but not a modern DOM-region annotation; DOM region is therefore reported as a proxy inferred from tags.",
            "Frontier replay treats one fetch as unit cost and restricts each fold to the held-out university; cross-university edges are counted as off-site opportunities, not silently fetched.",
            "Term-mining held-out precision is an occurrence/lift proxy for useful vocabulary, not a human approval label.",
        ],
    }
    return report


def evaluate_page_fold(
    dataset: WebKBDataset,
    topic: str,
    heldout_university: str,
    *,
    include_rows: bool = False,
) -> dict[str, object]:
    profile = topic_profile(topic)
    pages = [page for page in dataset.pages if page.university == heldout_university]
    labels = [int(page.label == topic) for page in pages]
    scores = [score_topic_page(page.html, profile) for page in pages]
    metrics = classification_metrics(labels, scores, threshold=70)
    slices = {
        label: classification_metrics(
            [int(page.label == topic) for page in pages if page.label == label or page.label == topic],
            [score for page, score in zip(pages, scores) if page.label == label or page.label == topic],
            threshold=70,
        )
        for label in sorted({page.label for page in pages})
    }
    rows = [
        {
            "url": page.url,
            "label": page.label,
            "gold": bool(page.label == topic),
            "score": score,
            "error": _classification_error(page.label == topic, score, 70),
        }
        for page, score in zip(pages, scores)
    ]
    report: dict[str, object] = {
        "heldout_university": heldout_university,
        "task": "page_scorer",
        "label_alignment": "exact page-text directory label",
        "sample_count": len(pages),
        "positive_count": sum(labels),
        "metrics": metrics,
        "label_slices": slices,
        "failure_slices": _page_failure_slices(pages, scores, topic),
    }
    if include_rows:
        report["rows"] = rows
    return report


def evaluate_link_fold(
    dataset: WebKBDataset,
    topic: str,
    heldout_university: str,
    *,
    include_rows: bool = False,
) -> dict[str, object]:
    profile = topic_profile(topic)
    page_map = dataset.pages_by_url
    source_pages = {page.url: page for page in dataset.pages if page.university == heldout_university}
    source_scores = {url: score_topic_page(page.html, profile) for url, page in source_pages.items()}
    raw_links = [link for link in dataset.links if link.source_url in source_pages]
    all_links = _first_links_by_source_target(raw_links)
    scored: list[dict[str, object]] = []
    for link in all_links:
        target = page_map.get(link.target_url)
        source_score = source_scores[link.source_url]
        context_text = _visible_fragment_text(link.neighborhood_text)
        features = compute_features(
            anchor_text=link.anchor_text,
            surrounding_text=context_text,
            dom=LinkDomContext.bounded(region=_infer_dom_region(link.neighborhood_text)),
            source_page_score=source_score,
        )
        current = score_topic_link(profile, features)
        priority_score, hard_accepted = _cold_start_priority(
            profile,
            link,
            source_page_score=source_score,
        )
        target_known = target is not None
        if not target_known:
            # Unknown targets are useful for coverage diagnostics, but cannot
            # be assigned a supervised relevance label without inventing gold.
            scored.append(
                {
                    "link": link,
                    "score": current.hit_score,
                    "priority_score": priority_score,
                    "hard_accepted": hard_accepted,
                    "rule_gap_score": current.rule_gap_score,
                    "target": None,
                    "known": False,
                    "features": features,
                    "breakdown": current.breakdown,
                }
            )
            continue
        scored.append(
            {
                "link": link,
                "score": current.hit_score,
                "priority_score": priority_score,
                "hard_accepted": hard_accepted,
                "rule_gap_score": current.rule_gap_score,
                "target": target,
                "known": True,
                "positive": target.label == topic,
                "features": features,
                "breakdown": current.breakdown,
            }
        )

    known = [row for row in scored if row["known"]]
    labels = [int(row["positive"]) for row in known]
    scores = [float(row["score"]) for row in known]
    admission_scores = [float(row["priority_score"]) if row["hard_accepted"] else 0.0 for row in known]
    ranking = ranking_metrics(labels, scores)
    classification = classification_metrics(labels, scores, threshold=60)
    ablations = _link_ablations(profile, known)
    slices = _link_slices(known, topic)
    rows = [_link_row(row) for row in known]
    report: dict[str, object] = {
        "heldout_university": heldout_university,
        "task": "link_scorer_visible_text_dom_only",
        "label_alignment": "exact target page-text directory label; unknown targets excluded from supervised metrics",
        "sample_count": len(known),
        "positive_count": sum(labels),
        "raw_candidate_count": len(raw_links),
        "duplicate_target_count": len(raw_links) - len(all_links),
        "all_candidate_count": len(all_links),
        "unknown_target_count": len(all_links) - len(known),
        "unknown_target_rate": (len(all_links) - len(known)) / len(all_links) if all_links else 0.0,
        "anchor_nonempty_rate": sum(bool(row["link"].anchor_text.strip()) for row in scored) / len(scored) if scored else 0.0,
        "visible_context_nonempty_rate": sum(
            bool(row["features"].surrounding_text)
            for row in scored
        ) / len(scored) if scored else 0.0,
        "metrics": {**classification, "ranking": ranking},
        "ablations": ablations,
        "slices": slices,
        "failure_slices": _link_failure_slices(known, topic),
        "admission": {
            "score_source": "score_candidate.rule_score fused with neutral empty-model prediction 0.5",
            "floor_20": _admission_metrics(labels, admission_scores, 20),
            "threshold_60": _admission_metrics(labels, admission_scores, 60),
        },
    }
    if include_rows:
        report["rows"] = rows
    return report


def evaluate_term_fold(
    dataset: WebKBDataset,
    topic: str,
    heldout_university: str,
    *,
    top_k: int = 20,
    include_rows: bool = False,
) -> dict[str, object]:
    train = [page for page in dataset.pages if page.university != heldout_university]
    test = [page for page in dataset.pages if page.university == heldout_university]
    documents = [
        MinedDocument(
            text=readable_text_preview(page.html),
            topic_score=90 if page.label == topic else 5,
            document_key=page.source_path,
        )
        for page in train
    ]
    params = TermMiningParameters(
        positive_threshold=70,
        background_threshold=20,
        min_positive_doc_freq=3,
        top_k=max(1, int(top_k)),
    )
    mined = mine_terms(documents, params)
    positive_test = [page for page in test if page.label == topic]
    negative_test = [page for page in test if page.label != topic]
    term_rows: list[dict[str, object]] = []
    for term in mined:
        key = term.term.casefold()
        pos_rate = _term_rate(positive_test, key)
        neg_rate = _term_rate(negative_test, key)
        term_rows.append(
            {
                "term": term.term,
                "kind": term.kind,
                "train_score": term.score,
                "positive_doc_freq": term.positive_doc_freq,
                "background_doc_freq": term.background_doc_freq,
                "positive_occurrences": term.positive_occurrences,
                "background_occurrences": term.background_occurrences,
                "positive_doc_rate": term.positive_doc_rate,
                "background_doc_rate": term.background_doc_rate,
                "document_rate_lift": term.document_rate_lift,
                "boundary_entropy": term.boundary_entropy if math.isfinite(term.boundary_entropy) else None,
                "heldout_positive_rate": pos_rate,
                "heldout_negative_rate": neg_rate,
                "heldout_lift": pos_rate - neg_rate,
                "heldout_support": pos_rate > neg_rate,
            }
        )
    supported = [row for row in term_rows if row["heldout_support"]]
    report: dict[str, object] = {
        "heldout_university": heldout_university,
        "task": "term_mining",
        "label_alignment": "proxy: held-out page occurrence lift against exact directory labels",
        "train_document_count": len(train),
        "test_document_count": len(test),
        "positive_test_count": len(positive_test),
        "negative_test_count": len(negative_test),
        "mined_term_count": len(term_rows),
        "supported_term_count": len(supported),
        "metrics": {
            "precision_at_k": len(supported) / len(term_rows) if term_rows else 0.0,
            "mean_heldout_lift": mean([float(row["heldout_lift"]) for row in term_rows]) if term_rows else 0.0,
            "mean_positive_rate": mean([float(row["heldout_positive_rate"]) for row in term_rows]) if term_rows else 0.0,
            "mean_negative_rate": mean([float(row["heldout_negative_rate"]) for row in term_rows]) if term_rows else 0.0,
            "positive_document_frequency_mean": mean([term.positive_doc_freq for term in mined]) if mined else 0.0,
        },
        "failure_slices": {
            "unsupported_top_terms": [row for row in term_rows if not row["heldout_support"]][:10],
        },
    }
    if include_rows:
        report["rows"] = term_rows
    else:
        report["top_terms"] = term_rows
    return report


def evaluate_frontier_fold(
    dataset: WebKBDataset,
    topic: str,
    heldout_university: str,
    *,
    budgets: Sequence[int],
    seed: int,
    include_rows: bool = False,
    admission_threshold: int | None = None,
    admission_floor: int | None = None,
    probabilistic_admit_per_page: int | None = None,
) -> dict[str, object]:
    """Replay random, sweep FIFO/admission, and score-priority policies."""

    profile = topic_profile(topic)
    runtime_policy = cached_url_filter_policy()
    threshold = runtime_policy.admit_threshold if admission_threshold is None else int(admission_threshold)
    floor = runtime_policy.admit_floor if admission_floor is None else int(admission_floor)
    quota = (
        runtime_policy.probabilistic_admit_per_page
        if probabilistic_admit_per_page is None
        else int(probabilistic_admit_per_page)
    )
    if floor < 0 or floor >= threshold or quota < 0:
        raise ValueError("admission floor/threshold/quota are invalid")
    pages = {page.url: page for page in dataset.pages if page.university == heldout_university}
    if not pages:
        return {"heldout_university": heldout_university, "task": "frontier_replay", "policies": {}}
    raw_edges = [link for link in dataset.links if link.source_url in pages]
    adjacency: dict[str, list[WebKBLink]] = defaultdict(list)
    cross_site_edges = 0
    unknown_edges = 0
    for link in raw_edges:
        target = dataset.pages_by_url.get(link.target_url)
        if target is None:
            unknown_edges += 1
            continue
        if target.university != heldout_university:
            cross_site_edges += 1
            continue
        adjacency[link.source_url].append(link)
    for links in adjacency.values():
        links.sort(key=lambda link: int(link.link_id[1:]))
    score_cache, hard_accepted = _build_link_score_cache(profile, pages, adjacency)
    seeds = _choose_seeds(pages, adjacency)
    reachable = _reachable(seeds, adjacency, hard_accepted=hard_accepted)
    reachable_positive = {url for url in reachable if pages[url].label == topic}
    policy_reports: dict[str, object] = {}
    for policy_name in ("random", "sweep_fifo", "sweep_admission", "score_priority"):
        curve, order = _replay_policy(
            policy_name,
            pages,
            adjacency,
            seeds,
            score_cache,
            budgets=budgets,
            seed=seed,
            positive_urls=reachable_positive,
            hard_accepted=hard_accepted,
            admission_threshold=threshold,
            admission_floor=floor,
            probabilistic_admit_per_page=quota,
        )
        max_budget = max(budgets)
        auc = _harvest_auc(curve, max_budget=max_budget)
        policy_reports[policy_name] = {
            "curve": curve,
            "harvest_auc": auc,
            "max_budget": max_budget,
            "cost_per_positive": (
                len(order) / sum(pages[url].label == topic for url in order)
                if any(pages[url].label == topic for url in order)
                else None
            ),
            "fetched_order": order if include_rows else order[: max_budget],
        }
    # Admission is measured independently of ordering: this distinguishes a
    # weak score from a weak queue implementation and exposes gate recall.
    gate_scores = [score_cache[(source, target)] if hard_accepted[(source, target)] else 0.0 for source, target in score_cache]
    gate_labels = [int(pages[target].label == topic) for source, target in score_cache]
    admission = {
        f"floor_{floor}": _admission_metrics(gate_labels, gate_scores, floor),
        f"threshold_{threshold}": _admission_metrics(gate_labels, gate_scores, threshold),
    }
    return {
        "heldout_university": heldout_university,
        "task": "frontier_replay",
        "label_alignment": "exact page-text labels on reachable held-out-university pages",
        "seed_urls": seeds,
        "reachable_page_count": len(reachable),
        "reachable_positive_count": len(reachable_positive),
        "candidate_edge_count": len(raw_edges),
        "unknown_target_edge_count": unknown_edges,
        "cross_site_edge_count": cross_site_edges,
        "cross_site_edge_rate": cross_site_edges / len(raw_edges) if raw_edges else 0.0,
        "policy_contract": {
            "current_as_built_proxy": "sweep_admission",
            "seed_strategy": "three shallow/high-outdegree held-out-site URLs selected without target labels",
            "sweep_admission": (
                f"FIFO after hard filters; >={threshold} admitted in score order, "
                f"[{floor},{threshold}) seed-shuffled then probability-drawn with "
                f"per-page successful quota={quota}"
            ),
            "sweep_fifo": "hard-filtered discovery-order FIFO without relevance admission, isolating scheduler topology",
            "score_priority": "hard-filtered counterfactual best-first ordering by cold-start rule priority; not the current scheduler",
            "random": "hard-filtered uniform random frontier comparator",
            "unsupported": [
                "fast lane: runtime latency/pending state is absent from WebKB",
                "persisted FTRL weights: no project-specific online model state is part of the public corpus",
            ],
        },
        "admission": admission,
        "policies": policy_reports,
    }


def _profile_manifest(topic: str) -> dict[str, object]:
    profile = topic_profile(topic)
    return {
        "canonical_name": profile.canonical_name,
        "aliases": list(profile.aliases),
        "negative_terms": list(profile.negative_terms),
        "approved_terms": list(profile.approved_terms),
        "source": "fixed benchmark profile, not learned from held-out fold",
    }


def _classification_error(gold: bool, score: float, threshold: float) -> str:
    predicted = score >= threshold
    if gold and not predicted:
        return "false_negative"
    if not gold and predicted:
        return "false_positive"
    return "correct"


def _page_failure_slices(pages: Sequence[WebKBPage], scores: Sequence[float], topic: str) -> dict[str, object]:
    false_positive = [
        {"url": page.url, "label": page.label, "score": score}
        for page, score in zip(pages, scores)
        if page.label != topic and score >= 70
    ]
    false_negative = [
        {"url": page.url, "label": page.label, "score": score}
        for page, score in zip(pages, scores)
        if page.label == topic and score < 70
    ]
    return {
        "false_positive_count": len(false_positive),
        "false_negative_count": len(false_negative),
        "top_false_positives": sorted(false_positive, key=lambda row: (-row["score"], row["url"]))[:10],
        "top_false_negatives": sorted(false_negative, key=lambda row: (row["score"], row["url"]))[:10],
    }


def _infer_dom_region(fragment: str) -> str | None:
    lower = fragment.casefold()
    if re.search(r"<\s*(nav|menu)\b", lower):
        return "nav"
    if re.search(r"<\s*footer\b", lower):
        return "footer"
    if re.search(r"<\s*main\b", lower):
        return "main"
    if re.search(r"<\s*article\b", lower):
        return "article"
    if re.search(r"<\s*(aside|ul|ol|li)\b", lower):
        return "related"
    return None


def _cold_start_priority(
    profile: TopicProfile,
    link: WebKBLink,
    *,
    source_page_score: int,
) -> tuple[float, bool]:
    candidate = UrlCandidate(
        url=link.target_url,
        source_url=link.source_url,
        source_attr="href",
        source_selector="a[href]",
        raw_value=link.target_url,
        anchor_text=link.anchor_text,
        surrounding_text=_visible_fragment_text(link.neighborhood_text),
        dom=LinkDomContext.bounded(region=_infer_dom_region(link.neighborhood_text)),
    )
    candidate = apply_hard_filters(candidate, cached_url_filter_policy())
    if not candidate.accepted:
        return 0.0, False
    candidate = score_candidate(
        candidate,
        topic_profile=profile,
        source_page_score=source_page_score,
    )
    policy = cached_url_filter_policy()
    return float(
        fuse_priority(
            candidate.score.rule_score,
            NEUTRAL_EXPECTED_REWARD,
            confidence=0.0,
            scale=policy.ml_priority_scale,
        )
    ), True


def _link_row(row: dict[str, object]) -> dict[str, object]:
    link: WebKBLink = row["link"]
    target: WebKBPage = row["target"]
    features = row["features"]
    return {
        "link_id": link.link_id,
        "source_url": link.source_url,
        "target_url": link.target_url,
        "target_label": target.label,
        "target_university": target.university,
        "gold": bool(row["positive"]),
        "score": row["score"],
        "priority_score": row["priority_score"],
        "hard_accepted": row["hard_accepted"],
        "rule_gap_score": row["rule_gap_score"],
        "dom_region": features.dom.region,
        "anchor_chars": len(link.anchor_text),
        "context_chars": len(features.surrounding_text or ""),
    }


def _link_ablations(profile: TopicProfile, rows: Sequence[dict[str, object]]) -> dict[str, object]:
    terms = (*profile.aliases, profile.canonical_name)
    labels = [int(row["positive"]) for row in rows]
    current = [float(row["score"]) for row in rows]
    anchor = [40.0 if any_term_matches(row["link"].anchor_text, terms) else 0.0 for row in rows]
    context = [25.0 if any_term_matches(row["features"].surrounding_text, terms) else 0.0 for row in rows]
    dom = [_dom_only_score(row["features"].dom.region) for row in rows]
    visible_text = [anchor_score + context_score for anchor_score, context_score in zip(anchor, context)]
    return {
        "current": {**classification_metrics(labels, current, threshold=60), "ranking": ranking_metrics(labels, current)},
        "anchor_only": {**classification_metrics(labels, anchor, threshold=40), "ranking": ranking_metrics(labels, anchor)},
        "context_only": {**classification_metrics(labels, context, threshold=25), "ranking": ranking_metrics(labels, context)},
        "dom_only": {**classification_metrics(labels, dom, threshold=10), "ranking": ranking_metrics(labels, dom)},
        "visible_text_only": {
            **classification_metrics(labels, visible_text, threshold=40),
            "ranking": ranking_metrics(labels, visible_text),
        },
    }


def _link_slices(rows: Sequence[dict[str, object]], topic: str) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, predicate in (
        ("anchor_empty", lambda row: not bool(row["link"].anchor_text.strip())),
        ("anchor_nonempty", lambda row: bool(row["link"].anchor_text.strip())),
        ("context_empty", lambda row: not bool(row["features"].surrounding_text)),
        ("context_nonempty", lambda row: bool(row["features"].surrounding_text)),
        ("dom_content", lambda row: row["features"].dom.region in {"main", "article"}),
        ("dom_boilerplate", lambda row: row["features"].dom.region in {"nav", "aside", "footer", "related"}),
    ):
        selected = [row for row in rows if predicate(row)]
        labels = [int(row["positive"]) for row in selected]
        scores = [float(row["score"]) for row in selected]
        result[name] = {
            "sample_count": len(selected),
            "positive_count": sum(labels),
            "metrics": {**classification_metrics(labels, scores, threshold=60), "ranking": ranking_metrics(labels, scores)},
        }
    return result


def _dom_only_score(region: str) -> float:
    return 10.0 if region in {"main", "article"} else 0.0


def _visible_fragment_text(fragment: str) -> str:
    if not fragment:
        return ""
    document = parse_html(fragment)
    for node in document.css("script,style,noscript,template"):
        node.decompose()
    root = document.root
    return root.text(separator=" ", strip=True) if root is not None else ""


def _link_failure_slices(rows: Sequence[dict[str, object]], topic: str) -> dict[str, object]:
    false_positive = [
        _link_row(row)
        for row in rows
        if not row["positive"] and float(row["score"]) >= 60
    ]
    false_negative = [
        _link_row(row)
        for row in rows
        if row["positive"] and float(row["score"]) < 20
    ]
    return {
        "false_positive_count": len(false_positive),
        "false_negative_count_below_floor": len(false_negative),
        "top_false_positives": sorted(false_positive, key=lambda row: (-row["score"], row["target_url"]))[:10],
        "top_false_negatives": sorted(false_negative, key=lambda row: (row["score"], row["target_url"]))[:10],
    }


def _admission_metrics(labels: Sequence[int], scores: Sequence[float], threshold: float) -> dict[str, object]:
    selected = [score >= threshold for score in scores]
    tp = sum(bool(label) and keep for label, keep in zip(labels, selected))
    fp = sum(not bool(label) and keep for label, keep in zip(labels, selected))
    fn = sum(bool(label) and not keep for label, keep in zip(labels, selected))
    positives = sum(labels)
    return {
        "threshold": threshold,
        "selected_count": sum(selected),
        "selected_rate": sum(selected) / len(selected) if selected else 0.0,
        "precision": tp / (tp + fp) if tp + fp else 0.0,
        "recall": tp / positives if positives else 0.0,
        "false_positive_count": fp,
        "false_negative_count": fn,
    }


def _term_rate(pages: Sequence[WebKBPage], term: str) -> float:
    if not pages:
        return 0.0
    return sum(
        term_matches(readable_text_preview(page.html), term)
        for page in pages
    ) / len(pages)


def _choose_seeds(pages: dict[str, WebKBPage], adjacency: dict[str, list[WebKBLink]], count: int = 3) -> list[str]:
    # Prefer high-outdegree structural roots while preserving dataset order for
    # ties. Gold labels and URL syntax are deliberately absent from selection.
    indegree = {url: 0 for url in pages}
    for links in adjacency.values():
        for link in links:
            if link.target_url in indegree:
                indegree[link.target_url] += 1
    ranked = sorted(
        pages,
        key=lambda url: (
            indegree[url] > 0,
            indegree[url],
            -len(adjacency.get(url, ())),
        ),
    )
    return ranked[: max(1, min(count, len(ranked)))]


def _reachable(
    seeds: Sequence[str],
    adjacency: dict[str, list[WebKBLink]],
    *,
    hard_accepted: dict[tuple[str, str], bool] | None = None,
) -> set[str]:
    seen = set(seeds)
    queue = deque(seeds)
    while queue:
        source = queue.popleft()
        for link in adjacency.get(source, ()):
            if hard_accepted is not None and not hard_accepted.get((source, link.target_url), False):
                continue
            if link.target_url not in seen:
                seen.add(link.target_url)
                queue.append(link.target_url)
    return seen


def _build_link_score_cache(
    profile: TopicProfile,
    pages: dict[str, WebKBPage],
    adjacency: dict[str, list[WebKBLink]],
) -> tuple[dict[tuple[str, str], float], dict[tuple[str, str], bool]]:
    source_scores = {url: score_topic_page(page.html, profile) for url, page in pages.items()}
    cache: dict[tuple[str, str], float] = {}
    hard_accepted: dict[tuple[str, str], bool] = {}
    for source, links in adjacency.items():
        for link in links:
            key = (source, link.target_url)
            score, accepted = _cold_start_priority(
                profile,
                link,
                source_page_score=source_scores[source],
            )
            # extract_links() de-duplicates target URLs before scoring; keep
            # the first discovery-order edge rather than letting a later
            # duplicate silently improve its priority.
            if key not in cache:
                cache[key] = score
                hard_accepted[key] = accepted
    return cache, hard_accepted


def _replay_policy(
    policy: str,
    pages: dict[str, WebKBPage],
    adjacency: dict[str, list[WebKBLink]],
    seeds: Sequence[str],
    score_cache: dict[tuple[str, str], float],
    *,
    budgets: Sequence[int],
    seed: int,
    positive_urls: set[str],
    hard_accepted: dict[tuple[str, str], bool],
    admission_threshold: int = 60,
    admission_floor: int = 20,
    probabilistic_admit_per_page: int = 2,
) -> tuple[list[dict[str, object]], list[str]]:
    rng = random.Random(f"{seed}:{policy}:{','.join(seeds)}")
    frontier: list[str] = list(seeds)
    queued = set(frontier)
    frontier_priority = {url: 0.0 for url in frontier}
    fetched: list[str] = []
    max_budget = max(budgets)
    while frontier and len(fetched) < max_budget:
        if policy == "random":
            index = rng.randrange(len(frontier))
            current = frontier.pop(index)
        elif policy in {"sweep_fifo", "sweep_admission"}:
            current = frontier.pop(0)
        elif policy == "score_priority":
            index = max(
                range(len(frontier)),
                key=lambda idx: (frontier_priority.get(frontier[idx], 0.0), frontier[idx]),
            )
            current = frontier.pop(index)
        else:
            raise ValueError(f"unknown replay policy: {policy}")
        fetched.append(current)
        source_links = list(adjacency.get(current, ()))
        if policy == "sweep_admission":
            source_links = _admitted_source_links(
                source_links,
                score_cache,
                hard_accepted,
                seed=seed,
                source=current,
                threshold=admission_threshold,
                floor=admission_floor,
                quota=probabilistic_admit_per_page,
            )
        for link in source_links:
            target = link.target_url
            key = (current, target)
            if not hard_accepted.get(key, False):
                continue
            if target not in queued:
                queued.add(target)
                frontier.append(target)
                frontier_priority[target] = score_cache.get((current, target), 0.0)
            elif target in frontier:
                frontier_priority[target] = max(
                    frontier_priority.get(target, 0.0),
                    score_cache.get((current, target), 0.0),
                )
    curve: list[dict[str, object]] = []
    for budget in budgets:
        prefix = fetched[:budget]
        positives = sum(url in positive_urls for url in prefix)
        recall = positives / len(positive_urls) if positive_urls else 0.0
        labels = [int(url in positive_urls) for url in prefix]
        # Ranking metrics here evaluate fetch order, not the model score again.
        # A descending synthetic score preserves the observed policy order.
        order_scores = [float(len(prefix) - index) for index in range(len(prefix))]
        curve.append(
            {
                "budget": budget,
                "fetched_count": len(prefix),
                "positive_count": positives,
                "recall": recall,
                "precision": positives / len(prefix) if prefix else 0.0,
                "cost": len(prefix),
                "cost_per_positive": len(prefix) / positives if positives else None,
                "ranking": {**ranking_metrics(labels, order_scores, ks=(1, 5, 10, 20)), "harvest_recall": recall},
                "frontier_exhausted": len(prefix) < budget,
            }
        )
    return curve, fetched


def _admitted_source_links(
    links: Sequence[WebKBLink],
    score_cache: dict[tuple[str, str], float],
    hard_accepted: dict[tuple[str, str], bool],
    *,
    seed: int,
    source: str,
    threshold: int = 60,
    floor: int = 20,
    quota: int = 2,
) -> list[WebKBLink]:
    # The production pipeline de-duplicates target URLs before scoring, keeps
    # discovery order within equal-priority candidates, admits the >=60 band, then
    # shuffles [20,60) before drawing until two successful probabilistic
    # admissions have been consumed.  A per-source RNG makes that contract
    # deterministic without coupling the result to another replay policy.
    first_by_target = {link.target_url: link for link in _first_links_by_source_target(links)}
    candidates = sorted(
        (
            link
            for link in first_by_target.values()
            if hard_accepted.get((source, link.target_url), False)
        ),
        key=lambda link: -score_cache.get((source, link.target_url), 0.0),
    )
    admitted: list[WebKBLink] = []
    banded: list[tuple[WebKBLink, float]] = []
    for link in candidates:
        score = score_cache.get((source, link.target_url), 0.0)
        if score >= threshold:
            admitted.append(link)
        elif score >= floor:
            banded.append((link, (score - floor) / (threshold - floor)))
    rng = random.Random(f"{seed}:admission-band:{source}")
    rng.shuffle(banded)
    remaining = quota
    for link, probability in banded:
        if remaining <= 0:
            break
        if rng.random() < probability:
            admitted.append(link)
            remaining -= 1
    return admitted


def _first_links_by_source_target(links: Sequence[WebKBLink]) -> list[WebKBLink]:
    first: dict[tuple[str, str], WebKBLink] = {}
    for link in links:
        first.setdefault((link.source_url, link.target_url), link)
    return list(first.values())


def _harvest_auc(curve: Sequence[dict[str, object]], *, max_budget: int) -> float:
    if not curve or max_budget <= 0:
        return 0.0
    points = [(0.0, 0.0)] + [
        (min(1.0, float(row["budget"]) / max_budget), float(row["recall"])) for row in curve
    ]
    area = 0.0
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        area += (x1 - x0) * (y0 + y1) / 2.0
    return area


def _aggregate_frontier(folds: Sequence[dict[str, object]], budgets: Sequence[int]) -> dict[str, object]:
    policies = ("random", "sweep_fifo", "sweep_admission", "score_priority")
    aggregate: dict[str, object] = {}
    for policy in policies:
        rows = [fold["policies"][policy] for fold in folds if policy in fold.get("policies", {})]
        aggregate[policy] = {
            "fold_count": len(rows),
            "harvest_auc": _scalar_summary([float(row["harvest_auc"]) for row in rows]),
            "cost_per_positive": _scalar_summary(
                [float(row["cost_per_positive"]) for row in rows if row["cost_per_positive"] is not None]
            ),
            "curve": {
                str(budget): _scalar_summary(
                    [float(point["recall"]) for row in rows for point in row["curve"] if point["budget"] == budget]
                )
                for budget in budgets
            },
            "curve_metrics": {
                str(budget): {
                    "recall": _frontier_point_summary(rows, budget, "recall"),
                    "precision": _frontier_point_summary(rows, budget, "precision"),
                    "cost": _frontier_point_summary(rows, budget, "cost"),
                    "cost_per_positive": _frontier_point_summary(rows, budget, "cost_per_positive"),
                    "mrr": _frontier_ranking_summary(rows, budget, "mrr"),
                    "ndcg_at_10": _frontier_ranking_summary(rows, budget, "ndcg_at_10"),
                    "recall_at_10": _frontier_ranking_summary(rows, budget, "recall_at_10"),
                }
                for budget in budgets
            },
        }
    return aggregate


def _frontier_point_summary(
    rows: Sequence[dict[str, object]],
    budget: int,
    metric: str,
) -> dict[str, object]:
    values = [
        float(point[metric])
        for row in rows
        for point in row["curve"]
        if point["budget"] == budget and point.get(metric) is not None
    ]
    return _scalar_summary(values)


def _frontier_ranking_summary(
    rows: Sequence[dict[str, object]],
    budget: int,
    metric: str,
) -> dict[str, object]:
    values = [
        float(point["ranking"][metric])
        for row in rows
        for point in row["curve"]
        if point["budget"] == budget and point.get("ranking", {}).get(metric) is not None
    ]
    return _scalar_summary(values)


def _scalar_summary(values: Sequence[float]) -> dict[str, object]:
    if not values:
        return {"mean": None, "std": None, "count": 0}
    avg = sum(values) / len(values)
    variance = sum((value - avg) ** 2 for value in values) / len(values)
    return {"mean": round(avg, 8), "std": round(math.sqrt(variance), 8), "count": len(values)}


def _find_improvements(tasks: dict[str, object]) -> list[dict[str, object]]:
    improvements: list[dict[str, object]] = []
    for topic, task in tasks.items():
        page = task["page_scorer"]["aggregate"].get("numeric", {})
        page_f1 = _aggregate_value(page, "metrics.threshold.f1")
        if page_f1 is not None and page_f1 < 0.60:
            improvements.append(
                {
                    "topic": topic,
                    "area": "page_scorer",
                    "severity": "high",
                    "evidence": {"leave_one_university_out_f1_mean": page_f1},
                    "action": "Add token-aware lexical expansion or a semantic reranker; current substring rules miss cross-site terminology and over-score boilerplate.",
                }
            )
        link = task["link_scorer"]["aggregate"].get("numeric", {})
        link_ap = _aggregate_value(link, "metrics.average_precision")
        if link_ap is not None and link_ap < 0.60:
            improvements.append(
                {
                    "topic": topic,
                    "area": "link_scorer",
                    "severity": "high",
                    "evidence": {"average_precision_mean": link_ap},
                    "action": "Learn anchor/neighborhood features with cross-site validation and calibrate the 20/60 admission gates.",
                }
            )
        frontier = task["frontier_replay"]["aggregate"]
        admission_auc = _nested_mean(frontier, "sweep_admission.harvest_auc")
        fifo_auc = _nested_mean(frontier, "sweep_fifo.harvest_auc")
        priority_auc = _nested_mean(frontier, "score_priority.harvest_auc")
        if admission_auc is not None and fifo_auc is not None and admission_auc + 0.05 < fifo_auc:
            improvements.append(
                {
                    "topic": topic,
                    "area": "frontier_replay",
                    "severity": "high",
                    "evidence": {"sweep_admission_harvest_auc": admission_auc, "sweep_fifo_harvest_auc": fifo_auc},
                    "action": "Retune admission floors/probabilities or reserve exploration quota; current admission loses positives that FIFO can reach under the same budget.",
                }
            )
        if admission_auc is not None and priority_auc is not None and priority_auc > admission_auc + 0.05:
            improvements.append(
                {
                    "topic": topic,
                    "area": "frontier_replay",
                    "severity": "medium",
                    "evidence": {
                        "sweep_admission_harvest_auc": admission_auc,
                        "counterfactual_score_priority_harvest_auc": priority_auc,
                    },
                    "action": "Evaluate a bounded priority or fast-lane overlay without replacing the persisted sweep contract; score-priority is a counterfactual, not current behavior.",
                }
            )
        term = task["term_mining"]["aggregate"].get("numeric", {})
        term_precision = _aggregate_value(term, "metrics.precision_at_k")
        if term_precision is not None and term_precision < 0.60:
            improvements.append(
                {
                    "topic": topic,
                    "area": "term_mining",
                    "severity": "medium",
                    "evidence": {"heldout_occurrence_lift_precision_mean": term_precision},
                    "action": "Increase document support and contrastive separation, then review mined terms before profile approval; current vocabulary has weak held-out lift.",
                }
            )
    return improvements


def _aggregate_value(numeric: object, key: str) -> float | None:
    if not isinstance(numeric, dict):
        return None
    value = numeric.get(key)
    if isinstance(value, dict) and isinstance(value.get("mean"), (int, float)):
        return float(value["mean"])
    return None


def _nested_mean(value: object, dotted: str) -> float | None:
    current = value
    for part in dotted.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    if isinstance(current, dict) and isinstance(current.get("mean"), (int, float)):
        return float(current["mean"])
    return None


__all__ = [
    "BENCHMARK_PROFILE",
    "BenchmarkConfig",
    "DEFAULT_BUDGETS",
    "DEFAULT_SEED",
    "DEFAULT_TOPICS",
    "TOPIC_TERMS",
    "evaluate_frontier_fold",
    "evaluate_link_fold",
    "evaluate_page_fold",
    "evaluate_term_fold",
    "run_webkb_benchmark",
    "topic_profile",
]
