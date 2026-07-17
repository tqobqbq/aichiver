from __future__ import annotations

import hashlib
import itertools
import json
from pathlib import Path

from webarchiver.site_ai.drift_hints import drift_hint
from webarchiver.site_ai.codec_benchmark import _natural_metrics
from webarchiver.site_ai.codec_benchmark_datasets import BenchmarkPage
from webarchiver.site_ai.codec_benchmark_metrics import percentile
from webarchiver.site_ai.execution_assertions import drift_evidence
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError
from webarchiver.site_ai.trial_governance import compact_failure_evidence
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.extract import assert_extract
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html


_REPAIR_ACTION = (
    " Repair only listed mismatches; preserve unrelated fixed anchors; "
    "rerun assertion and historical round-trip."
)


def _hint_length_corpus() -> list[list[dict[str, object]]]:
    kinds = ("route", "anchor", "slot", "iterator", "oneof", "json", "equal", "volatile", "derive")
    row_counts = (1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 3, 3, 3, 4, 5, 8, 12, 20, 230)
    corpus = [
        [
            {
                "field": f"field-{row}",
                "kind": kinds[(case + row) % len(kinds)],
                "reason": f"reason-{case % 4}-{row}",
                "expected": ("值" if case % 3 == 0 else "x") * (1 + (case + row) % 20),
                "observed": {"case": case, "row": row},
            }
            for row in range(row_count)
        ]
        for case, row_count in enumerate(row_counts)
    ]
    corpus.append([
        {
            "field": "field-" + "f" * 200,
            "kind": "anchor",
            "reason": "reason-" + "r" * 200,
            "expected": "e" * 1000,
            "observed": "o" * 1000,
        }
    ])
    return corpus


def _hint_length_summary(corpus: list[list[dict[str, object]]]) -> dict[str, int]:
    lengths = [len(drift_hint(items)) for items in corpus]
    return {
        "p50": int(percentile(lengths, 0.50)),
        "p95": int(percentile(lengths, 0.95)),
        "max": max(lengths),
    }


def test_drift_hint_is_stable_and_names_only_actionable_mismatches() -> None:
    drift = [
        {
            "field": "price",
            "kind": "slot",
            "reason": "slot_absent",
        },
        {
            "field": "h1",
            "kind": "anchor",
            "reason": "anchor_missing",
            "expected": "Product title",
        },
        {
            "field": "page",
            "kind": "route",
            "reason": "root_anchor_absent",
            "expected": "<main>",
        },
        {
            "field": "h1",
            "kind": "anchor",
            "reason": "anchor_missing",
            "expected": "Product title",
        },
    ]

    hint = drift_hint(drift)
    assert hint == drift_hint(list(reversed(drift)))
    assert hint.startswith("Template drift (4):")
    assert "route/root_anchor_absent field=page expected=\"<main>\"" in hint
    assert "anchor/anchor_missing field=h1 expected=\"Product title\" x2" in hint
    assert "slot/slot_absent field=price" in hint
    assert "Select the matching route/template before editing this template." in hint
    assert len(hint) <= 300


def test_drift_hint_bounds_large_values_but_keeps_repair_instruction() -> None:
    drift = [
        {
            "field": f"field-{i}-" + "x" * 500,
            "kind": "anchor",
            "reason": "anchor_missing",
            "expected": {"literal": "y" * 1000},
        }
        for i in range(20)
    ]

    hint = drift_hint(drift)
    assert len(hint) <= 300
    assert "anchor/anchor_missing" in hint
    assert "more in drift/drift_ref" in hint
    assert "Repair only listed mismatches" in hint


def test_drift_hint_character_distribution_is_deterministic_and_bounded() -> None:
    corpus = _hint_length_corpus()
    summary = _hint_length_summary(corpus)

    assert summary == _hint_length_summary([list(reversed(items)) for items in corpus])
    assert summary == {"p50": 247, "p95": 298, "max": 300}
    assert summary["p50"] <= summary["p95"] <= summary["max"] <= 300
    assert all(len(drift_hint(items)) <= 300 for items in corpus)


def test_drift_hint_mismatch_clauses_have_input_evidence_provenance() -> None:
    drift = [
        {
            "field": "headline",
            "kind": "anchor",
            "reason": "anchor_missing",
            "expected": "<h1>",
        },
        {
            "field": "price",
            "kind": "slot",
            "reason": "slot_absent",
            "observed": "$19",
        },
        {
            "field": "items",
            "kind": "iterator",
            "reason": "count_below_min",
            "expected": 2,
            "observed": 0,
        },
    ]

    hint = drift_hint(drift)
    prefix, separator, payload = hint.partition(": ")
    body, action_separator, _action = payload.partition(_REPAIR_ACTION)

    assert (prefix, separator, action_separator) == ("Template drift (3)", ": ", _REPAIR_ACTION)
    assert body.split("; ") == [
        'anchor/anchor_missing field=headline expected="<h1>"',
        'slot/slot_absent field=price observed="$19"',
        "iterator/count_below_min field=items expected=2 observed=0",
    ]


def test_drift_hint_and_canonical_hash_are_stable_across_all_input_permutations() -> None:
    drift = [
        {"field": "price", "kind": "slot", "reason": "absent"},
        {"field": "price", "kind": "slot", "reason": "absent"},
        {"field": "items", "kind": "iterator", "reason": "empty", "expected": 1, "observed": 0},
        {"field": "sku", "kind": "equal", "reason": "changed", "expected": "A", "observed": "B"},
    ]

    hints = {drift_hint(permutation) for permutation in itertools.permutations(drift)}
    digests = {hashlib.sha256(hint.encode("utf-8")).hexdigest() for hint in hints}

    assert len(hints) == 1
    assert digests == {"2f76bc90ae4bb8c0541738043442c223be3d76cecfc3c2ca0019b23b3daca10e"}


def test_drift_evidence_exposes_hint_and_keeps_full_sidecar(tmp_path) -> None:
    drift = [
        {"field": f"h{i}", "kind": "anchor", "reason": "anchor_missing", "expected": "x"}
        for i in range(230)
    ]

    evidence = drift_evidence(drift, package_path=str(tmp_path))
    assert evidence["drift_total"] == 230
    assert evidence["drift"] == drift[:50]
    assert isinstance(evidence["drift_hint"], str)
    sidecar_path = Path(str(evidence["drift_ref"]))
    assert sidecar_path.is_file()
    assert sidecar_path.parent == tmp_path / "reviews"
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    assert sidecar["profile"] == "site-ai-drift-sidecar-v1"
    assert sidecar["drift_total"] == len(drift)
    assert sidecar["drift"] == drift
    assert sidecar["drift_hint"] == evidence["drift_hint"]


def test_compact_failure_evidence_preserves_drift_hint() -> None:
    drift = [{"field": "title", "kind": "anchor", "reason": "anchor_missing", "expected": "Title"}]
    failure = SiteAiAssertionError(
        "codec structural assert failed: drift",
        failure_kind="structure_assert_fail",
        evidence={"drift": drift, "drift_total": 1, "drift_hint": drift_hint(drift)},
    )

    payload = compact_failure_evidence(failure, rewrite_failures=1)
    assert payload["evidence"]["drift_hint"] == drift_hint(drift)


def test_benchmark_drift_example_uses_the_same_compact_hint() -> None:
    template = Template(parts=["<main><h1>", Hole(field="title"), "</h1><footer>Stable</footer></main>"])
    plan = compile_codec_html(to_codec_html(template), cache=False)
    page = BenchmarkPage(
        "synthetic",
        "catalog",
        "drift-1",
        "<main><h1>Title</h1><footer>Changed</footer></main>",
    )
    result = assert_extract(plan, page.html)

    assert result.status == "drift"
    metrics = _natural_metrics(plan, (page,), [result], [0.001])
    assert metrics["drift_examples"][0]["drift_hint"] == drift_hint(result.drift)
    assert len(metrics["drift_examples"][0]["drift_hint"]) <= 300
