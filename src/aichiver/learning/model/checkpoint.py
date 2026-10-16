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
    OnlineBootstrapEnsemble,
)
from aichiver.learning.model.families import (
    CALIBRATION_CONTRACT,
    ModelFamily,
    ModelFamilyName,
    create_model_family,
)
from aichiver.learning.model.ftrl import SparseFtrlModel


PROFILE = "aichiver-learning-family-checkpoint"
FORMAT_VERSION = 4
# Header fields a checkpoint must share with a fresh family to be restored.
_CONTRACT_FIELDS = (
    "profile",
    "format_version",
    "family",
    "feature_schema",
    "calibration_contract",
    "bootstrap_contract",
    "hyperparameters",
    "member_count",
)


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
                    _member_state(member) for member in family.ensemble.members
                ],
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
                header = _compatible_header(file, fresh)
                state = json.loads(file.read())
            return _restore(fresh, header, state)
        except (OSError, ValueError, TypeError, KeyError):
            return fresh

    def read_summary(self, name: ModelFamilyName) -> FamilyCheckpointSummary | None:
        """Read one header without model state; ``None`` if never committed."""

        try:
            with self.path(name).open("rb") as file:
                return _summary(_compatible_header(file, create_model_family(name)))
        except FileNotFoundError:
            return None

    def delete_family(self, name: ModelFamilyName) -> None:
        self.path(name).unlink(missing_ok=True)


def _header(family: ModelFamily) -> dict[str, object]:
    ensemble = family.ensemble
    member = ensemble.members[0]
    return {
        "profile": PROFILE,
        "format_version": FORMAT_VERSION,
        "family": family.name.value,
        "feature_schema": ensemble.feature_schema.payload(),
        "calibration_contract": CALIBRATION_CONTRACT,
        "bootstrap_contract": BOOTSTRAP_CONTRACT,
        "hyperparameters": [member.alpha, member.beta, member.l1, member.l2],
        "member_count": ensemble.member_count,
        "lineage": family.lineage,
        "bootstrap_phase": ensemble.bootstrap_phase,
        "sample_count": ensemble.sample_count,
        "member_update_counts": list(ensemble.member_update_counts),
    }


def _member_state(member: SparseFtrlModel) -> dict[str, object]:
    indices = sorted(
        member.z.keys() | member.n.keys() | member.feature_observations.keys()
    )
    return {
        "correct_count": member.correct_count,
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


def _compatible_header(file: BinaryIO, fresh: ModelFamily) -> dict[str, object]:
    header = json.loads(file.readline())
    expected = _header(fresh)
    if any(header[key] != expected[key] for key in _CONTRACT_FIELDS):
        raise ValueError("checkpoint contract does not match the current family")
    return header


def _restore(
    fresh: ModelFamily,
    header: dict[str, object],
    state: dict[str, object],
) -> ModelFamily:
    template = fresh.ensemble.members[0]
    members = []
    for update_count, member in zip(
        header["member_update_counts"],
        state["members"],
        strict=True,
    ):
        z: dict[int, float] = {}
        n: dict[int, float] = {}
        observations: dict[int, int] = {}
        for index, z_value, n_value, observed in member["records"]:
            z[index] = z_value
            n[index] = n_value
            observations[index] = observed
        members.append(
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
                correct_count=member["correct_count"],
                absolute_error_sum=member["absolute_error_sum"],
            )
        )
    return ModelFamily(
        name=fresh.name,
        ensemble=OnlineBootstrapEnsemble(
            members=tuple(members),
            bootstrap_phase=header["bootstrap_phase"],
            sample_count=header["sample_count"],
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
    )


__all__ = [
    "FORMAT_VERSION",
    "PROFILE",
    "FamilyCheckpointStore",
    "FamilyCheckpointSummary",
]
