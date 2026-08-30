from __future__ import annotations

from copy import deepcopy
from dataclasses import fields, replace

import pytest

from site_package_sdk import (
    FeatureVector,
    LearningPrediction,
    ProcessUrlResult,
    RenderResult,
)

from aichiver.page_reward import PageRewardObservation, PageRewardSource
from aichiver.site_ai.extensions.discovery_feedback import DiscoveryFeedbackSummary
from aichiver.site_ai.extensions.fast_feedback import (
    MAX_FROZEN_CHILD_VALUES,
    FastFeedbackHistory,
    FastFeedbackSelectionBranch,
)
from aichiver.site_ai.extensions.discovery_feedback import SelectedDiscoveryFeedback
from aichiver.site_ai.runtime.ports import ProcessResultEnvelope
from aichiver.site_ai.runtime.private_result import (
    MAX_PRIVATE_DISCOVERY_ITEMS,
    MAX_PRIVATE_DISCOVERY_SUMMARIES,
    MAX_PRIVATE_PROCESS_RESULT_BYTES,
    PrivateProcessResult,
    PrivateResultCodecError,
    decode_private_process_result,
    encode_private_process_result,
)
from aichiver.site_ai.runtime.protocol.codec import encode_operation_result


def _prediction(lineage: str) -> LearningPrediction:
    return LearningPrediction(
        expected_value=0.75,
        model_confidence=0.65,
        trust=0.8,
        model_lineage=lineage,
        feature_schema_version=3,
        calibration_contract="unit-v1",
        served_update_counter=9,
    )


def _feedback(
    *,
    expansion: LearningPrediction | None = None,
) -> SelectedDiscoveryFeedback:
    return SelectedDiscoveryFeedback(
        url_id=17,
        submission_index=2,
        history=FastFeedbackHistory.NEW,
        selection_branch=FastFeedbackSelectionBranch.HISTORY,
        features=FeatureVector((1, 7, 19)),
        direct_prediction=_prediction("direct-v1"),
        expansion_prediction=(
            _prediction("expansion-v1") if expansion is None else expansion
        ),
        frozen_child_values=(0.75, 0.4),
        grounded_child_values=(),
        selected_frozen_index=0,
        selected_was_prediction_top1=True,
        top_dominance=0.7,
        reservation_token=23,
    )


def _public(
    result: ProcessUrlResult | None = None,
) -> dict[str, object]:
    return encode_operation_result(
        ProcessUrlResult.completed(page_reward=0.625)
        if result is None
        else result
    )


def _wire() -> dict[str, object]:
    return encode_private_process_result(
        _public(),
        known_commit=True,
        discoveries=(_feedback(),),
        summaries=(DiscoveryFeedbackSummary(2, 1, (0.8,), 0.9),),
        page_reward_observation=PageRewardObservation(
            0.625,
            1.0,
            PageRewardSource.HUMAN,
            authority_label_id=31,
        ),
    )


def test_private_process_result_round_trip_is_bounded_and_url_free() -> None:
    wire = _wire()
    decoded = decode_private_process_result(wire)

    assert isinstance(decoded, ProcessResultEnvelope)
    assert decoded.public_result == _public()
    assert decoded.known_commit is True
    assert decoded.discoveries == (_feedback(),)
    assert decoded.summaries == (
        DiscoveryFeedbackSummary(2, 1, (0.8,), 0.9),
    )
    assert decoded.summaries_complete is True
    assert decoded.page_reward_observation == PageRewardObservation(
        0.625,
        1.0,
        PageRewardSource.HUMAN,
        authority_label_id=31,
    )
    assert "private" not in decoded.public_result
    assert "discoveries" not in decoded.public_result
    assert "url" not in wire["discoveries"][0]  # type: ignore[index]
    assert {field.name for field in fields(ProcessUrlResult)} == {
        "outcome",
        "reason_code",
        "retry_after_seconds",
        "page_reward",
    }


def test_unavailable_expansion_prediction_round_trips_canonically() -> None:
    feedback = _feedback(expansion=LearningPrediction.unavailable())
    decoded = decode_private_process_result(
        encode_private_process_result(
            _public(),
            known_commit=True,
            discoveries=(feedback,),
        )
    )

    assert decoded.discoveries == (feedback,)


def test_exact_and_grounded_child_facts_round_trip_without_shape_loss() -> None:
    feedback = replace(
        _feedback(),
        frozen_child_values=(0.75, 0.8, 0.3),
        grounded_child_values=(0.8, 0.3),
        exact_after_selected=True,
        existing_exact_trust=0.7,
    )

    decoded = decode_private_process_result(
        encode_private_process_result(
            _public(),
            known_commit=True,
            discoveries=(feedback,),
        )
    )

    assert decoded.discoveries == (feedback,)


def test_page_model_reward_round_trips_with_exact_served_lineage() -> None:
    prediction = _prediction("page-v1")
    observation = PageRewardObservation.from_page_prediction(prediction)
    assert observation is not None

    decoded = decode_private_process_result(
        encode_private_process_result(
            _public(),
            known_commit=True,
            page_reward_observation=observation,
        )
    )

    assert decoded.page_reward_observation == observation


def test_root_outcome_must_match_public_result_and_private_facts() -> None:
    with pytest.raises(ValueError, match="root transaction outcome"):
        PrivateProcessResult(_public(), False)
    with pytest.raises(ValueError, match="root transaction outcome"):
        PrivateProcessResult(
            _public(ProcessUrlResult.deferred("later", retry_after_seconds=1)),
            True,
        )
    with pytest.raises(ValueError, match="cannot carry private facts"):
        PrivateProcessResult(
            _public(ProcessUrlResult.deferred("later", retry_after_seconds=1)),
            False,
            discoveries=(_feedback(),),
        )


def test_private_receipt_rejects_cross_operation_public_payload() -> None:
    render = encode_operation_result(RenderResult(b"body", "text/plain"))

    with pytest.raises(PrivateResultCodecError, match="process_url"):
        encode_private_process_result(render, known_commit=True)

    value = _wire()
    value["public_result"] = render
    with pytest.raises(PrivateResultCodecError, match="process_url"):
        decode_private_process_result(value)


@pytest.mark.parametrize(
    "mutate",
    (
        lambda value: value.update({"extra": None}),
        lambda value: value["discoveries"][0].update({"extra": None}),
        lambda value: value["discoveries"][0].update({"url_id": True}),
        lambda value: value["discoveries"][0].update(
            {"reservation_token": 0}
        ),
        lambda value: value["discoveries"][0]["direct_prediction"].update(
            {"expected_value": None}
        ),
        lambda value: value["summaries"][0].update(
            {"authoritative_child_count": 3}
        ),
        lambda value: value["page_reward_observation"].update(
            {"source": "page_model", "served_prediction": None}
        ),
        lambda value: value.update({"summaries_complete": 1}),
        lambda value: value["discoveries"][0].update(
            {"grounded_child_values": [0.2, 0.8]}
        ),
        lambda value: value["discoveries"][0].update(
            {"frozen_child_values": [0.74, 0.4]}
        ),
        lambda value: value["discoveries"][0].update(
            {
                "exact_after_selected": True,
                "existing_exact_trust": 0.7,
                "grounded_child_values": [],
            }
        ),
        lambda value: value["discoveries"][0].update(
            {
                "exact_after_selected": True,
                "existing_exact_trust": 0.7,
                "grounded_child_values": [0.5],
            }
        ),
        lambda value: value["discoveries"][0].update(
            {"exact_after_selected": True, "existing_exact_trust": None}
        ),
    ),
)
def test_private_codec_rejects_malformed_objects(mutate) -> None:
    value = deepcopy(_wire())
    mutate(value)

    with pytest.raises(PrivateResultCodecError):
        decode_private_process_result(value)


def test_private_codec_rejects_item_and_nested_collection_oversize() -> None:
    value = _wire()
    value["discoveries"] = [
        deepcopy(value["discoveries"][0])  # type: ignore[index]
        for _index in range(MAX_PRIVATE_DISCOVERY_ITEMS + 1)
    ]
    with pytest.raises(PrivateResultCodecError, match="item count"):
        decode_private_process_result(value)

    value = _wire()
    value["summaries"] = [
        deepcopy(value["summaries"][0])  # type: ignore[index]
        for _index in range(MAX_PRIVATE_DISCOVERY_SUMMARIES + 1)
    ]
    with pytest.raises(PrivateResultCodecError, match="summary count"):
        decode_private_process_result(value)

    value = _wire()
    value["discoveries"][0]["features"] = list(  # type: ignore[index]
        range(FeatureVector.MAX_INDICES + 1)
    )
    with pytest.raises(PrivateResultCodecError, match="features exceed"):
        decode_private_process_result(value)

    value = _wire()
    value["discoveries"][0]["frozen_child_values"] = [  # type: ignore[index]
        0.5
    ] * (MAX_FROZEN_CHILD_VALUES + 1)
    with pytest.raises(PrivateResultCodecError, match="frozen.*bound"):
        decode_private_process_result(value)


def test_private_codec_rejects_aggregate_wire_oversize_before_nested_decode() -> None:
    value = _wire()
    value["public_result"]["padding"] = "x" * (  # type: ignore[index]
        MAX_PRIVATE_PROCESS_RESULT_BYTES
    )

    with pytest.raises(PrivateResultCodecError, match="exceeds"):
        decode_private_process_result(value)


def test_private_decoder_requires_plain_json_objects() -> None:
    class _Mapping(dict):
        pass

    with pytest.raises(PrivateResultCodecError, match="exactly"):
        decode_private_process_result(_Mapping(_wire()))
