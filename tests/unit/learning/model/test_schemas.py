from __future__ import annotations

import json

import pytest

from aichiver.learning.model.schemas import (
    HTML_LINK_EXTRACTOR_SCHEMA,
    PAGE_EXTRACTOR_SCHEMA,
    ExtractorFeatureSchema,
)


def _json_round_trip(schema: ExtractorFeatureSchema) -> dict[str, object]:
    """Reproduce the serialization the three model modules used to duplicate."""

    return json.loads(
        json.dumps(
            {
                "contract": schema.contract,
                "version": schema.version,
                "storage_code": schema.storage_code,
                "feature_index_limit": schema.feature_index_limit,
                "support_channels": [
                    {"name": name, "code": code}
                    for name, code in schema.support_channels
                ],
                "extractor": dict(schema.extractor_payload),
            },
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    )


def _schema(extractor: dict[str, object]) -> ExtractorFeatureSchema:
    payload = {"version": 3, "feature_index_limit": 64, **extractor}
    return ExtractorFeatureSchema(
        contract="probe-features",
        version=3,
        storage_code=7,
        feature_index_limit=64,
        support_channels=(("first", 0), ("second", 1)),
        extractor_payload=payload,
    )


@pytest.mark.parametrize(
    "schema",
    [
        PAGE_EXTRACTOR_SCHEMA,
        HTML_LINK_EXTRACTOR_SCHEMA,
        _schema({}),
        _schema({"nested": {"z": 1, "a": {"b": [1, 2, 3]}}}),
        _schema({"tuples": ((1, 2), ("a", "b"))}),
        _schema({"scalars": {"i": 5, "f": 1.5, "t": True, "f2": False, "n": None}}),
        _schema({"unicode": "café — 中文", "empty": {}, "gap": []}),
        _schema({"extremes": [-0.0, 1e308, -(2**70), 2**70]}),
    ],
)
def test_payload_matches_the_previous_json_round_trip(
    schema: ExtractorFeatureSchema,
) -> None:
    payload = schema.payload()

    assert payload == _json_round_trip(schema)


def test_payload_projection_widens_tuples_and_keeps_bool_distinct_from_int() -> None:
    payload = _schema({"tuples": ((1, 2),), "flags": [True, 1, False, 0]}).payload()
    extractor = payload["extractor"]

    assert isinstance(extractor, dict)
    assert extractor["tuples"] == [[1, 2]]
    assert isinstance(extractor["tuples"], list)
    assert [type(item) for item in extractor["flags"]] == [bool, int, bool, int]


def test_payload_is_stable_and_detached_from_the_schema() -> None:
    first = PAGE_EXTRACTOR_SCHEMA.payload()
    second = PAGE_EXTRACTOR_SCHEMA.payload()

    assert first == second
    first["contract"] = "mutated"
    assert PAGE_EXTRACTOR_SCHEMA.payload() == second


def test_production_schemas_stay_distinguishable_by_payload() -> None:
    assert PAGE_EXTRACTOR_SCHEMA.payload() != HTML_LINK_EXTRACTOR_SCHEMA.payload()
