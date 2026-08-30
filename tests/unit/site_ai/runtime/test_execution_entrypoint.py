from __future__ import annotations

from dataclasses import replace

from site_package_sdk import FeatureVector, LearningPrediction, ProcessUrlResult

from aichiver.page_reward import PageRewardObservation
from aichiver.site_ai.extensions.discovery_feedback import (
    DiscoveryFeedbackSummary,
    SelectedDiscoveryFeedback,
)
from aichiver.site_ai.extensions.fast_feedback import (
    FastFeedbackHistory,
    FastFeedbackSelectionBranch,
)
from aichiver.site_ai.runtime.execution_entrypoint import _encode_process_receipt
from aichiver.site_ai.runtime.private_result import decode_private_process_result
from aichiver.site_ai.runtime.protocol.codec import encode_operation_result


def _prediction(lineage: str, value: float = 0.4) -> LearningPrediction:
    return LearningPrediction(
        expected_value=value,
        model_confidence=0.55,
        trust=0.6,
        model_lineage=lineage,
        feature_schema_version=3,
        calibration_contract="unit-v1",
        served_update_counter=7,
    )


def _feedback() -> SelectedDiscoveryFeedback:
    return SelectedDiscoveryFeedback(
        url_id=17,
        submission_index=0,
        history=FastFeedbackHistory.NEW,
        selection_branch=FastFeedbackSelectionBranch.HISTORY,
        features=FeatureVector((1, 9)),
        direct_prediction=_prediction("direct-v1"),
        expansion_prediction=LearningPrediction.unavailable(),
        frozen_child_values=(0.4,),
        grounded_child_values=(),
        selected_frozen_index=0,
        selected_was_prediction_top1=True,
        top_dominance=1.0,
        reservation_token=41,
    )


class _PrivateFacts:
    def __init__(self) -> None:
        first = _feedback()
        self.feedbacks = (first, replace(first, url_id=18, reservation_token=42))
        self.summaries = (
            DiscoveryFeedbackSummary(0, 0, (), 1.0),
            DiscoveryFeedbackSummary(2, 1, (0.8,), 0.9),
        )
        self.discovery_summaries_complete = False
        self.page_observation = PageRewardObservation.from_page_prediction(
            _prediction("page-v1")
        )
        self.calls: list[str] = []
        self.public_rewards: list[float | None] = []

    def take_selected_feedbacks(self) -> tuple[SelectedDiscoveryFeedback, ...]:
        self.calls.append("feedbacks")
        value, self.feedbacks = self.feedbacks, ()
        return value

    def take_discovery_summaries(self) -> tuple[DiscoveryFeedbackSummary, ...]:
        self.calls.append("summaries")
        value, self.summaries = self.summaries, ()
        return value

    def take_page_reward_observation(
        self,
        *,
        public_page_reward: float | None,
    ) -> PageRewardObservation | None:
        self.calls.append("page")
        self.public_rewards.append(public_page_reward)
        value, self.page_observation = self.page_observation, None
        return value


def test_process_receipt_drains_every_committed_private_fact_once() -> None:
    result = ProcessUrlResult.completed(page_reward=0.99)
    public = encode_operation_result(result)
    facts = _PrivateFacts()

    receipt = decode_private_process_result(
        _encode_process_receipt(public, result, facts)
    )

    assert receipt.known_commit is True
    assert len(receipt.discoveries) == 2
    assert [item.reservation_token for item in receipt.discoveries] == [41, 42]
    assert receipt.summaries == (
        DiscoveryFeedbackSummary(0, 0, (), 1.0),
        DiscoveryFeedbackSummary(2, 1, (0.8,), 0.9),
    )
    assert receipt.summaries_complete is False
    expected_page = PageRewardObservation.from_page_prediction(
        _prediction("page-v1")
    )
    assert receipt.page_reward_observation == expected_page
    assert receipt.page_reward_observation.value == 0.4
    assert facts.public_rewards == [0.99]
    assert facts.calls == ["feedbacks", "summaries", "page"]
    assert facts.feedbacks == ()
    assert facts.summaries == ()
    assert facts.page_observation is None


def test_known_rollback_drains_but_never_publishes_private_facts() -> None:
    result = ProcessUrlResult.deferred("later", retry_after_seconds=30)
    public = encode_operation_result(result)
    facts = _PrivateFacts()

    receipt = decode_private_process_result(
        _encode_process_receipt(public, result, facts)
    )

    assert receipt.known_commit is False
    assert receipt.discoveries == ()
    assert receipt.summaries == ()
    assert receipt.summaries_complete is True
    assert receipt.page_reward_observation is None
    assert facts.calls == ["feedbacks", "summaries", "page"]
    assert facts.feedbacks == ()
    assert facts.summaries == ()
    assert facts.page_observation is None


def test_skipped_result_drains_but_discards_staged_page_observation() -> None:
    result = ProcessUrlResult.skipped("not_html")
    public = encode_operation_result(result)
    facts = _PrivateFacts()

    receipt = decode_private_process_result(
        _encode_process_receipt(public, result, facts)
    )

    assert receipt.known_commit is True
    assert len(receipt.discoveries) == 2
    assert len(receipt.summaries) == 2
    assert receipt.summaries_complete is False
    assert receipt.page_reward_observation is None
    assert facts.calls == ["feedbacks", "summaries", "page"]
    assert facts.page_observation is None
