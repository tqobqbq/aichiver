"""Strict host-private process result carried across the worker boundary.

The public package result remains the only SDK-visible result.  This envelope
adds URL-free, bounded coordinator facts. ``TrustedPackageWorker`` decodes it,
and the application layer unwraps it only through a neutral receipt protocol.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json

from site_package_sdk import FeatureVector, LearningPrediction, ProcessUrlResult

from aichiver.fixed_point import require_unit_interval
from aichiver.page_reward import PageRewardObservation, PageRewardSource
from aichiver.site_ai.extensions.discovery_feedback import (
    MAX_DISCOVERY_AUTHORITATIVE_VALUES,
    MAX_DISCOVERY_ELIGIBLE_CHILDREN,
    MAX_DISCOVERY_FEEDBACK_SUMMARIES,
    MAX_SELECTED_DISCOVERY_FEEDBACKS,
    DiscoveryFeedbackSummary,
    SelectedDiscoveryFeedback,
)
from aichiver.site_ai.extensions.fast_feedback import (
    MAX_FROZEN_CHILD_VALUES,
    FastFeedbackHistory,
    FastFeedbackSelectionBranch,
)
from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_result,
    encode_operation_result,
)
from aichiver.site_ai.runtime.protocol.contracts import OperationKind


PRIVATE_PROCESS_RESULT_VERSION = 1
MAX_PRIVATE_DISCOVERY_ITEMS = MAX_SELECTED_DISCOVERY_FEEDBACKS
MAX_PRIVATE_DISCOVERY_SUMMARIES = MAX_DISCOVERY_FEEDBACK_SUMMARIES
MAX_PRIVATE_PROCESS_RESULT_BYTES = 4 * 1024 * 1024
_ROOT_FIELDS = frozenset(
    {
        "version",
        "public_result",
        "known_commit",
        "discoveries",
        "summaries",
        "summaries_complete",
        "page_reward_observation",
    }
)
_DISCOVERY_FIELDS = frozenset(
    {
        "url_id",
        "submission_index",
        "history",
        "selection_branch",
        "features",
        "direct_prediction",
        "expansion_prediction",
        "frozen_child_values",
        "grounded_child_values",
        "selected_frozen_index",
        "selected_was_prediction_top1",
        "top_dominance",
        "exact_after_selected",
        "existing_exact_trust",
        "reservation_token",
    }
)
_SUMMARY_FIELDS = frozenset(
    {
        "eligible_child_count",
        "authoritative_child_count",
        "authoritative_child_values",
        "label_trust",
    }
)
_PAGE_REWARD_FIELDS = frozenset(
    {
        "value",
        "trust",
        "source",
        "served_prediction",
        "authority_label_id",
    }
)
_PREDICTION_FIELDS = frozenset(
    {
        "expected_value",
        "model_confidence",
        "trust",
        "model_lineage",
        "feature_schema_version",
        "calibration_contract",
        "served_update_counter",
    }
)


class PrivateResultCodecError(ValueError):
    """The host-private result is malformed or outside a hard bound."""


@dataclass(frozen=True, slots=True)
class PrivateProcessResult:
    public_result: dict[str, object]
    known_commit: bool
    discoveries: tuple[SelectedDiscoveryFeedback, ...] = ()
    summaries: tuple[DiscoveryFeedbackSummary, ...] = ()
    summaries_complete: bool = True
    page_reward_observation: PageRewardObservation | None = None

    def __post_init__(self) -> None:
        if type(self.public_result) is not dict:
            raise TypeError("public_result must be a plain dictionary")
        public = _decode_public_process_result(self.public_result)
        object.__setattr__(self, "public_result", encode_operation_result(public))
        if type(self.known_commit) is not bool:
            raise TypeError("known_commit must be a boolean")
        if self.known_commit != (public.outcome != "deferred"):
            raise ValueError(
                "known_commit must match the public root transaction outcome"
            )
        if type(self.discoveries) is not tuple:
            raise TypeError("discoveries must be a tuple")
        if len(self.discoveries) > MAX_PRIVATE_DISCOVERY_ITEMS:
            raise ValueError("private discovery item count exceeds its bound")
        if any(
            type(item) is not SelectedDiscoveryFeedback
            for item in self.discoveries
        ):
            raise TypeError(
                "discoveries must contain SelectedDiscoveryFeedback values"
            )
        if type(self.summaries) is not tuple:
            raise TypeError("summaries must be a tuple")
        if len(self.summaries) > MAX_PRIVATE_DISCOVERY_SUMMARIES:
            raise ValueError("private discovery summary count exceeds its bound")
        if any(type(item) is not DiscoveryFeedbackSummary for item in self.summaries):
            raise TypeError("summaries must contain DiscoveryFeedbackSummary values")
        if type(self.summaries_complete) is not bool:
            raise TypeError("summaries_complete must be a boolean")
        observation = self.page_reward_observation
        if observation is not None and type(observation) is not PageRewardObservation:
            raise TypeError(
                "page_reward_observation must be PageRewardObservation or None"
            )
        if observation is not None and public.outcome != "completed":
            raise ValueError(
                "only a completed process result may carry a page reward observation"
            )
        if not self.known_commit and (
            self.discoveries
            or self.summaries
            or not self.summaries_complete
            or observation is not None
        ):
            raise ValueError("a rolled-back process result cannot carry private facts")


def encode_private_process_result(
    public_result: dict[str, object],
    *,
    known_commit: bool,
    discoveries: tuple[SelectedDiscoveryFeedback, ...] = (),
    summaries: tuple[DiscoveryFeedbackSummary, ...] = (),
    summaries_complete: bool = True,
    page_reward_observation: PageRewardObservation | None = None,
) -> dict[str, object]:
    value = PrivateProcessResult(
        public_result,
        known_commit,
        discoveries,
        summaries,
        summaries_complete,
        page_reward_observation,
    )
    encoded = {
        "version": PRIVATE_PROCESS_RESULT_VERSION,
        "public_result": value.public_result,
        "known_commit": value.known_commit,
        "discoveries": [_encode_discovery(item) for item in value.discoveries],
        "summaries": [_encode_summary(item) for item in value.summaries],
        "summaries_complete": value.summaries_complete,
        "page_reward_observation": _encode_page_reward(
            value.page_reward_observation
        ),
    }
    _require_wire_size(encoded)
    return encoded


def decode_private_process_result(value: object) -> PrivateProcessResult:
    root = _exact_mapping(value, _ROOT_FIELDS, "private process result")
    _require_wire_size(root)
    if root["version"] != PRIVATE_PROCESS_RESULT_VERSION or type(
        root["version"]
    ) is not int:
        raise PrivateResultCodecError("private process result version must be 1")
    public = root["public_result"]
    if type(public) is not dict:
        raise PrivateResultCodecError("public_result must be a plain object")
    known_commit = root["known_commit"]
    if type(known_commit) is not bool:
        raise PrivateResultCodecError("known_commit must be a boolean")
    raw_discoveries = root["discoveries"]
    if type(raw_discoveries) is not list:
        raise PrivateResultCodecError("discoveries must be an array")
    if len(raw_discoveries) > MAX_PRIVATE_DISCOVERY_ITEMS:
        raise PrivateResultCodecError(
            "private discovery item count exceeds its bound"
        )
    raw_summaries = root["summaries"]
    if type(raw_summaries) is not list:
        raise PrivateResultCodecError("summaries must be an array")
    if len(raw_summaries) > MAX_PRIVATE_DISCOVERY_SUMMARIES:
        raise PrivateResultCodecError(
            "private discovery summary count exceeds its bound"
        )
    summaries_complete = root["summaries_complete"]
    if type(summaries_complete) is not bool:
        raise PrivateResultCodecError("summaries_complete must be a boolean")
    try:
        discoveries = tuple(_decode_discovery(item) for item in raw_discoveries)
        summaries = tuple(_decode_summary(item) for item in raw_summaries)
        return PrivateProcessResult(
            public,
            known_commit,
            discoveries,
            summaries,
            summaries_complete,
            _decode_page_reward(root["page_reward_observation"]),
        )
    except (TypeError, ValueError, OverflowError) as exc:
        if isinstance(exc, PrivateResultCodecError):
            raise
        raise PrivateResultCodecError(str(exc)) from exc


def _encode_discovery(item: SelectedDiscoveryFeedback) -> dict[str, object]:
    return {
        "url_id": item.url_id,
        "submission_index": item.submission_index,
        "history": item.history.value,
        "selection_branch": item.selection_branch.value,
        "features": list(item.features.indices),
        "direct_prediction": _encode_prediction(item.direct_prediction),
        "expansion_prediction": _encode_prediction(item.expansion_prediction),
        "frozen_child_values": list(item.frozen_child_values),
        "grounded_child_values": list(item.grounded_child_values),
        "selected_frozen_index": item.selected_frozen_index,
        "selected_was_prediction_top1": item.selected_was_prediction_top1,
        "top_dominance": float(item.top_dominance),
        "exact_after_selected": item.exact_after_selected,
        "existing_exact_trust": item.existing_exact_trust,
        "reservation_token": item.reservation_token,
    }


def _decode_discovery(value: object) -> SelectedDiscoveryFeedback:
    item = _exact_mapping(value, _DISCOVERY_FIELDS, "private discovery item")
    features = item["features"]
    if type(features) is not list:
        raise PrivateResultCodecError("private discovery features must be an array")
    if len(features) > FeatureVector.MAX_INDICES:
        raise PrivateResultCodecError("private discovery features exceed their bound")
    frozen = item["frozen_child_values"]
    if type(frozen) is not list:
        raise PrivateResultCodecError("frozen_child_values must be an array")
    if not 1 <= len(frozen) <= MAX_FROZEN_CHILD_VALUES:
        raise PrivateResultCodecError("frozen_child_values exceed their bound")
    grounded = item["grounded_child_values"]
    if type(grounded) is not list:
        raise PrivateResultCodecError("grounded_child_values must be an array")
    if len(grounded) > MAX_FROZEN_CHILD_VALUES:
        raise PrivateResultCodecError("grounded_child_values exceed their bound")
    return SelectedDiscoveryFeedback(
        url_id=_integer(item["url_id"], "url_id", minimum=1, maximum=2**31 - 1),
        submission_index=_integer(
            item["submission_index"],
            "submission_index",
            minimum=0,
            maximum=MAX_DISCOVERY_ELIGIBLE_CHILDREN - 1,
        ),
        history=_enum(
            FastFeedbackHistory,
            item["history"],
            "history",
        ),
        selection_branch=_enum(
            FastFeedbackSelectionBranch,
            item["selection_branch"],
            "selection_branch",
        ),
        features=FeatureVector(
            tuple(
                _integer(
                    index,
                    "feature index",
                    minimum=0,
                    maximum=FeatureVector.DIMENSION - 1,
                )
                for index in features
            )
        ),
        direct_prediction=_decode_prediction(item["direct_prediction"]),
        expansion_prediction=_decode_prediction(item["expansion_prediction"]),
        frozen_child_values=tuple(
            _unit(number, "frozen direct prediction") for number in frozen
        ),
        grounded_child_values=tuple(
            _unit(number, "grounded child value") for number in grounded
        ),
        selected_frozen_index=_integer(
            item["selected_frozen_index"],
            "selected_frozen_index",
            minimum=0,
            maximum=len(frozen) - 1,
        ),
        selected_was_prediction_top1=_boolean(
            item["selected_was_prediction_top1"],
            "selected_was_prediction_top1",
        ),
        top_dominance=_unit(item["top_dominance"], "top_dominance"),
        exact_after_selected=_boolean(
            item["exact_after_selected"],
            "exact_after_selected",
        ),
        existing_exact_trust=_optional_unit(
            item["existing_exact_trust"],
            "existing_exact_trust",
        ),
        reservation_token=_optional_integer(
            item["reservation_token"],
            "reservation_token",
            minimum=1,
            maximum=2**63 - 1,
        ),
    )


def _encode_summary(item: DiscoveryFeedbackSummary) -> dict[str, object]:
    return {
        "eligible_child_count": item.eligible_child_count,
        "authoritative_child_count": item.authoritative_child_count,
        "authoritative_child_values": list(item.authoritative_child_values),
        "label_trust": item.label_trust,
    }


def _decode_summary(value: object) -> DiscoveryFeedbackSummary:
    item = _exact_mapping(value, _SUMMARY_FIELDS, "private discovery summary")
    raw_values = item["authoritative_child_values"]
    if type(raw_values) is not list:
        raise PrivateResultCodecError(
            "authoritative_child_values must be an array"
        )
    if len(raw_values) > MAX_DISCOVERY_AUTHORITATIVE_VALUES:
        raise PrivateResultCodecError(
            "authoritative_child_values exceed their bound"
        )
    return DiscoveryFeedbackSummary(
        eligible_child_count=_integer(
            item["eligible_child_count"],
            "eligible_child_count",
            minimum=0,
            maximum=MAX_DISCOVERY_ELIGIBLE_CHILDREN,
        ),
        authoritative_child_count=_integer(
            item["authoritative_child_count"],
            "authoritative_child_count",
            minimum=0,
            maximum=MAX_DISCOVERY_ELIGIBLE_CHILDREN,
        ),
        authoritative_child_values=tuple(
            _unit(number, "authoritative child value") for number in raw_values
        ),
        label_trust=_unit(item["label_trust"], "summary label_trust"),
    )


def _encode_page_reward(
    value: PageRewardObservation | None,
) -> dict[str, object] | None:
    if value is None:
        return None
    return {
        "value": value.value,
        "trust": value.trust,
        "source": value.source.value,
        "served_prediction": (
            None
            if value.served_prediction is None
            else _encode_prediction(value.served_prediction)
        ),
        "authority_label_id": value.authority_label_id,
    }


def _decode_page_reward(value: object) -> PageRewardObservation | None:
    if value is None:
        return None
    item = _exact_mapping(
        value,
        _PAGE_REWARD_FIELDS,
        "private page reward observation",
    )
    raw_prediction = item["served_prediction"]
    prediction = (
        None if raw_prediction is None else _decode_prediction(raw_prediction)
    )
    return PageRewardObservation(
        value=_unit(item["value"], "page reward value"),
        trust=_unit(item["trust"], "page reward trust"),
        source=_enum(PageRewardSource, item["source"], "page reward source"),
        served_prediction=prediction,
        authority_label_id=_optional_integer(
            item["authority_label_id"],
            "authority_label_id",
            minimum=1,
            maximum=2**31 - 1,
        ),
    )


def _encode_prediction(value: LearningPrediction) -> dict[str, object]:
    return {
        "expected_value": value.expected_value,
        "model_confidence": value.model_confidence,
        "trust": value.trust,
        "model_lineage": value.model_lineage,
        "feature_schema_version": value.feature_schema_version,
        "calibration_contract": value.calibration_contract,
        "served_update_counter": value.served_update_counter,
    }


def _decode_prediction(value: object) -> LearningPrediction:
    item = _exact_mapping(value, _PREDICTION_FIELDS, "private prediction")
    try:
        return LearningPrediction(
            expected_value=item["expected_value"],  # type: ignore[arg-type]
            model_confidence=item["model_confidence"],  # type: ignore[arg-type]
            trust=item["trust"],  # type: ignore[arg-type]
            model_lineage=item["model_lineage"],  # type: ignore[arg-type]
            feature_schema_version=item[  # type: ignore[arg-type]
                "feature_schema_version"
            ],
            calibration_contract=item["calibration_contract"],  # type: ignore[arg-type]
            served_update_counter=item[  # type: ignore[arg-type]
                "served_update_counter"
            ],
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise PrivateResultCodecError("private prediction is invalid") from exc


def _exact_mapping(
    value: object,
    fields: frozenset[str],
    label: str,
) -> Mapping[str, object]:
    if type(value) is not dict or set(value) != fields:
        raise PrivateResultCodecError(
            f"{label} must contain exactly {sorted(fields)!r}"
        )
    return value


def _decode_public_process_result(value: object) -> ProcessUrlResult:
    try:
        result = decode_operation_result(
            value,
            expected_operation=OperationKind.PROCESS_URL,
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise PrivateResultCodecError(
            "public_result must be a strict process_url operation result"
        ) from exc
    if type(result) is not ProcessUrlResult:
        raise PrivateResultCodecError("public_result is not a process URL result")
    return result


def _integer(
    value: object,
    label: str,
    *,
    minimum: int,
    maximum: int,
) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise PrivateResultCodecError(
            f"{label} must be an integer in [{minimum}, {maximum}]"
        )
    return value


def _optional_integer(
    value: object,
    label: str,
    *,
    minimum: int,
    maximum: int,
) -> int | None:
    return None if value is None else _integer(
        value,
        label,
        minimum=minimum,
        maximum=maximum,
    )


def _boolean(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise PrivateResultCodecError(f"{label} must be a boolean")
    return value


def _unit(value: object, label: str) -> float:
    try:
        return require_unit_interval(value, label=label)
    except (TypeError, ValueError) as exc:
        raise PrivateResultCodecError(str(exc)) from exc


def _optional_unit(value: object, label: str) -> float | None:
    return None if value is None else _unit(value, label)


def _enum(enum_type, value: object, label: str):
    if type(value) is not str:
        raise PrivateResultCodecError(f"{label} must be text")
    try:
        return enum_type(value)
    except ValueError as exc:
        raise PrivateResultCodecError(f"unsupported {label}") from exc


def _require_wire_size(value: object) -> None:
    try:
        payload = json.dumps(
            value,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("ascii")
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise PrivateResultCodecError(
            "private process result must be strict JSON"
        ) from exc
    if len(payload) > MAX_PRIVATE_PROCESS_RESULT_BYTES:
        raise PrivateResultCodecError(
            "private process result exceeds "
            f"{MAX_PRIVATE_PROCESS_RESULT_BYTES} bytes"
        )


__all__ = [
    "MAX_PRIVATE_DISCOVERY_ITEMS",
    "MAX_PRIVATE_DISCOVERY_SUMMARIES",
    "MAX_PRIVATE_PROCESS_RESULT_BYTES",
    "PRIVATE_PROCESS_RESULT_VERSION",
    "PrivateProcessResult",
    "PrivateResultCodecError",
    "decode_private_process_result",
    "encode_private_process_result",
]
