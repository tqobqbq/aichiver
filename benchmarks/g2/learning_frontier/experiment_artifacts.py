"""Canonical artifacts and trust-boundary codecs for WP-01 experiments."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Literal

from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.discovery.policy import (
    TopicLearningPolicy,
    topic_learning_policy_from_json,
)
from aichiver.learning.model.families import (
    model_schema_contract,
    model_schema_contract_digest,
)

EXPERIMENT_PROFILE = "aichiver-learning-frontier-experiment-v1"
EXPERIMENT_CONFIG_PROFILE = "aichiver-learning-frontier-experiment-config-v1"
SEALED_INPUT_ROW_PROFILE = "aichiver-learning-frontier-sealed-input-v1"
SEALED_GOLD_ROW_PROFILE = "aichiver-learning-frontier-sealed-gold-v1"
SEALED_OUTPUT_ROW_PROFILE = "aichiver-learning-frontier-sealed-prediction-row-v1"
THROUGHPUT_WORKLOAD_PROFILE = "aichiver-learning-frontier-throughput-workload-v1"
GROUPING_FIELDS = ("apex", "template", "language", "page_length")
PAGE_LENGTHS = frozenset({"short", "medium", "long"})
_MODEL_ROLES = (
    "page_direct",
    "html_link_direct",
    "one_hop_shadow",
    "one_hop_weak",
)
_RESULT_FIELDS = frozenset(
    {
        "profile",
        "status",
        "reasons",
        "bindings",
        "metric_records",
        "diagnostics",
        "artifact_sha256",
    }
)
_BINDING_FIELDS = frozenset(
    {
        "config_sha256",
        "code_sha256",
        "feature_schema_sha256",
        "train_input_sha256",
        "validation_input_sha256",
        "model_sha256",
        "model_lineages",
        "model_update_counts",
    }
)
_CONFIG_FIELDS = frozenset(
    {
        "profile",
        "policy",
        "matcher",
        "seed",
        "model",
        "evaluation",
    }
)
_MAX_TEXT_BYTES = 1_048_576
_MAX_RECORDS = 1_000_000


@dataclass(frozen=True, slots=True)
class ExperimentConfig:
    """Every tunable input bound into one experiment artifact."""

    policy: TopicLearningPolicy
    matcher: KeywordMatcherSnapshot
    seed: str
    member_count: int = 3
    alpha: float = 0.05
    beta: float = 1.0
    l1: float = 0.0
    l2: float = 1.0
    direct_high_value_cutoff: float = 0.6
    expansion_decision_threshold: float = 0.6

    def __post_init__(self) -> None:
        if type(self.policy) is not TopicLearningPolicy:
            raise TypeError("policy must be a TopicLearningPolicy")
        if type(self.matcher) is not KeywordMatcherSnapshot:
            raise TypeError("matcher must be a KeywordMatcherSnapshot")
        _canonical_text(self.seed, label="seed", maximum_bytes=256)
        if (
            isinstance(self.member_count, bool)
            or not isinstance(self.member_count, int)
            or not 1 <= self.member_count <= 32
        ):
            raise ValueError("member_count must be in 1..32")
        for name in ("alpha", "beta", "l1", "l2"):
            value = _finite_number(getattr(self, name), label=name)
            if value < 0.0 or (name == "alpha" and value == 0.0):
                raise ValueError(f"{name} is outside the FTRL contract")
        _unit(
            self.direct_high_value_cutoff,
            label="direct_high_value_cutoff",
        )
        _unit(
            self.expansion_decision_threshold,
            label="expansion_decision_threshold",
        )


@dataclass(frozen=True, slots=True)
class ExperimentBindings:
    config_sha256: str
    code_sha256: str
    feature_schema_sha256: str
    train_input_sha256: str
    validation_input_sha256: str
    model_sha256: str
    model_lineages: tuple[tuple[str, str], ...]
    model_update_counts: tuple[tuple[str, int], ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "config_sha256": self.config_sha256,
            "code_sha256": self.code_sha256,
            "feature_schema_sha256": self.feature_schema_sha256,
            "train_input_sha256": self.train_input_sha256,
            "validation_input_sha256": self.validation_input_sha256,
            "model_sha256": self.model_sha256,
            "model_lineages": dict(self.model_lineages),
            "model_update_counts": dict(self.model_update_counts),
        }


@dataclass(frozen=True, slots=True)
class ExperimentResult:
    status: Literal["complete", "unavailable"]
    reasons: tuple[tuple[str, str], ...]
    bindings: ExperimentBindings | None
    metric_records: tuple[dict[str, object], ...]
    diagnostics: dict[str, object]
    artifact_sha256: str | None

    def verify_inputs(
        self,
        *,
        train_records: tuple[Mapping[str, object], ...],
        validation_records: tuple[Mapping[str, object], ...],
    ) -> bool:
        """Return whether raw rows exactly match this result's frozen inputs."""

        bindings = self.bindings
        if bindings is None:
            return False
        try:
            train = canonical_experiment_input_sha256(train_records)
            validation = canonical_experiment_input_sha256(validation_records)
        except (TypeError, ValueError, RecursionError):
            return False
        return (
            train == bindings.train_input_sha256
            and validation == bindings.validation_input_sha256
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": EXPERIMENT_PROFILE,
            "status": self.status,
            "reasons": [
                {"code": code, "message": message} for code, message in self.reasons
            ],
            "bindings": None if self.bindings is None else self.bindings.as_dict(),
            "metric_records": _json_clone(self.metric_records),
            "diagnostics": _json_clone(self.diagnostics),
            "artifact_sha256": self.artifact_sha256,
        }


class _Unavailable(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def canonical_experiment_input_sha256(
    records: tuple[Mapping[str, object], ...],
) -> str:
    """Digest the exact finite JSON snapshot consumed by the producer."""

    _rows, digest = _snapshot_rows(records, label="experiment input")
    return digest


def _snapshot_rows(
    rows: object,
    *,
    label: str,
) -> tuple[tuple[dict[str, object], ...], str]:
    """Detach and digest one bounded immutable strict-JSON row snapshot."""

    if type(rows) is not tuple:
        raise TypeError(f"{label}_records must be an immutable tuple")
    if not rows:
        raise _Unavailable(
            f"{label}_data_missing",
            f"{label} contains no project observations",
        )
    if len(rows) > _MAX_RECORDS:
        raise ValueError(f"{label} exceeds {_MAX_RECORDS} records")
    try:
        encoded = json.dumps(
            rows,
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
        decoded = json.loads(encoded)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"{label} must be finite strict JSON") from exc
    if not isinstance(decoded, list) or any(type(row) is not dict for row in decoded):
        raise TypeError(f"{label} rows must be JSON objects")
    return tuple(decoded), hashlib.sha256(encoded).hexdigest()


def canonical_experiment_config_sha256(config: ExperimentConfig) -> str:
    if type(config) is not ExperimentConfig:
        raise TypeError("config must be an ExperimentConfig")
    return _json_digest(
        {"profile": EXPERIMENT_CONFIG_PROFILE, **_config_payload(config)}
    )


def experiment_config_to_json(config: ExperimentConfig) -> str:
    """Return the unique canonical JSON representation of one config."""

    if type(config) is not ExperimentConfig:
        raise TypeError("config must be an ExperimentConfig")
    return _json_bytes(
        {"profile": EXPERIMENT_CONFIG_PROFILE, **_config_payload(config)}
    ).decode("ascii")


def experiment_config_from_json(raw: str | bytes) -> ExperimentConfig:
    """Strictly decode a complete, frozen experiment configuration."""

    if not isinstance(raw, (str, bytes)):
        raise TypeError("experiment config JSON must be text or bytes")
    try:
        payload = json.loads(
            raw,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("experiment config is not strict JSON") from exc
    if type(payload) is not dict:
        raise ValueError("experiment config must be an object")
    _exact_fields(payload, _CONFIG_FIELDS, label="experiment config")
    if payload["profile"] != EXPERIMENT_CONFIG_PROFILE:
        raise ValueError("experiment config profile is unsupported")
    matcher = payload["matcher"]
    model = payload["model"]
    evaluation = payload["evaluation"]
    if type(matcher) is not dict:
        raise ValueError("matcher must be an object")
    if type(model) is not dict:
        raise ValueError("model must be an object")
    if type(evaluation) is not dict:
        raise ValueError("evaluation must be an object")
    _exact_fields(
        matcher,
        {"version", "primary_terms", "approved_terms", "negative_terms"},
        label="matcher",
    )
    _exact_fields(
        model,
        {"member_count", "alpha", "beta", "l1", "l2"},
        label="model",
    )
    _exact_fields(
        evaluation,
        {"direct_high_value_cutoff", "expansion_decision_threshold"},
        label="evaluation",
    )
    term_fields: dict[str, tuple[str, ...]] = {}
    for field in ("primary_terms", "approved_terms", "negative_terms"):
        values = matcher[field]
        if not isinstance(values, list) or any(
            not isinstance(item, str) for item in values
        ):
            raise ValueError(f"matcher.{field} must be an array of strings")
        term_fields[field] = tuple(values)
    return ExperimentConfig(
        policy=topic_learning_policy_from_json(payload["policy"]),
        matcher=KeywordMatcherSnapshot(
            version=matcher["version"],
            **term_fields,
        ),
        seed=payload["seed"],
        member_count=model["member_count"],
        alpha=model["alpha"],
        beta=model["beta"],
        l1=model["l1"],
        l2=model["l2"],
        direct_high_value_cutoff=evaluation["direct_high_value_cutoff"],
        expansion_decision_threshold=evaluation["expansion_decision_threshold"],
    )


def verify_experiment_result(
    result: ExperimentResult,
    *,
    train_records: tuple[Mapping[str, object], ...],
    validation_records: tuple[Mapping[str, object], ...],
    config: ExperimentConfig,
) -> bool:
    """Verify current code/config/schema/input and artifact bindings, without retraining."""

    if type(result) is not ExperimentResult or type(config) is not ExperimentConfig:
        return False
    try:
        verified = experiment_result_from_json(_json_bytes(result.as_dict()))
        bindings = verified.bindings
        if bindings is None or not verified.verify_inputs(
            train_records=train_records,
            validation_records=validation_records,
        ):
            return False
        return (
            bindings.config_sha256 == canonical_experiment_config_sha256(config)
            and bindings.code_sha256 == _code_digest()
            and bindings.feature_schema_sha256
            == _feature_schema_digest()
        )
    except (OSError, TypeError, ValueError, RecursionError):
        return False


def experiment_result_from_json(raw: str | bytes) -> ExperimentResult:
    """Decode and cryptographically verify one serialized experiment result."""

    if not isinstance(raw, (str, bytes)):
        raise TypeError("experiment result JSON must be text or bytes")
    try:
        payload = json.loads(
            raw,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("experiment result is not strict JSON") from exc
    if type(payload) is not dict:
        raise ValueError("experiment result must be an object")
    _exact_fields(payload, _RESULT_FIELDS, label="experiment result")
    if payload["profile"] != EXPERIMENT_PROFILE:
        raise ValueError("experiment result profile is unsupported")
    status = payload["status"]
    if status not in {"complete", "unavailable"}:
        raise ValueError("experiment result status is unsupported")
    reasons = _decode_reasons(payload["reasons"])
    metric_records = payload["metric_records"]
    diagnostics = payload["diagnostics"]
    if not isinstance(metric_records, list) or any(
        type(record) is not dict for record in metric_records
    ):
        raise ValueError("metric_records must be an array of objects")
    if type(diagnostics) is not dict:
        raise ValueError("diagnostics must be an object")
    # Re-encode once to reject NaN/Infinity supplied by an already-decoded
    # implementation and to detach every nested value from the JSON parser.
    metric_records = _json_clone(metric_records)
    diagnostics = _json_clone(diagnostics)
    bindings_raw = payload["bindings"]
    artifact_raw = payload["artifact_sha256"]
    if status == "unavailable":
        if (
            not reasons
            or bindings_raw is not None
            or metric_records
            or diagnostics
            or artifact_raw is not None
        ):
            raise ValueError("unavailable experiment result carries partial evidence")
        return ExperimentResult(
            status="unavailable",
            reasons=reasons,
            bindings=None,
            metric_records=(),
            diagnostics={},
            artifact_sha256=None,
        )
    if reasons:
        raise ValueError("complete experiment result must not carry reasons")
    bindings = _decode_bindings(bindings_raw)
    artifact = _sha256(artifact_raw, label="artifact_sha256")
    expected = _json_digest(
        {
            "profile": EXPERIMENT_PROFILE,
            "bindings": bindings.as_dict(),
            "metric_records": metric_records,
            "diagnostics": diagnostics,
        }
    )
    if artifact != expected:
        raise ValueError("experiment result artifact digest does not match payload")
    return ExperimentResult(
        status="complete",
        reasons=(),
        bindings=bindings,
        metric_records=tuple(metric_records),
        diagnostics=diagnostics,
        artifact_sha256=artifact,
    )


def _decode_reasons(value: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(value, list):
        raise ValueError("reasons must be an array")
    result: list[tuple[str, str]] = []
    for item in value:
        if type(item) is not dict:
            raise ValueError("reason must be an object")
        _exact_fields(item, {"code", "message"}, label="reason")
        result.append(
            (
                _canonical_text(item["code"], label="reason.code"),
                _canonical_text(
                    item["message"],
                    label="reason.message",
                    maximum_bytes=4096,
                    strip=False,
                ),
            )
        )
    return tuple(result)


def _decode_bindings(value: object) -> ExperimentBindings:
    if type(value) is not dict:
        raise ValueError("complete experiment result requires bindings")
    _exact_fields(value, _BINDING_FIELDS, label="bindings")
    lineages = value["model_lineages"]
    updates = value["model_update_counts"]
    if type(lineages) is not dict or set(lineages) != set(_MODEL_ROLES):
        raise ValueError("model_lineages must contain every experiment model role")
    if type(updates) is not dict or set(updates) != set(_MODEL_ROLES):
        raise ValueError("model_update_counts must contain every experiment model role")
    return ExperimentBindings(
        config_sha256=_sha256(value["config_sha256"], label="config_sha256"),
        code_sha256=_sha256(value["code_sha256"], label="code_sha256"),
        feature_schema_sha256=_sha256(
            value["feature_schema_sha256"],
            label="feature_schema_sha256",
        ),
        train_input_sha256=_sha256(
            value["train_input_sha256"],
            label="train_input_sha256",
        ),
        validation_input_sha256=_sha256(
            value["validation_input_sha256"],
            label="validation_input_sha256",
        ),
        model_sha256=_sha256(value["model_sha256"], label="model_sha256"),
        model_lineages=tuple(
            (
                role,
                _canonical_text(
                    lineages[role],
                    label=f"model_lineages.{role}",
                    maximum_bytes=128,
                ),
            )
            for role in _MODEL_ROLES
        ),
        model_update_counts=tuple(
            (
                role,
                _nonnegative_int(
                    updates[role],
                    label=f"model_update_counts.{role}",
                ),
            )
            for role in _MODEL_ROLES
        ),
    )


def _unique_json_object(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON constant: {value}")


def _unavailable(code: str, message: str) -> ExperimentResult:
    return ExperimentResult(
        status="unavailable",
        reasons=((code, message),),
        bindings=None,
        metric_records=(),
        diagnostics={},
        artifact_sha256=None,
    )


def _config_payload(config: ExperimentConfig) -> dict[str, object]:
    policy = config.policy
    return {
        "policy": {
            "version": policy.version,
            "mode": policy.mode.value,
            "value": asdict(policy.value),
            "admission": asdict(policy.admission),
            "fast_feedback": asdict(policy.fast_feedback),
            "sweep": asdict(policy.sweep),
        },
        "matcher": {
            "version": config.matcher.version,
            "primary_terms": list(config.matcher.primary_terms),
            "approved_terms": list(config.matcher.approved_terms),
            "negative_terms": list(config.matcher.negative_terms),
        },
        "seed": config.seed,
        "model": {
            "member_count": config.member_count,
            "alpha": config.alpha,
            "beta": config.beta,
            "l1": config.l1,
            "l2": config.l2,
        },
        "evaluation": {
            "direct_high_value_cutoff": config.direct_high_value_cutoff,
            "expansion_decision_threshold": (config.expansion_decision_threshold),
        },
    }


def _feature_schema_payload() -> dict[str, object]:
    return model_schema_contract()


def _feature_schema_digest() -> str:
    return model_schema_contract_digest()


def _code_digest() -> str:
    repository = Path(__file__).resolve().parents[4]
    source_root = repository / "src"
    if not source_root.is_dir():
        raise _Unavailable(
            "experiment_code_unavailable",
            "repository source tree is unavailable",
        )
    paths = tuple(
        sorted(
            (
                path
                for path in source_root.rglob("*.py")
                if "__pycache__" not in path.parts
            ),
            key=lambda path: path.relative_to(repository).as_posix(),
        )
    )
    if not paths:
        raise _Unavailable(
            "experiment_code_unavailable",
            "repository source manifest is empty",
        )
    digest = hashlib.sha256()
    digest.update(b"aichiver-python-source-manifest-v1\0")
    for path in paths:
        relative = path.relative_to(repository).as_posix()
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise _Unavailable(
                "experiment_code_unavailable",
                f"cannot bind source for {relative}: {exc}",
            ) from exc
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(raw)
        digest.update(b"\0")
    return digest.hexdigest()


def _json_digest(value: object) -> str:
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _canonical_jsonl(rows: tuple[dict[str, object], ...]) -> bytes:
    if not rows:
        raise ValueError("canonical JSONL must contain at least one row")
    return b"".join(_json_bytes(row) + b"\n" for row in rows)


def _decode_canonical_jsonl(
    raw: object,
    *,
    label: str,
) -> tuple[dict[str, object], ...]:
    if not isinstance(raw, bytes) or not raw:
        raise TypeError(f"{label} must be non-empty bytes")
    if not raw.endswith(b"\n") or b"\n\n" in raw:
        raise ValueError(f"{label} must be newline-terminated canonical JSONL")
    rows: list[dict[str, object]] = []
    try:
        for line in raw.splitlines():
            value = json.loads(
                line,
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
            if type(value) is not dict:
                raise ValueError(f"{label} rows must be objects")
            rows.append(value)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError(f"{label} is not strict JSONL") from exc
    result = tuple(rows)
    if _canonical_jsonl(result) != raw:
        raise ValueError(f"{label} is not in canonical JSONL encoding")
    return result


def _json_clone(value: object) -> Any:
    return json.loads(_json_bytes(value))


def _json_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")


def _sha256(value: object, *, label: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{label} must be lowercase sha256")
    return value


def _exact_fields(
    value: Mapping[str, object],
    expected: set[str] | frozenset[str],
    *,
    label: str,
) -> None:
    actual = set(value)
    if actual != set(expected):
        missing = sorted(set(expected) - actual)
        unknown = sorted(actual - set(expected))
        detail = []
        if missing:
            detail.append("missing=" + ",".join(missing))
        if unknown:
            detail.append("unknown=" + ",".join(unknown))
        raise ValueError(f"{label} fields are invalid ({'; '.join(detail)})")


def _canonical_text(
    value: object,
    *,
    label: str,
    maximum_bytes: int = 512,
    strip: bool = True,
) -> str:
    if not isinstance(value, str) or not value or (strip and value != value.strip()):
        raise ValueError(f"{label} must be non-empty canonical text")
    if len(value.encode("utf-8")) > maximum_bytes:
        raise ValueError(f"{label} is too long")
    return value


def _strict_bool(value: object, *, label: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{label} must be boolean")
    return value


def _optional_bool(value: object, *, label: str) -> bool | None:
    return None if value is None else _strict_bool(value, label=label)


def _finite_number(value: object, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{label} must be finite")
    return result


def _optional_nonnegative_number(value: object, *, label: str) -> float | None:
    if value is None:
        return None
    result = _finite_number(value, label=label)
    if result < 0.0:
        raise ValueError(f"{label} must be non-negative")
    return result


def _optional_intent(
    value: object,
) -> Literal["search", "navigation", "other"] | None:
    if value is None:
        return None
    intent = _canonical_text(value, label="intent", maximum_bytes=16)
    if intent not in {"search", "navigation", "other"}:
        raise ValueError("intent must be search, navigation, other, or null")
    return intent


def _unit(value: object, *, label: str) -> float:
    result = _finite_number(value, label=label)
    if not 0.0 <= result <= 1.0:
        raise ValueError(f"{label} must be in [0, 1]")
    return result


def _positive_unit(value: object, *, label: str) -> float:
    result = _unit(value, label=label)
    if result == 0.0:
        raise ValueError(f"{label} must be positive")
    return result


def _positive_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _nonnegative_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return value


def _optional_nonnegative_int(value: object, *, label: str) -> int | None:
    return None if value is None else _nonnegative_int(value, label=label)


def _bounded_int(value: object, *, label: str, maximum: int) -> int:
    result = _nonnegative_int(value, label=label)
    if result > maximum:
        raise ValueError(f"{label} must be at most {maximum}")
    return result


__all__ = [
    "EXPERIMENT_CONFIG_PROFILE",
    "EXPERIMENT_PROFILE",
    "GROUPING_FIELDS",
    "PAGE_LENGTHS",
    "SEALED_GOLD_ROW_PROFILE",
    "SEALED_INPUT_ROW_PROFILE",
    "SEALED_OUTPUT_ROW_PROFILE",
    "THROUGHPUT_WORKLOAD_PROFILE",
    "ExperimentBindings",
    "ExperimentConfig",
    "ExperimentResult",
    "canonical_experiment_config_sha256",
    "canonical_experiment_input_sha256",
    "experiment_config_from_json",
    "experiment_config_to_json",
    "experiment_result_from_json",
    "verify_experiment_result",
]
