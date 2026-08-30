"""Atomic, independently recoverable checkpoints for learning model families."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock

from aichiver.learning.model._persistence import (
    atomic_json_write as _atomic_json_write,
    exact_int_or_none as _exact_int_or_none,
)
from aichiver.learning.model.calibration import CalibrationTelemetry
from aichiver.learning.model.ensemble import (
    BOOTSTRAP_CONTRACT,
    DEFAULT_MEMBER_COUNT,
    OnlineBootstrapEnsemble,
)
from aichiver.learning.model.families import (
    CALIBRATION_CONTRACT,
    MODEL_FAMILY_NAMES,
    ModelFamilies,
    ModelFamily,
    ModelFamilyName,
    create_model_family,
    feature_schema_for_family,
)
from aichiver.learning.model.ftrl import (
    FTRL_STATE_FORMAT_VERSION,
    HashedFtrlModel,
)
from aichiver.strict_json import strict_json_loads


MANIFEST_PROFILE = "aichiver-learning-family-checkpoint"
MANIFEST_FORMAT_VERSION = 2
_MAX_MANIFEST_BYTES = 64 * 1024
_MANIFEST_KEYS = {
    "profile",
    "format_version",
    "family",
    "artifact_slug",
    "generation",
    "lineage",
    "feature_schema_contract",
    "feature_schema_version",
    "feature_schema_digest",
    "ftrl_state_format_version",
    "calibration_contract",
    "bootstrap_contract",
    "bootstrap_seed",
    "sample_count",
    "member_count",
    "hyperparameters",
    "members",
    "family_model_digest",
    "calibration",
}
_HYPERPARAMETER_KEYS = {"alpha", "beta", "l1", "l2"}
_MEMBER_KEYS = {"index", "filename", "digest", "update_count"}
_CALIBRATION_KEYS = {"filename", "digest"}
_UNAVAILABLE_MANIFEST_KEYS = {
    "profile",
    "format_version",
    "family",
    "artifact_slug",
    "state",
}
_UNAVAILABLE_STATE = "unavailable"


@dataclass(frozen=True, slots=True)
class FamilyCheckpointManifest:
    """Validated durable summary of one committed family generation."""

    family: ModelFamilyName
    generation: int
    lineage: str
    feature_schema_contract: str
    feature_schema_version: int
    feature_schema_digest: str
    ftrl_state_format_version: int
    calibration_contract: str
    bootstrap_seed: str
    sample_count: int
    member_update_counts: tuple[int, ...]
    family_model_digest: str
    calibration_digest: str
    path: Path


@dataclass(frozen=True, slots=True)
class FamilyCheckpointUnavailable:
    """Atomic durable marker that prevents an older family from being served."""

    family: ModelFamilyName
    path: Path


@dataclass(slots=True)
class FamilyCheckpointStore:
    """Persist three family heads without a process-global mutable owner."""

    model_path: str | Path
    member_count: int = DEFAULT_MEMBER_COUNT
    alpha: float = 0.05
    beta: float = 1.0
    l1: float = 0.0
    l2: float = 1.0
    _lock: RLock = field(default_factory=RLock, init=False, repr=False)

    def __post_init__(self) -> None:
        if isinstance(self.member_count, bool) or not isinstance(self.member_count, int):
            raise TypeError("member_count must be an integer")
        if self.member_count <= 0:
            raise ValueError("member_count must be positive")
        self.model_path = Path(self.model_path)
        self.alpha = _hyperparameter(self.alpha, name="alpha", positive=True)
        self.beta = _hyperparameter(self.beta, name="beta")
        self.l1 = _hyperparameter(self.l1, name="l1")
        self.l2 = _hyperparameter(self.l2, name="l2")

    def member_path(self, name: ModelFamilyName, index: int) -> Path:
        family = _family_name(name)
        member_index = _nonnegative_int(index, name="member index")
        return Path(f"{self._base_path}.{family.artifact_slug}.member-{member_index}.waft")

    def calibration_path(self, name: ModelFamilyName) -> Path:
        family = _family_name(name)
        return Path(f"{self._base_path}.{family.artifact_slug}.calibration.json")

    def manifest_path(self, name: ModelFamilyName) -> Path:
        family = _family_name(name)
        return Path(f"{self._base_path}.{family.artifact_slug}.manifest.json")

    def save_family(self, family: ModelFamily) -> FamilyCheckpointManifest:
        """Commit member files and calibration before publishing the manifest."""

        if type(family) is not ModelFamily:
            raise TypeError("family must be a ModelFamily")
        self._require_family_shape(family)
        with self._lock, family.serialization_guard():
            generation = family.checkpoint_generation + 1
            feature_schema = family.ensemble.feature_schema
            member_rows: list[dict[str, object]] = []
            for index, member in enumerate(family.ensemble.members):
                path = self.member_path(family.name, index)
                member_rows.append(
                    {
                        "index": index,
                        "filename": path.name,
                        "digest": member.save(path),
                        "update_count": member.update_count,
                    }
                )

            core = self._manifest_core(
                family,
                generation=generation,
                member_rows=member_rows,
            )
            family_digest = _canonical_digest(core)
            calibration_path = self.calibration_path(family.name)
            family.calibration.save(
                calibration_path,
                feature_schema=feature_schema,
                model_update_count=family.ensemble.sample_count,
                model_digest=family_digest,
            )
            calibration_digest = _file_digest(calibration_path)
            payload = {
                **core,
                "family_model_digest": family_digest,
                "calibration": {
                    "filename": calibration_path.name,
                    "digest": calibration_digest,
                },
            }
            manifest_path = self.manifest_path(family.name)
            _atomic_json_write(manifest_path, payload)
            family.mark_checkpoint_generation(generation)
            return _summary(payload, path=manifest_path, family=family.name)

    def save_all(
        self,
        families: ModelFamilies,
    ) -> tuple[FamilyCheckpointManifest, ...]:
        if type(families) is not ModelFamilies:
            raise TypeError("families must be ModelFamilies")
        return tuple(self.save_family(family) for family in families.all())

    def invalidate_family(
        self,
        name: ModelFamilyName,
    ) -> FamilyCheckpointUnavailable:
        """Atomically replace any committed manifest with unavailable state."""

        family = _family_name(name)
        path = self.manifest_path(family)
        payload = {
            "profile": MANIFEST_PROFILE,
            "format_version": MANIFEST_FORMAT_VERSION,
            "family": family.value,
            "artifact_slug": family.artifact_slug,
            "state": _UNAVAILABLE_STATE,
        }
        with self._lock:
            _atomic_json_write(path, payload)
        return FamilyCheckpointUnavailable(family=family, path=path)

    def load_family(self, name: ModelFamilyName) -> ModelFamily:
        """Load one complete generation or return a new-lineage empty family."""

        family_name = _family_name(name)
        with self._lock:
            try:
                return self._load_family(family_name)
            except (
                OSError,
                UnicodeError,
                TypeError,
                ValueError,
                OverflowError,
                RecursionError,
            ):
                return self._fresh_family(family_name)

    def load_all(self) -> ModelFamilies:
        return ModelFamilies(
            **{
                name.value: self.load_family(name)
                for name in MODEL_FAMILY_NAMES
            }
        )

    def read_manifest(
        self,
        name: ModelFamilyName,
    ) -> FamilyCheckpointManifest | FamilyCheckpointUnavailable | None:
        """Read one manifest only when its complete generation is loadable."""

        family_name = _family_name(name)
        path = self.manifest_path(family_name)
        with self._lock:
            try:
                payload = _read_manifest(path)
            except FileNotFoundError:
                return None
            if _is_unavailable_manifest(payload, name=family_name):
                return FamilyCheckpointUnavailable(
                    family=family_name,
                    path=path,
                )
            normalized = self._validate_manifest(payload, name=family_name)
            self._load_generation(family_name, normalized)
            return _summary(normalized, path=path, family=family_name)

    @property
    def _base_path(self) -> Path:
        path = Path(self.model_path)
        return path.with_suffix("") if path.suffix == ".waft" else path

    @property
    def _hyperparameters(self) -> tuple[float, float, float, float]:
        return self.alpha, self.beta, self.l1, self.l2

    def _fresh_family(self, name: ModelFamilyName) -> ModelFamily:
        return create_model_family(
            name,
            member_count=self.member_count,
            alpha=self.alpha,
            beta=self.beta,
            l1=self.l1,
            l2=self.l2,
        )

    def _require_family_shape(self, family: ModelFamily) -> None:
        if family.ensemble.member_count != self.member_count:
            raise ValueError("family member count does not match checkpoint store")
        for member in family.ensemble.members:
            if _member_hyperparameters(member) != self._hyperparameters:
                raise ValueError("family hyperparameters do not match checkpoint store")

    def _manifest_core(
        self,
        family: ModelFamily,
        *,
        generation: int,
        member_rows: list[dict[str, object]],
    ) -> dict[str, object]:
        feature_schema = family.ensemble.feature_schema
        return {
            "profile": MANIFEST_PROFILE,
            "format_version": MANIFEST_FORMAT_VERSION,
            "family": family.name.value,
            "artifact_slug": family.name.artifact_slug,
            "generation": generation,
            "lineage": family.lineage,
            "feature_schema_contract": feature_schema.contract,
            "feature_schema_version": feature_schema.version,
            "feature_schema_digest": feature_schema.digest,
            "ftrl_state_format_version": FTRL_STATE_FORMAT_VERSION,
            "calibration_contract": CALIBRATION_CONTRACT,
            "bootstrap_contract": BOOTSTRAP_CONTRACT,
            "bootstrap_seed": family.ensemble.bootstrap_seed,
            "sample_count": family.ensemble.sample_count,
            "member_count": family.ensemble.member_count,
            "hyperparameters": _hyperparameter_payload(self._hyperparameters),
            "members": member_rows,
        }

    def _load_family(self, name: ModelFamilyName) -> ModelFamily:
        manifest_path = self.manifest_path(name)
        payload = _read_manifest(manifest_path)
        if _is_unavailable_manifest(payload, name=name):
            raise ValueError("family checkpoint is unavailable")
        normalized = self._validate_manifest(payload, name=name)
        return self._load_generation(name, normalized)

    def _load_generation(
        self,
        name: ModelFamilyName,
        normalized: dict[str, object],
    ) -> ModelFamily:
        members = tuple(
            self._load_member(name, row)
            for row in normalized["members"]
        )
        ensemble = OnlineBootstrapEnsemble(
            members=members,
            bootstrap_seed=normalized["bootstrap_seed"],
            sample_count=normalized["sample_count"],
        )
        core = {key: normalized[key] for key in _MANIFEST_KEYS - {
            "family_model_digest",
            "calibration",
        }}
        family_digest = _canonical_digest(core)
        if family_digest != normalized["family_model_digest"]:
            raise ValueError("family model digest mismatch")

        calibration_path = self.calibration_path(name)
        calibration = normalized["calibration"]
        if _file_digest(calibration_path) != calibration["digest"]:
            raise ValueError("calibration digest mismatch")
        telemetry = CalibrationTelemetry()
        feature_schema = feature_schema_for_family(name)
        if not telemetry.load(
            calibration_path,
            feature_schema=feature_schema,
            model_update_count=ensemble.sample_count,
            model_digest=family_digest,
        ):
            raise ValueError("calibration checkpoint mismatch")
        return ModelFamily(
            name=name,
            ensemble=ensemble,
            calibration=telemetry,
            lineage=normalized["lineage"],
            checkpoint_generation=normalized["generation"],
        )

    def _load_member(
        self,
        name: ModelFamilyName,
        row: dict[str, object],
    ) -> HashedFtrlModel:
        member = HashedFtrlModel(
            feature_schema=feature_schema_for_family(name),
            alpha=self.alpha,
            beta=self.beta,
            l1=self.l1,
            l2=self.l2,
        )
        path = self.member_path(name, row["index"])
        if not member.load(path):
            raise ValueError("invalid member checkpoint")
        if member.checkpoint_digest != row["digest"]:
            raise ValueError("member digest mismatch")
        if member.update_count != row["update_count"]:
            raise ValueError("member update count mismatch")
        return member

    def _validate_manifest(
        self,
        payload: object,
        *,
        name: ModelFamilyName,
    ) -> dict[str, object]:
        feature_schema = feature_schema_for_family(name)
        if not isinstance(payload, dict) or set(payload) != _MANIFEST_KEYS:
            raise ValueError("invalid manifest shape")
        if (
            payload.get("profile") != MANIFEST_PROFILE
            or _exact_int_or_none(payload.get("format_version"))
            != MANIFEST_FORMAT_VERSION
            or payload.get("family") != name.value
            or payload.get("artifact_slug") != name.artifact_slug
            or payload.get("feature_schema_contract")
            != feature_schema.contract
            or _exact_int_or_none(payload.get("feature_schema_version"))
            != feature_schema.version
            or payload.get("feature_schema_digest") != feature_schema.digest
            or _exact_int_or_none(payload.get("ftrl_state_format_version"))
            != FTRL_STATE_FORMAT_VERSION
            or payload.get("calibration_contract") != CALIBRATION_CONTRACT
            or payload.get("bootstrap_contract") != BOOTSTRAP_CONTRACT
            or _exact_int_or_none(payload.get("member_count"))
            != self.member_count
        ):
            raise ValueError("incompatible manifest contract")

        generation = _positive_int(payload.get("generation"), name="generation")
        sample_count = _nonnegative_int(payload.get("sample_count"), name="sample count")
        lineage = _bounded_text(payload.get("lineage"), name="lineage", max_bytes=128)
        bootstrap_seed = _bounded_text(
            payload.get("bootstrap_seed"),
            name="bootstrap seed",
            max_bytes=256,
        )
        hyperparameters = _decode_hyperparameters(payload.get("hyperparameters"))
        if hyperparameters != self._hyperparameters:
            raise ValueError("checkpoint hyperparameters do not match store")

        raw_members = payload.get("members")
        if not isinstance(raw_members, list) or len(raw_members) != self.member_count:
            raise ValueError("invalid manifest members")
        members: list[dict[str, object]] = []
        for index, raw in enumerate(raw_members):
            if not isinstance(raw, dict) or set(raw) != _MEMBER_KEYS:
                raise ValueError("invalid member manifest")
            if _exact_int_or_none(raw.get("index")) != index:
                raise ValueError("member indices must be contiguous")
            expected_path = self.member_path(name, index)
            if raw.get("filename") != expected_path.name:
                raise ValueError("unexpected member filename")
            update_count = _nonnegative_int(
                raw.get("update_count"),
                name="member update count",
            )
            if update_count > sample_count:
                raise ValueError("member updates exceed family samples")
            members.append(
                {
                    "index": index,
                    "filename": expected_path.name,
                    "digest": _digest(raw.get("digest")),
                    "update_count": update_count,
                }
            )

        raw_calibration = payload.get("calibration")
        calibration_path = self.calibration_path(name)
        if (
            not isinstance(raw_calibration, dict)
            or set(raw_calibration) != _CALIBRATION_KEYS
            or raw_calibration.get("filename") != calibration_path.name
        ):
            raise ValueError("invalid calibration manifest")
        calibration = {
            "filename": calibration_path.name,
            "digest": _digest(raw_calibration.get("digest")),
        }
        return {
            "profile": MANIFEST_PROFILE,
            "format_version": MANIFEST_FORMAT_VERSION,
            "family": name.value,
            "artifact_slug": name.artifact_slug,
            "generation": generation,
            "lineage": lineage,
            "feature_schema_contract": feature_schema.contract,
            "feature_schema_version": feature_schema.version,
            "feature_schema_digest": feature_schema.digest,
            "ftrl_state_format_version": FTRL_STATE_FORMAT_VERSION,
            "calibration_contract": CALIBRATION_CONTRACT,
            "bootstrap_contract": BOOTSTRAP_CONTRACT,
            "bootstrap_seed": bootstrap_seed,
            "sample_count": sample_count,
            "member_count": self.member_count,
            "hyperparameters": _hyperparameter_payload(hyperparameters),
            "members": members,
            "family_model_digest": _digest(payload.get("family_model_digest")),
            "calibration": calibration,
        }


def _read_manifest(path: Path) -> object:
    blob = path.read_bytes()
    if len(blob) > _MAX_MANIFEST_BYTES:
        raise ValueError("manifest is too large")
    try:
        return strict_json_loads(blob)
    except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
        raise ValueError("invalid checkpoint manifest JSON") from exc


def _is_unavailable_manifest(
    payload: object,
    *,
    name: ModelFamilyName,
) -> bool:
    return (
        isinstance(payload, dict)
        and set(payload) == _UNAVAILABLE_MANIFEST_KEYS
        and payload.get("profile") == MANIFEST_PROFILE
        and _exact_int_or_none(payload.get("format_version"))
        == MANIFEST_FORMAT_VERSION
        and payload.get("family") == name.value
        and payload.get("artifact_slug") == name.artifact_slug
        and payload.get("state") == _UNAVAILABLE_STATE
    )


def _summary(
    payload: dict[str, object],
    *,
    path: Path,
    family: ModelFamilyName,
) -> FamilyCheckpointManifest:
    members = payload["members"]
    calibration = payload["calibration"]
    assert isinstance(members, list) and isinstance(calibration, dict)
    return FamilyCheckpointManifest(
        family=family,
        generation=int(payload["generation"]),
        lineage=str(payload["lineage"]),
        feature_schema_contract=str(payload["feature_schema_contract"]),
        feature_schema_version=int(payload["feature_schema_version"]),
        feature_schema_digest=str(payload["feature_schema_digest"]),
        ftrl_state_format_version=int(payload["ftrl_state_format_version"]),
        calibration_contract=str(payload["calibration_contract"]),
        bootstrap_seed=str(payload["bootstrap_seed"]),
        sample_count=int(payload["sample_count"]),
        member_update_counts=tuple(int(row["update_count"]) for row in members),
        family_model_digest=str(payload["family_model_digest"]),
        calibration_digest=str(calibration["digest"]),
        path=path,
    )


def _canonical_digest(payload: dict[str, object]) -> str:
    blob = json.dumps(
        payload,
        ensure_ascii=True,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("ascii")
    return hashlib.sha256(b"aichiver-family-model-v2\0" + blob).hexdigest()


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _decode_hyperparameters(value: object) -> tuple[float, float, float, float]:
    if not isinstance(value, dict) or set(value) != _HYPERPARAMETER_KEYS:
        raise ValueError("invalid hyperparameter manifest")
    return (
        _hyperparameter(value.get("alpha"), name="alpha", positive=True),
        _hyperparameter(value.get("beta"), name="beta"),
        _hyperparameter(value.get("l1"), name="l1"),
        _hyperparameter(value.get("l2"), name="l2"),
    )


def _hyperparameter_payload(
    values: tuple[float, float, float, float],
) -> dict[str, float]:
    return dict(zip(("alpha", "beta", "l1", "l2"), values, strict=True))


def _member_hyperparameters(model: HashedFtrlModel) -> tuple[float, float, float, float]:
    return model.alpha, model.beta, model.l1, model.l2


def _hyperparameter(value: object, *, name: str, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number")
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0.0 or (positive and parsed <= 0.0):
        qualifier = "positive" if positive else "non-negative"
        raise ValueError(f"{name} must be finite and {qualifier}")
    return parsed


def _family_name(value: object) -> ModelFamilyName:
    if not isinstance(value, ModelFamilyName):
        raise TypeError("name must be a ModelFamilyName")
    return value


def _bounded_text(value: object, *, name: str, max_bytes: int) -> str:
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > max_bytes:
        raise ValueError(f"{name} must be 1..{max_bytes} UTF-8 bytes")
    return value


def _digest(value: object) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError("expected a lowercase SHA-256 digest")
    return value


def _nonnegative_int(value: object, *, name: str) -> int:
    parsed = _exact_int_or_none(value)
    if parsed is None or parsed < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return parsed


def _positive_int(value: object, *, name: str) -> int:
    parsed = _nonnegative_int(value, name=name)
    if parsed == 0:
        raise ValueError(f"{name} must be positive")
    return parsed


__all__ = [
    "MANIFEST_FORMAT_VERSION",
    "MANIFEST_PROFILE",
    "FamilyCheckpointManifest",
    "FamilyCheckpointStore",
    "FamilyCheckpointUnavailable",
]
