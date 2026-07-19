from __future__ import annotations

import hashlib
import json

import pytest

from webarchiver.site_ai.drift_hints import drift_hint
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_crawlers import (
    observe_codec_round_trip_samples,
    validate_codec_round_trip_samples,
)
from webarchiver.site_ai.round_trip_evidence import round_trip_difference
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.site_ai.template_tree.residual import ResidualMask


def _title_template() -> Template:
    return Template(parts=["<main><h1>", Hole(field="title"), "</h1></main>"])


def test_observe_codec_round_trip_samples_returns_full_evidence_for_every_sample() -> None:
    observations = observe_codec_round_trip_samples(
        _title_template(),
        [
            {
                "capture_id": 41,
                "url": "https://example.test/ok",
                "html": "<main><h1>Hello</h1></main>",
            },
            {
                "capture_id": "42",
                "url": "https://example.test/drift",
                "raw_html": "<main><h1>Hello</h1><p>extra</p></main>",
            },
            {"url": "https://example.test/empty", "html": " \n"},
        ],
    )

    assert observations[0] == {
        "index": 0,
        "url": "https://example.test/ok",
        "status": "ok",
        "passed": True,
        "round_trip_equal": True,
        "drift": [],
        "drift_hint": "",
        "capture_id": 41,
    }
    expected_drift = [
        {
            "field": "*",
            "kind": "anchor",
            "reason": "anchor_missing",
            "observed": None,
            "expected": "</h1></main>",
        }
    ]
    assert observations[1] == {
        "index": 1,
        "url": "https://example.test/drift",
        "status": "drift",
        "passed": False,
        "round_trip_equal": None,
        "drift": expected_drift,
        "drift_hint": drift_hint(expected_drift),
    }
    assert observations[2] == {
        "index": 2,
        "url": "https://example.test/empty",
        "status": "empty",
        "passed": False,
        "round_trip_equal": None,
        "drift": [],
        "drift_hint": "",
    }


def test_observe_codec_round_trip_samples_structures_byte_exact_mismatch(monkeypatch) -> None:
    from webarchiver.site_ai.template_tree import residual

    monkeypatch.setattr(residual, "residual_round_trip_equal", lambda *_args: False)
    sample = {"url": "https://example.test/mismatch", "html": "<main><h1>Hello</h1></main>"}

    [observation] = observe_codec_round_trip_samples(_title_template(), [sample])
    difference = observation.pop("round_trip_difference")
    assert observation == {
        "index": 0,
        "url": "https://example.test/mismatch",
        "status": "ok",
        "passed": False,
        "round_trip_equal": False,
        "drift": [],
        "drift_hint": "",
    }
    assert difference["reason"] == (
        "round_trip_predicate_false_without_reconstruction_difference"
    )
    assert difference["original_page"]["sha256"] == hashlib.sha256(
        sample["html"].encode()
    ).hexdigest()
    with pytest.raises(SitePackageError) as caught:
        validate_codec_round_trip_samples(_title_template(), [sample], label="0.codec.html")
    assert str(caught.value) == (
        "codec round-trip sample 0 for 0.codec.html did not reconstruct masked byte-exact"
    )


def test_round_trip_difference_reports_full_output_and_absolute_first_difference() -> None:
    evidence = round_trip_difference("abc", "axc", [], [])

    assert evidence["reason"] == "unmasked_reconstruction_mismatch"
    assert evidence["reconstructed_output"]["chars"] == 3
    assert evidence["original_page"]["chars"] == 3
    assert evidence["first_difference"]["first_char"] == 1
    assert evidence["first_difference"]["reconstructed_span"]["text"] == "abc"
    assert evidence["first_difference"]["original_span"]["text"] == "axc"


def test_round_trip_difference_copies_masked_original_before_comparing() -> None:
    rendered = "AxxBbadC"
    original = "AyyBgoodC"
    evidence = round_trip_difference(
        rendered,
        original,
        [],
        [
            ResidualMask(
                field="masked",
                kind="opaque",
                rendered_start=1,
                rendered_end=3,
                page_start=1,
                page_end=3,
            )
        ],
    )

    reconstructed = "AyyBbadC"
    assert evidence["comparison"] == "masked_residual"
    assert evidence["mask_count"] == 1
    assert evidence["reconstructed_output"]["sha256"] == hashlib.sha256(
        reconstructed.encode()
    ).hexdigest()
    assert evidence["original_page"]["sha256"] == hashlib.sha256(
        original.encode()
    ).hexdigest()
    assert evidence["first_difference"]["first_char"] == 4
    assert evidence["failing_segment"]["original_range"] == [3, len(original)]


def test_round_trip_difference_context_never_includes_adjacent_masked_value() -> None:
    evidence = round_trip_difference(
        "xxxBAD",
        "TOP-SECRETGOOD",
        [],
        [
            ResidualMask(
                field="opaque",
                kind="opaque",
                rendered_start=0,
                rendered_end=3,
                page_start=0,
                page_end=len("TOP-SECRET"),
            )
        ],
    )

    assert evidence["first_difference"]["first_char"] == len("TOP-SECRET")
    assert evidence["first_difference"]["reconstructed_span"]["text"] == "BAD"
    assert evidence["first_difference"]["original_span"]["text"] == "GOOD"
    assert "TOP-SECRET" not in json.dumps(evidence)


def test_observe_codec_round_trip_samples_structures_internal_errors_without_hiding_them_from_validator(
    monkeypatch,
) -> None:
    def fail_assert(*_args):
        raise RuntimeError("assertion exploded")

    monkeypatch.setattr("webarchiver.site_ai.template_tree.assert_extract", fail_assert)
    sample = {"url": "https://example.test/error", "html": "<main></main>"}

    assert observe_codec_round_trip_samples(_title_template(), [sample]) == [
        {
            "index": 0,
            "url": "https://example.test/error",
            "status": "error",
            "passed": False,
            "round_trip_equal": None,
            "drift": [],
            "drift_hint": "",
            "error": {
                "stage": "assert",
                "type": "RuntimeError",
                "message": "assertion exploded",
            },
        }
    ]
    with pytest.raises(RuntimeError, match="assertion exploded"):
        validate_codec_round_trip_samples(_title_template(), [sample], label="0.codec.html")


def test_validate_codec_round_trip_samples_preserves_empty_and_status_error_messages() -> None:
    with pytest.raises(SitePackageError) as empty:
        validate_codec_round_trip_samples(_title_template(), [" \n"], label="0.codec.html")
    assert str(empty.value) == "round-trip sample 0 for 0.codec.html is empty"

    with pytest.raises(SitePackageError) as drift:
        validate_codec_round_trip_samples(
            _title_template(),
            ["<main><h1>Hello</h1><p>extra</p></main>"],
            label="0.codec.html",
        )
    assert str(drift.value) == "codec round-trip sample 0 for 0.codec.html failed status drift"
