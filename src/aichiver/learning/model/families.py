"""Explicit model-family instances; this module owns no mutable singleton."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
import hashlib
import json
import math
from threading import RLock
from typing import Iterable, Iterator
from uuid import uuid4

from aichiver.learning.model.calibration import (
    FORMAT_VERSION as CALIBRATION_FORMAT_VERSION,
    CalibrationTelemetry,
)
from aichiver.learning.model.ensemble import (
    DEFAULT_MEMBER_COUNT,
    EnsemblePrediction,
    OnlineBootstrapEnsemble,
)
from aichiver.learning.model.ftrl import (
    FTRL_STATE_FORMAT_VERSION,
    validate_sample_weight,
)
from aichiver.learning.model.schemas import (
    HTML_LINK_EXTRACTOR_SCHEMA,
    PAGE_EXTRACTOR_SCHEMA,
    ExtractorFeatureSchema,
)
from aichiver.fixed_point import clamp_unit_interval
from aichiver.learning.value.trust import model_trust


CALIBRATION_CONTRACT = f"calibration-telemetry-v{CALIBRATION_FORMAT_VERSION}"
_READINESS_SCALE = 32.0
_CALIBRATION_EVIDENCE_SCALE = 32.0
_BOOTSTRAP_SEED_VERSION = "aichiver-online-bootstrap-v1"
_MODEL_SCHEMA_CONTRACT_PROFILE = "aichiver-model-schema-contract"
_MODEL_SCHEMA_CONTRACT_VERSION = 1
_LINEAGE_TOKEN_DIGEST_LENGTH = 24


class ModelFamilyName(str, Enum):
    PAGE_DIRECT = "page_direct"
    HTML_LINK_DIRECT = "html_link_direct"
    HTML_LINK_ONE_HOP_EXPANSION = "html_link_one_hop_expansion"

    @property
    def artifact_slug(self) -> str:
        return {
            ModelFamilyName.PAGE_DIRECT: "page-direct",
            ModelFamilyName.HTML_LINK_DIRECT: "link-direct",
            ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION: "link-one-hop",
        }[self]


MODEL_FAMILY_NAMES = tuple(ModelFamilyName)


def feature_schema_for_family(name: ModelFamilyName) -> ExtractorFeatureSchema:
    if not isinstance(name, ModelFamilyName):
        raise TypeError("name must be a ModelFamilyName")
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
                "feature_schema": {
                    **schema.payload(),
                    "digest": schema.digest,
                },
            }
        )
    return {
        "profile": _MODEL_SCHEMA_CONTRACT_PROFILE,
        "version": _MODEL_SCHEMA_CONTRACT_VERSION,
        "ftrl_state_format_version": FTRL_STATE_FORMAT_VERSION,
        "families": families,
    }


def model_schema_contract_digest() -> str:
    payload = json.dumps(
        model_schema_contract(),
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    return hashlib.sha256(
        b"aichiver-model-schema-contract-v1\0" + payload
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class ModelTrustInputs:
    """The four independently interpretable factors used by model trust."""

    global_readiness: float
    feature_support: float
    calibration_reliability: float
    ensemble_agreement: float

    def __post_init__(self) -> None:
        for name in (
            "global_readiness",
            "feature_support",
            "calibration_reliability",
            "ensemble_agreement",
        ):
            object.__setattr__(
                self,
                name,
                clamp_unit_interval(getattr(self, name), label=name),
            )

    @property
    def combined(self) -> float:
        return model_trust(
            self.global_readiness,
            self.feature_support,
            self.calibration_reliability,
            self.ensemble_agreement,
        )


@dataclass(frozen=True, slots=True)
class FamilyPrediction:
    family: ModelFamilyName
    mean_expected_value: float
    member_disagreement: float
    evidence_count: int
    feature_coverage: float
    prequential_mae: float
    estimated_accuracy: float
    channel_coverage: tuple[tuple[str, float], ...]
    member_expected_values: tuple[float, ...]
    member_update_counts: tuple[int, ...]
    model_confidence: float
    trust_inputs: ModelTrustInputs
    trust: float
    lineage: str
    feature_schema_version: int
    calibration_contract: str
    served_update_counter: int


@dataclass(slots=True)
class ModelFamily:
    """One independently resettable model head and its ensemble calibration."""

    name: ModelFamilyName
    ensemble: OnlineBootstrapEnsemble
    calibration: CalibrationTelemetry
    lineage: str
    checkpoint_generation: int = 0
    _lock: RLock = field(default_factory=RLock, init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, ModelFamilyName):
            raise TypeError("name must be a ModelFamilyName")
        if type(self.ensemble) is not OnlineBootstrapEnsemble:
            raise TypeError("ensemble must be an OnlineBootstrapEnsemble")
        if type(self.calibration) is not CalibrationTelemetry:
            raise TypeError("calibration must be CalibrationTelemetry")
        expected_schema = feature_schema_for_family(self.name)
        if self.ensemble.feature_schema != expected_schema:
            raise ValueError("ensemble feature schema does not match model family")
        _require_lineage(
            self.lineage,
            name=self.name,
            feature_schema=expected_schema,
        )
        generation = _nonnegative_int(
            self.checkpoint_generation,
            label="checkpoint_generation",
        )
        if self.calibration.report()["total_updates"] != self.ensemble.sample_count:
            raise ValueError("calibration updates must equal family samples")
        object.__setattr__(self, "checkpoint_generation", generation)

    @property
    def update_counter(self) -> int:
        with self._lock:
            return self.ensemble.sample_count

    def predict(
        self,
        x: Iterable[int],
        *,
        global_readiness: float | None = None,
    ) -> FamilyPrediction:
        features = tuple(x)
        with self._lock:
            prediction = self.ensemble.predict(features)
            readiness = (
                _default_global_readiness(self.ensemble.sample_count)
                if global_readiness is None
                else clamp_unit_interval(
                    global_readiness,
                    label="global_readiness",
                )
            )
            return self._family_prediction(prediction, readiness=readiness)

    def update(
        self,
        x: Iterable[int],
        reward: float,
        *,
        sample_weight: float = 1.0,
        served_prediction: FamilyPrediction | None = None,
    ) -> EnsemblePrediction:
        features = tuple(x)
        weight = validate_sample_weight(sample_weight)
        with self._lock:
            if served_prediction is not None:
                self._require_compatible_prediction(served_prediction)
            prediction = self.ensemble.update(
                features,
                reward,
                sample_weight=weight,
            )
            if weight == 0.0:
                return prediction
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
                reward=reward,
                model_update_count=self.ensemble.sample_count,
            )
            return prediction

    @contextmanager
    def serialization_guard(self) -> Iterator[None]:
        """Freeze prediction/update while a family checkpoint is serialized."""

        with self._lock:
            yield

    def mark_checkpoint_generation(self, generation: int) -> None:
        value = _nonnegative_int(generation, label="generation")
        with self._lock:
            if value < self.checkpoint_generation:
                raise ValueError("checkpoint generation cannot move backward")
            self.checkpoint_generation = value

    def _family_prediction(
        self,
        prediction: EnsemblePrediction,
        *,
        readiness: float,
    ) -> FamilyPrediction:
        inputs = ModelTrustInputs(
            global_readiness=readiness,
            feature_support=prediction.feature_support,
            calibration_reliability=_calibration_reliability(self.calibration),
            ensemble_agreement=prediction.ensemble_agreement,
        )
        return FamilyPrediction(
            family=self.name,
            mean_expected_value=prediction.mean_expected_value,
            member_disagreement=prediction.member_disagreement,
            evidence_count=prediction.evidence_count,
            feature_coverage=prediction.feature_coverage,
            prequential_mae=prediction.prequential_mae,
            estimated_accuracy=prediction.estimated_accuracy,
            channel_coverage=prediction.channel_coverage,
            member_expected_values=prediction.member_expected_values,
            member_update_counts=prediction.member_update_counts,
            model_confidence=prediction.mean_confidence,
            trust_inputs=inputs,
            trust=inputs.combined,
            lineage=self.lineage,
            feature_schema_version=self.ensemble.feature_schema.version,
            calibration_contract=CALIBRATION_CONTRACT,
            served_update_counter=self.ensemble.sample_count,
        )

    def _require_compatible_prediction(self, prediction: FamilyPrediction) -> None:
        if type(prediction) is not FamilyPrediction:
            raise TypeError("served_prediction must be a FamilyPrediction")
        if (
            prediction.family is not self.name
            or prediction.lineage != self.lineage
            or prediction.feature_schema_version
            != self.ensemble.feature_schema.version
            or prediction.calibration_contract != CALIBRATION_CONTRACT
        ):
            raise ValueError("served prediction is incompatible with this family")


@dataclass(slots=True)
class ModelFamilies:
    """The three explicit model heads owned later by one coordinator runtime."""

    page_direct: ModelFamily
    html_link_direct: ModelFamily
    html_link_one_hop_expansion: ModelFamily

    def __post_init__(self) -> None:
        expected = {
            "page_direct": ModelFamilyName.PAGE_DIRECT,
            "html_link_direct": ModelFamilyName.HTML_LINK_DIRECT,
            "html_link_one_hop_expansion": (
                ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION
            ),
        }
        for attribute, name in expected.items():
            family = getattr(self, attribute)
            if type(family) is not ModelFamily or family.name is not name:
                raise ValueError(f"{attribute} carries the wrong model family")

    @classmethod
    def fresh(cls, *, member_count: int = DEFAULT_MEMBER_COUNT) -> ModelFamilies:
        return cls(
            **{
                name.value: create_model_family(name, member_count=member_count)
                for name in MODEL_FAMILY_NAMES
            }
        )

    def get(self, name: ModelFamilyName) -> ModelFamily:
        if not isinstance(name, ModelFamilyName):
            raise TypeError("name must be a ModelFamilyName")
        return getattr(self, name.value)

    def all(self) -> tuple[ModelFamily, ...]:
        return tuple(self.get(name) for name in MODEL_FAMILY_NAMES)


def create_model_family(
    name: ModelFamilyName,
    *,
    member_count: int = DEFAULT_MEMBER_COUNT,
    lineage_token: str | None = None,
    bootstrap_seed: str | None = None,
    checkpoint_generation: int = 0,
    alpha: float = 0.05,
    beta: float = 1.0,
    l1: float = 0.0,
    l2: float = 1.0,
) -> ModelFamily:
    if not isinstance(name, ModelFamilyName):
        raise TypeError("name must be a ModelFamilyName")
    feature_schema = feature_schema_for_family(name)
    return ModelFamily(
        name=name,
        ensemble=OnlineBootstrapEnsemble.create(
            feature_schema=feature_schema,
            bootstrap_seed=bootstrap_seed or default_bootstrap_seed(name),
            member_count=member_count,
            alpha=alpha,
            beta=beta,
            l1=l1,
            l2=l2,
        ),
        calibration=CalibrationTelemetry(),
        lineage=_model_lineage(
            name,
            feature_schema=feature_schema,
            lineage_token=(uuid4().hex if lineage_token is None else lineage_token),
        ),
        checkpoint_generation=checkpoint_generation,
    )


def default_bootstrap_seed(name: ModelFamilyName) -> str:
    if not isinstance(name, ModelFamilyName):
        raise TypeError("name must be a ModelFamilyName")
    return hashlib.sha256(
        f"{_BOOTSTRAP_SEED_VERSION}:{name.value}".encode("ascii")
    ).hexdigest()


def _default_global_readiness(sample_count: int) -> float:
    return 1.0 - math.exp(-sample_count / _READINESS_SCALE)


def _calibration_reliability(telemetry: CalibrationTelemetry) -> float:
    report = telemetry.report()
    direction = report["direction"]
    if not isinstance(direction, dict):
        return 0.0
    count = direction.get("count")
    ece = direction.get("ece")
    if not isinstance(count, int) or count <= 0 or not isinstance(ece, (int, float)):
        return 0.0
    evidence = 1.0 - math.exp(-count / _CALIBRATION_EVIDENCE_SCALE)
    return clamp_unit_interval(evidence * (1.0 - float(ece)))


def _model_lineage(
    name: ModelFamilyName,
    *,
    feature_schema: ExtractorFeatureSchema,
    lineage_token: object,
) -> str:
    if (
        not isinstance(lineage_token, str)
        or not lineage_token
        or len(lineage_token.encode("utf-8")) > 256
    ):
        raise ValueError("lineage_token must be 1..256 UTF-8 bytes")
    token_digest = hashlib.sha256(
        b"aichiver-model-lineage-token-v1\0" + lineage_token.encode("utf-8")
    ).hexdigest()[:_LINEAGE_TOKEN_DIGEST_LENGTH]
    return (
        f"{name.artifact_slug}:{feature_schema.contract}:v{feature_schema.version}:"
        f"{feature_schema.digest}:{token_digest}"
    )


def _require_lineage(
    value: object,
    *,
    name: ModelFamilyName,
    feature_schema: ExtractorFeatureSchema,
) -> str:
    prefix = (
        f"{name.artifact_slug}:{feature_schema.contract}:v{feature_schema.version}:"
        f"{feature_schema.digest}:"
    )
    if not isinstance(value, str) or not value.startswith(prefix):
        raise ValueError("lineage does not match family feature schema")
    token_digest = value[len(prefix) :]
    if (
        len(token_digest) != _LINEAGE_TOKEN_DIGEST_LENGTH
        or any(character not in "0123456789abcdef" for character in token_digest)
        or len(value.encode("ascii")) > 128
    ):
        raise ValueError("lineage has an invalid token digest")
    return value


def _nonnegative_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    if value < 0:
        raise ValueError(f"{label} must be non-negative")
    return value


__all__ = [
    "CALIBRATION_CONTRACT",
    "MODEL_FAMILY_NAMES",
    "FamilyPrediction",
    "ModelFamilies",
    "ModelFamily",
    "ModelFamilyName",
    "ModelTrustInputs",
    "create_model_family",
    "default_bootstrap_seed",
    "feature_schema_for_family",
    "model_schema_contract",
    "model_schema_contract_digest",
]
