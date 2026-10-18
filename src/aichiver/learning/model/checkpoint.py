"""One atomically replaced checkpoint file per learning model family.

The first line is a header holding the family contract and summary, so status
reads never parse model state; the second line holds that state.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from aichiver.infra.durable_fs import atomic_replace_bytes
from aichiver.learning.model.calibration import CalibrationTelemetry
from aichiver.learning.model.ensemble import (
    BOOTSTRAP_CONTRACT,
    DEFAULT_MEMBER_COUNT,
    OnlineBootstrapEnsemble,
)
from aichiver.learning.model.families import (
    CALIBRATION_CONTRACT,
    ModelFamily,
    ModelFamilyName,
    create_model_family,
    feature_schema_for_family,
)
from aichiver.learning.model.ftrl import (
    DEFAULT_ALPHA, DEFAULT_BETA, DEFAULT_L1, DEFAULT_L2, SparseFtrlModel,
)
from aichiver.learning.model.softmax import SparseSoftmaxFtrlModel


PROFILE = "aichiver-learning-family-checkpoint"
FORMAT_VERSION = 6
@dataclass(frozen=True, slots=True)
class FamilyCheckpointSummary:
    """Header facts of one committed family checkpoint."""

    family: ModelFamilyName
    lineage: str
    feature_schema_contract: str
    feature_schema_version: int
    calibration_contract: str
    bootstrap_phase: int
    sample_count: int
    member_update_counts: tuple[int, ...]
    independent_updates: int
    soft_updates: int
    class_count: int
    feature_count: int
    feature_bytes: int
    max_features: int
    max_feature_bytes: int


@dataclass(frozen=True, slots=True)
class FamilyCheckpointStore:
    """Keep each family in ``<directory>/<artifact-slug>.json``.

    Callers serialize saves; the coordinator learning runtime is the only
    production writer.
    """

    directory: Path

    def path(self, name: ModelFamilyName) -> Path:
        return self.directory / f"{name.artifact_slug}.json"

    def save_family(self, family: ModelFamily) -> FamilyCheckpointSummary:
        with family.serialization_guard():
            header = _header(family)
            state = {
                "members": [
                    [_coordinate_state(coordinate) for coordinate in member.coordinates]
                    for member in family.ensemble.members
                ],
                "feature_order": list(family.ensemble.feature_order),
                "calibration": family.calibration.payload(),
            }
        self.directory.mkdir(parents=True, exist_ok=True)
        atomic_replace_bytes(
            self.path(family.name),
            _json_line(header) + _json_line(state),
            mode=0o600,
        )
        return _summary(header)

    def load_family(self, name: ModelFamilyName) -> ModelFamily:
        """Restore the committed family; a missing or unusable file starts fresh."""

        fresh = create_model_family(name)
        try:
            with self.path(name).open("rb") as file:
                header = _compatible_header(file, name)
                state = json.loads(file.read())
            return _restore(fresh, header, state)
        except (OSError, ValueError, TypeError, KeyError):
            return fresh

    def read_summary(self, name: ModelFamilyName) -> FamilyCheckpointSummary | None:
        """Read one header without model state; ``None`` if never committed."""

        try:
            with self.path(name).open("rb") as file:
                return _summary(_compatible_header(file, name))
        except FileNotFoundError:
            return None

    def delete_family(self, name: ModelFamilyName) -> None:
        self.path(name).unlink(missing_ok=True)


def _header(family: ModelFamily) -> dict[str, object]:
    ensemble = family.ensemble
    member = ensemble.members[0].coordinates[0]
    return {
        "profile": PROFILE,
        "format_version": FORMAT_VERSION,
        "family": family.name.value,
        "feature_schema": ensemble.feature_schema.payload(),
        "calibration_contract": CALIBRATION_CONTRACT,
        "bootstrap_contract": BOOTSTRAP_CONTRACT,
        "hyperparameters": [member.alpha, member.beta, member.l1, member.l2],
        "member_count": ensemble.member_count,
        "class_count": ensemble.class_count,
        "max_features": ensemble.max_features,
        "max_feature_bytes": ensemble.max_feature_bytes,
        "lineage": family.lineage,
        "bootstrap_phase": ensemble.bootstrap_phase,
        "sample_count": ensemble.sample_count,
        "member_update_counts": list(ensemble.member_update_counts),
        "independent_updates": family.calibration.independent_updates,
        "soft_updates": family.calibration.soft_updates,
        "feature_count": ensemble.feature_count,
        "feature_bytes": ensemble.feature_bytes,
    }


def _coordinate_state(member: SparseFtrlModel) -> dict[str, object]:
    indices = sorted(
        member.z.keys() | member.n.keys() | member.feature_observations.keys()
    )
    return {
        "correct_count": member.correct_count,
        "independent_count": member.independent_count,
        "absolute_error_sum": member.absolute_error_sum,
        "records": [
            [
                index,
                member.z.get(index, 0.0),
                member.n.get(index, 0.0),
                member.feature_observations.get(index, 0),
            ]
            for index in indices
        ],
    }


def _json_line(value: dict[str, object]) -> bytes:
    text = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return text.encode("ascii") + b"\n"


def _compatible_header(file: BinaryIO, name: ModelFamilyName) -> dict[str, object]:
    header = json.loads(file.readline())
    expected = {
        "profile": PROFILE,
        "format_version": FORMAT_VERSION,
        "family": name.value,
        "feature_schema": feature_schema_for_family(name).payload(),
        "calibration_contract": CALIBRATION_CONTRACT,
        "bootstrap_contract": BOOTSTRAP_CONTRACT,
        "hyperparameters": [DEFAULT_ALPHA, DEFAULT_BETA, DEFAULT_L1, DEFAULT_L2],
        "member_count": DEFAULT_MEMBER_COUNT,
        "class_count": 1 if name is ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION else 3,
    }
    if any(header[key] != value for key, value in expected.items()):
        raise ValueError("checkpoint contract does not match the current family")
    return header


def _restore(
    fresh: ModelFamily,
    header: dict[str, object],
    state: dict[str, object],
) -> ModelFamily:
    template = fresh.ensemble.members[0].coordinates[0]
    members = []
    for update_count, member_states in zip(
        header["member_update_counts"],
        state["members"],
        strict=True,
    ):
        coordinates = []
        if len(member_states) != fresh.ensemble.class_count:
            raise ValueError("checkpoint class count does not match family")
        for member in member_states:
            z: dict[int, float] = {}
            n: dict[int, float] = {}
            observations: dict[int, int] = {}
            for index, z_value, n_value, observed in member["records"]:
                z[index] = z_value
                n[index] = n_value
                if observed:
                    observations[index] = observed
            coordinates.append(
                SparseFtrlModel(
                    feature_schema=template.feature_schema,
                    alpha=template.alpha,
                    beta=template.beta,
                    l1=template.l1,
                    l2=template.l2,
                    z=z,
                    n=n,
                    feature_observations=observations,
                    update_count=update_count,
                    independent_count=member["independent_count"],
                    correct_count=member["correct_count"],
                    absolute_error_sum=member["absolute_error_sum"],
                )
            )
        members.append(
            coordinates[0] if len(coordinates) == 1 else SparseSoftmaxFtrlModel(tuple(coordinates))
        )
    if len(members) != header["member_count"]:
        raise ValueError("checkpoint member count does not match header")
    return ModelFamily(
        name=fresh.name,
        ensemble=OnlineBootstrapEnsemble(
            members=tuple(members),
            bootstrap_phase=header["bootstrap_phase"],
            sample_count=header["sample_count"],
            max_features=header["max_features"],
            max_feature_bytes=header["max_feature_bytes"],
            feature_order=dict.fromkeys(state["feature_order"]),
        ),
        calibration=CalibrationTelemetry.from_payload(state["calibration"]),
        lineage=header["lineage"],
    )


def _summary(header: dict[str, object]) -> FamilyCheckpointSummary:
    schema = header["feature_schema"]
    return FamilyCheckpointSummary(
        family=ModelFamilyName(header["family"]),
        lineage=header["lineage"],
        feature_schema_contract=schema["contract"],
        feature_schema_version=schema["version"],
        calibration_contract=header["calibration_contract"],
        bootstrap_phase=header["bootstrap_phase"],
        sample_count=header["sample_count"],
        member_update_counts=tuple(header["member_update_counts"]),
        independent_updates=header["independent_updates"],
        soft_updates=header["soft_updates"],
        class_count=header["class_count"],
        feature_count=header["feature_count"],
        feature_bytes=header["feature_bytes"],
        max_features=header["max_features"],
        max_feature_bytes=header["max_feature_bytes"],
    )


__all__ = [
    "FORMAT_VERSION",
    "PROFILE",
    "FamilyCheckpointStore",
    "FamilyCheckpointSummary",
]
