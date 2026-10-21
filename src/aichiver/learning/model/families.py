"""Explicit model-family instances; this module owns no mutable singleton."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
import math
import re
from threading import RLock
from typing import Iterable, Iterator
from uuid import uuid4

from aichiver.learning.model.calibration import (
    FORMAT_VERSION as CALIBRATION_FORMAT_VERSION,
    CalibrationTelemetry,
)
from aichiver.learning.model.ensemble import (
    DEFAULT_MEMBER_COUNT,
    DEFAULT_MAX_FEATURES,
    DEFAULT_MAX_FEATURE_BYTES,
    EnsemblePrediction,
    OnlineBootstrapEnsemble,
)
from aichiver.learning.model.ftrl import (
    DEFAULT_ALPHA, DEFAULT_BETA, DEFAULT_L1, DEFAULT_L2,
)
from aichiver.learning.model.schemas import (
    HTML_LINK_EXTRACTOR_SCHEMA,
    PAGE_EXTRACTOR_SCHEMA,
    ExtractorFeatureSchema,
)
from aichiver.fixed_point import clamp_unit_interval
from aichiver.learning.model.softmax import CLASS_NAMES, ClassProbabilities, validate_class_target


CALIBRATION_CONTRACT = f"calibration-telemetry-v{CALIBRATION_FORMAT_VERSION}"
_READINESS_SCALE = 32.0
_CALIBRATION_EVIDENCE_SCALE = 32.0
_MODEL_SCHEMA_CONTRACT_PROFILE = "aichiver-model-schema-contract"
_MODEL_SCHEMA_CONTRACT_VERSION = 5
_LINEAGE_TOKEN_RE = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")


class ModelFamilyName(str, Enum):
    PAGE_DIRECT = "page_direct"
    HTML_LINK_DIRECT = "html_link_direct"
    HTML_LINK_ONE_HOP_EXPANSION = "html_link_one_hop_expansion"
    HTML_LINK_DISCOVERY = "html_link_discovery"

    @property
    def class_count(self) -> int:
        return 3 if self in {self.PAGE_DIRECT, self.HTML_LINK_DIRECT} else 1

    @property
    def artifact_slug(self) -> str:
        return {
            ModelFamilyName.PAGE_DIRECT: "page-direct",
            ModelFamilyName.HTML_LINK_DIRECT: "link-direct",
            ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION: "link-one-hop",
            ModelFamilyName.HTML_LINK_DISCOVERY: "link-discovery",
        }[self]


MODEL_FAMILY_NAMES = tuple(ModelFamilyName)


def feature_schema_for_family(name: ModelFamilyName) -> ExtractorFeatureSchema:
    if name is ModelFamilyName.PAGE_DIRECT:
        return PAGE_EXTRACTOR_SCHEMA
    return HTML_LINK_EXTRACTOR_SCHEMA


def model_schema_contract() -> dict[str, object]:
    """Return the canonical model/extractor contract used by all families."""

    families: list[dict[str, object]] = []
    for name in MODEL_FAMILY_NAMES:
        schema = feature_schema_for_family(name)
        families.append(
            {
                "family": name.value,
                "feature_schema": schema.payload(),
                "output_classes": list(CLASS_NAMES) if name.class_count == 3 else None,
            }
        )
    return {
        "profile": _MODEL_SCHEMA_CONTRACT_PROFILE,
        "version": _MODEL_SCHEMA_CONTRACT_VERSION,
        "families": families,
    }


@dataclass(frozen=True, slots=True)
class ServedPrediction:
    family: ModelFamilyName
    mean_expected_value: float
    model_confidence: float
    lineage: str
    feature_schema_version: int
    calibration_contract: str
    served_update_counter: int
    class_probabilities: ClassProbabilities | None = field(default=None, kw_only=True)


@dataclass(frozen=True, slots=True)
class FamilyPrediction(ServedPrediction):
    member_disagreement: float
    evidence_count: int
    trust: float


@dataclass(slots=True)
class ModelFamily:
    """One independently resettable model head and its ensemble calibration."""

    name: ModelFamilyName
    ensemble: OnlineBootstrapEnsemble
    calibration: CalibrationTelemetry
    lineage: str
    _lock: RLock = field(default_factory=RLock, init=False, repr=False)

    def __post_init__(self) -> None:
        # A checkpoint must belong to this family's schema and lineage.
        expected_schema = feature_schema_for_family(self.name)
        if self.ensemble.feature_schema != expected_schema:
            raise ValueError("ensemble feature schema does not match model family")
        expected_classes = self.name.class_count
        if self.ensemble.class_count != expected_classes:
            raise ValueError("ensemble class count does not match model family")
        _require_lineage(
            self.lineage,
            name=self.name,
            feature_schema=expected_schema,
        )
        if self.calibration.report()["total_updates"] != self.ensemble.sample_count:
            raise ValueError("calibration updates must equal family samples")

    @property
    def update_counter(self) -> int:
        with self._lock:
            return self.ensemble.sample_count

    def predict(self, x: Iterable[int]) -> FamilyPrediction:
        features = tuple(x)
        with self._lock:
            prediction = self.ensemble.predict(features)
            return self._family_prediction(
                prediction, readiness=_default_global_readiness(self.calibration.independent_updates),
            )

    def update(
        self,
        x: Iterable[int],
        reward: float | ClassProbabilities,
        *,
        sample_weight: float = 1.0,
        served_prediction: ServedPrediction | None = None,
        independent_label: bool = True,
    ) -> None:
        features = tuple(x)
        with self._lock:
            if served_prediction is not None:
                self._require_compatible_prediction(served_prediction)
            self.ensemble.update(
                features,
                reward,
                sample_weight=sample_weight,
                independent_label=independent_label,
            )
            if sample_weight == 0.0:
                return
            self.calibration.observe_update(
                expected_reward=(
                    None
                    if served_prediction is None
                    else served_prediction.mean_expected_value
                ),
                confidence=(
                    None
                    if served_prediction is None
                    else served_prediction.model_confidence
                ),
                reward=reward[0] + reward[1] if self.ensemble.class_count == 3 else reward,
                model_update_count=self.ensemble.sample_count,
                independent_label=independent_label,
                class_probabilities=None if served_prediction is None else served_prediction.class_probabilities,
                class_target=reward if self.ensemble.class_count == 3 else None,
            )

    def discard_features(self, indices: Iterable[int]) -> None:
        with self._lock:
            self.ensemble.discard_features(indices)

    @contextmanager
    def serialization_guard(self) -> Iterator[None]:
        """Freeze prediction/update while a family checkpoint is serialized."""

        with self._lock:
            yield

    def _family_prediction(
        self,
        prediction: EnsemblePrediction,
        *,
        readiness: float,
    ) -> FamilyPrediction:
        return FamilyPrediction(
            family=self.name,
            mean_expected_value=prediction.mean_expected_value,
            member_disagreement=prediction.member_disagreement,
            evidence_count=prediction.evidence_count,
            model_confidence=prediction.mean_confidence,
            trust=model_trust(
                readiness,
                prediction.feature_support,
                _calibration_reliability(self.calibration),
                prediction.ensemble_agreement,
            ),
            lineage=self.lineage,
            feature_schema_version=self.ensemble.feature_schema.version,
            calibration_contract=CALIBRATION_CONTRACT,
            served_update_counter=self.ensemble.sample_count,
            class_probabilities=prediction.class_probabilities,
        )

    def _require_compatible_prediction(self, prediction: ServedPrediction) -> None:
        if (
            prediction.family is not self.name
            or prediction.lineage != self.lineage
            or prediction.feature_schema_version
            != self.ensemble.feature_schema.version
            or prediction.calibration_contract != CALIBRATION_CONTRACT
        ):
            raise ValueError("served prediction is incompatible with this family")
        if prediction.class_probabilities is not None:
            validate_class_target(prediction.class_probabilities)


@dataclass(slots=True)
class ModelFamilies:
    """The independent model heads owned later by one coordinator runtime."""

    page_direct: ModelFamily
    html_link_direct: ModelFamily
    html_link_one_hop_expansion: ModelFamily
    html_link_discovery: ModelFamily

    @classmethod
    def fresh(cls, *, member_count: int = DEFAULT_MEMBER_COUNT) -> ModelFamilies:
        return cls(
            **{
                name.value: create_model_family(name, member_count=member_count)
                for name in MODEL_FAMILY_NAMES
            }
        )

    def get(self, name: ModelFamilyName) -> ModelFamily:
        return getattr(self, name.value)

    def all(self) -> tuple[ModelFamily, ...]:
        return tuple(self.get(name) for name in MODEL_FAMILY_NAMES)

    def discard_features(self, indices: Iterable[int]) -> None:
        indices = tuple(indices)
        for family in self.all():
            family.discard_features(indices)


def create_model_family(
    name: ModelFamilyName,
    *,
    member_count: int = DEFAULT_MEMBER_COUNT,
    lineage_token: str | None = None,
    bootstrap_phase: int | None = None,
    alpha: float = DEFAULT_ALPHA,
    beta: float = DEFAULT_BETA,
    l1: float = DEFAULT_L1,
    l2: float = DEFAULT_L2,
    max_features: int = DEFAULT_MAX_FEATURES,
    max_feature_bytes: int = DEFAULT_MAX_FEATURE_BYTES,
) -> ModelFamily:
    feature_schema = feature_schema_for_family(name)
    return ModelFamily(
        name=name,
        ensemble=OnlineBootstrapEnsemble.create(
            feature_schema=feature_schema,
            bootstrap_phase=(
                default_bootstrap_phase(name)
                if bootstrap_phase is None
                else bootstrap_phase
            ),
            member_count=member_count,
            alpha=alpha,
            beta=beta,
            l1=l1,
            l2=l2,
            class_count=name.class_count,
            max_features=max_features,
            max_feature_bytes=max_feature_bytes,
        ),
        calibration=CalibrationTelemetry(),
        lineage=_model_lineage(
            name,
            feature_schema=feature_schema,
            lineage_token=(uuid4().hex if lineage_token is None else lineage_token),
        ),
    )


def default_bootstrap_phase(name: ModelFamilyName) -> int:
    return MODEL_FAMILY_NAMES.index(name)


def model_trust(global_readiness: float, feature_support: float, calibration: float, agreement: float) -> float:
    """Multiply independent readiness, support, calibration, and agreement."""

    return clamp_unit_interval(
        math.prod(map(clamp_unit_interval, (global_readiness, feature_support, calibration, agreement)))
    )


def _default_global_readiness(sample_count: int) -> float:
    return 1.0 - math.exp(-sample_count / _READINESS_SCALE)


def _calibration_reliability(telemetry: CalibrationTelemetry) -> float:
    count, error = telemetry.direction_calibration()
    if count == 0:
        return 0.0
    evidence = 1.0 - math.exp(-count / _CALIBRATION_EVIDENCE_SCALE)
    return clamp_unit_interval(evidence * (1.0 - error))


def _model_lineage(
    name: ModelFamilyName,
    *,
    feature_schema: ExtractorFeatureSchema,
    lineage_token: str,
) -> str:
    return (
        f"{name.artifact_slug}:{feature_schema.contract}:v{feature_schema.version}:"
        f"{lineage_token}"
    )


def _require_lineage(
    value: object,
    *,
    name: ModelFamilyName,
    feature_schema: ExtractorFeatureSchema,
) -> str:
    prefix = (
        f"{name.artifact_slug}:{feature_schema.contract}:v{feature_schema.version}:"
    )
    if not isinstance(value, str) or not value.startswith(prefix):
        raise ValueError("lineage does not match family feature schema")
    token = value[len(prefix) :]
    if _LINEAGE_TOKEN_RE.fullmatch(token) is None or len(value.encode("ascii")) > 128:
        raise ValueError("lineage has an invalid identity token")
    return value


__all__ = [
    "CALIBRATION_CONTRACT",
    "MODEL_FAMILY_NAMES",
    "FamilyPrediction",
    "ServedPrediction",
    "ModelFamilies",
    "ModelFamily",
    "ModelFamilyName",
    "create_model_family",
    "default_bootstrap_phase",
    "feature_schema_for_family",
    "model_schema_contract",
]
