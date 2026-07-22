from __future__ import annotations

import gzip
import json
from pathlib import Path

from webarchiver.g2_benchmarks.metrics import classification_metrics, ranking_metrics
from webarchiver.g2_benchmarks.webkb import (
    WebKBDataset,
    WebKBLink,
    WebKBPage,
    decode_webkb_identifier,
    load_webkb,
    strip_mime_header,
)
from webarchiver.g2_benchmarks.webkb_benchmark import (
    BenchmarkConfig,
    _admitted_source_links,
    _choose_seeds,
    _harvest_auc,
    _term_rate,
    _visible_fragment_text,
    evaluate_frontier_fold,
    evaluate_link_fold,
    evaluate_page_fold,
    evaluate_term_fold,
    run_webkb_benchmark,
)


def test_webkb_identifier_and_mime_header_are_decoded() -> None:
    assert decode_webkb_identifier(r"http\:^^www\.cs\.cornell\.edu^Info^x.html") == "http://www.cs.cornell.edu/Info/x.html"
    assert strip_mime_header("Date: now\r\nContent-Type: text/html\r\n\r\n<body>x</body>") == "<body>x</body>"
    assert strip_mime_header("<body>already body</body>") == "<body>already body</body>"


def test_loader_uses_page_directory_labels_and_discards_predictions(tmp_path: Path) -> None:
    root = tmp_path / "ilp-data"
    page_dir = root / "page-text" / "course" / "cornell"
    relation_dir = root / "background-relations"
    anchor_dir = root / "anchor-text" / "cornell"
    neighborhood_dir = root / "neighborhood-text" / "cornell"
    for path in (page_dir, relation_dir, anchor_dir, neighborhood_dir):
        path.mkdir(parents=True)
    page_path = page_dir / "http:^^www.cs.cornell.edu^course.html.gz"
    with gzip.open(page_path, "wt", encoding="utf-8") as stream:
        stream.write("Date: now\nContent-Type: text/html\n\n<html><main>course syllabus</main></html>")
    # This file intentionally claims the opposite class.  The loader must not
    # read predicted page-classes relations as gold.
    prediction_dir = relation_dir / "page-classes.sans-cornell.gz"
    with gzip.open(prediction_dir, "wt", encoding="utf-8") as stream:
        stream.write("*student(page)\nhttp\\:^^www\\.cs\\.cornell\\.edu^course\\.html\n")
    common = "^23link-to(linkid, page, page, linktag)\nG1, http\\:^^www\\.cs\\.cornell\\.edu^course\\.html, http\\:^^www\\.cs\\.cornell\\.edu^course\\.html, LATERAL\n"
    with gzip.open(relation_dir / "common.gz", "wt", encoding="utf-8") as stream:
        stream.write(common)
    (anchor_dir / "G1").write_text("Course syllabus", encoding="utf-8")
    (neighborhood_dir / "G1").write_text("<main><a href=\"/course.html\">Course syllabus</a></main>", encoding="utf-8")

    dataset = load_webkb(root)

    assert len(dataset.pages) == 1
    assert dataset.pages[0].label == "course"
    assert dataset.pages[0].html.startswith("<html>")
    assert dataset.links[0].anchor_text == "Course syllabus"
    assert dataset.links[0].neighborhood_text.startswith("<main>")


def test_benchmark_context_uses_visible_text_not_html_attributes() -> None:
    assert _visible_fragment_text(
        '<main><a href="/course/syllabus" title="course syllabus">Profile</a></main>'
    ) == "Profile"


def test_term_rate_uses_shared_lexical_boundaries() -> None:
    pages = (
        WebKBPage(
            "https://example.test/exact",
            "cornell",
            "course",
            "<main>an art exhibit</main>",
            "exact",
        ),
        WebKBPage(
            "https://example.test/embedded",
            "cornell",
            "other",
            "<main>an article about design</main>",
            "embedded",
        ),
    )

    assert _term_rate(pages, "art") == 0.5


def test_metrics_expose_auc_calibration_and_ranking_cutoffs() -> None:
    classification = classification_metrics([1, 0, 1, 0], [90, 10, 70, 20], threshold=50)
    ranking = ranking_metrics([1, 0, 1, 0], [90, 10, 70, 20], ks=(1, 2, 4))

    assert classification["roc_auc"] == 1.0
    assert classification["average_precision"] == 1.0
    assert classification["threshold"]["f1"] == 1.0
    assert "brier" in classification and "ece_10" in classification
    assert ranking["mrr"] == 1.0
    assert ranking["recall_at_2"] == 1.0
    assert ranking["ndcg_at_2"] == 1.0


def _synthetic_dataset() -> WebKBDataset:
    pages = (
        WebKBPage("https://cornell.example/", "cornell", "department", "<main>department home</main>", "root"),
        WebKBPage("https://cornell.example/course", "cornell", "course", "<main>course course course syllabus syllabus lecture</main>", "course"),
        WebKBPage("https://cornell.example/noise", "cornell", "other", "<main>sports club</main>", "noise"),
        WebKBPage("https://texas.example/", "texas", "department", "<main>department home</main>", "root"),
        WebKBPage("https://texas.example/course", "texas", "course", "<main>course course course lecture lecture assignment</main>", "course"),
        WebKBPage("https://texas.example/noise", "texas", "other", "<main>sports club</main>", "noise"),
    )
    links = (
        WebKBLink("G1", "cornell", "https://cornell.example/", "https://cornell.example/course", "down", "Course", "<main><a>Course</a></main>"),
        WebKBLink("G2", "cornell", "https://cornell.example/", "https://cornell.example/noise", "down", "Sports", "<main><a>Sports</a></main>"),
        WebKBLink("G5", "cornell", "https://cornell.example/", "https://cornell.example/course", "down", "Duplicate course", "<main><a>Duplicate</a></main>"),
        WebKBLink("G3", "texas", "https://texas.example/", "https://texas.example/course", "down", "Course", "<main><a>Course</a></main>"),
        WebKBLink("G4", "texas", "https://texas.example/", "https://texas.example/noise", "down", "Sports", "<main><a>Sports</a></main>"),
    )
    return WebKBDataset(pages=pages, links=links)


def test_all_webkb_tasks_are_reproducible_on_fixed_fold() -> None:
    dataset = _synthetic_dataset()
    page = evaluate_page_fold(dataset, "course", "cornell")
    link = evaluate_link_fold(dataset, "course", "cornell")
    term = evaluate_term_fold(dataset, "course", "cornell", top_k=5)
    frontier = evaluate_frontier_fold(dataset, "course", "cornell", budgets=(1, 2, 3), seed=7)

    assert page["sample_count"] == 3
    assert page["metrics"]["threshold"]["recall"] > 0
    assert link["sample_count"] == 2
    assert link["duplicate_target_count"] == 1
    assert "ranking" in link["metrics"]
    assert set(link["ablations"]) == {
        "current",
        "anchor_only",
        "context_only",
        "dom_only",
        "visible_text_only",
    }
    assert "same_domain" not in link["slices"]
    assert "cross_domain" not in link["slices"]
    assert "url_only" not in link["ablations"]
    assert link["visible_context_nonempty_rate"] == 1.0
    assert "failure_slices" in term
    assert frontier["seed_urls"]
    assert set(frontier["policies"]) == {"random", "sweep_fifo", "sweep_admission", "score_priority"}
    assert frontier["policy_contract"]["current_as_built_proxy"] == "sweep_admission"
    assert all("harvest_auc" in frontier["policies"][policy] for policy in frontier["policies"])

    first = run_webkb_benchmark(
        dataset,
        BenchmarkConfig(topics=("course",), folds=("cornell",), budgets=(1, 2, 3), seed=7, term_top_k=5),
    )
    second = run_webkb_benchmark(
        dataset,
        BenchmarkConfig(topics=("course",), folds=("cornell",), budgets=(1, 2, 3), seed=7, term_top_k=5),
    )
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    aggregate = first["tasks"]["course"]["frontier_replay"]["aggregate"]
    assert "ndcg_at_10" in aggregate["sweep_admission"]["curve_metrics"]["3"]


def test_sweep_admission_sorts_strong_then_shuffles_probability_band() -> None:
    source = "https://example.edu/"
    links = [
        WebKBLink("G1", "cornell", source, "https://example.edu/strong", "down", "", ""),
        WebKBLink("G2", "cornell", source, "https://example.edu/high-band", "down", "", ""),
        WebKBLink("G3", "cornell", source, "https://example.edu/low-band", "down", "", ""),
        WebKBLink("G4", "cornell", source, "https://example.edu/below", "down", "", ""),
    ]
    scores = {
        (source, links[0].target_url): 70.0,
        (source, links[1].target_url): 50.0,
        (source, links[2].target_url): 30.0,
        (source, links[3].target_url): 10.0,
    }
    hard_accepted = {key: True for key in scores}

    first = _admitted_source_links(links, scores, hard_accepted, seed=11, source=source)
    second = _admitted_source_links(list(reversed(links)), scores, hard_accepted, seed=11, source=source)

    assert first == second
    assert first[0].target_url.endswith("/strong")
    assert all(not link.target_url.endswith("/below") for link in first)
    assert len(first[1:]) <= 2


def test_harvest_auc_uses_requested_budget_when_frontier_exhausts() -> None:
    curve = [
        {"budget": 5, "cost": 2, "recall": 0.5},
        {"budget": 10, "cost": 2, "recall": 0.5},
    ]

    assert _harvest_auc(curve, max_budget=10) == 0.375


def test_seed_selection_uses_graph_structure_not_url_depth() -> None:
    root = "https://z.example/deep/path/that/looks/nonroot"
    child = "https://a.example/"
    leaf = "https://m.example/shallow"
    pages = {
        root: WebKBPage(root, "cornell", "other", "root", "root"),
        child: WebKBPage(child, "cornell", "other", "child", "child"),
        leaf: WebKBPage(leaf, "cornell", "other", "leaf", "leaf"),
    }
    adjacency = {
        root: [
            WebKBLink("G1", "cornell", root, child, "down", "Child", "<main>Child</main>"),
            WebKBLink("G2", "cornell", root, leaf, "down", "Leaf", "<main>Leaf</main>"),
        ],
        child: [
            WebKBLink("G3", "cornell", child, leaf, "down", "Leaf", "<main>Leaf</main>"),
        ],
    }

    assert _choose_seeds(pages, adjacency, count=1) == [root]
