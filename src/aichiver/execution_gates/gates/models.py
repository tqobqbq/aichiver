"""Value objects shared by execution-gate backends."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Mapping, Self

from aichiver.integer_limits import (
    validate_nonzero_signed_int32,
    validate_signed_int32,
)


class GateMode(StrEnum):
    SHARED = "shared"
    EXCLUSIVE = "exclusive"


class GateKind(StrEnum):
    GLOBAL_EXECUTION = "global_execution"
    PACKAGE_GENERATION = "package_generation"


@dataclass(frozen=True, slots=True)
class GateFence:
    epoch: int
    backend_pid: int

    def __post_init__(self) -> None:
        if (
            isinstance(self.epoch, bool)
            or not isinstance(self.epoch, int)
            or self.epoch <= 0
        ):
            raise ValueError("gate fence epoch must be a positive integer")
        if (
            isinstance(self.backend_pid, bool)
            or not isinstance(self.backend_pid, int)
            or self.backend_pid < 0
        ):
            raise ValueError("gate fence backend pid must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class GateKey:
    """A collision-free logical gate identity."""

    kind: GateKind
    package_id: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, GateKind):
            raise TypeError("gate kind must be a GateKind")
        if self.kind is GateKind.GLOBAL_EXECUTION:
            if self.package_id is not None:
                raise ValueError("the global execution gate has no package id")
            return
        validate_signed_int32(
            self.package_id,
            label="package generation gate package id",
        )

    @classmethod
    def global_execution(cls) -> Self:
        return cls(GateKind.GLOBAL_EXECUTION)

    @classmethod
    def package_generation(cls, package_id: int) -> Self:
        return cls(GateKind.PACKAGE_GENERATION, package_id)


GLOBAL_EXECUTION_GATE = GateKey.global_execution()


@dataclass(frozen=True, slots=True)
class DataTransactionFence:
    """Ordered advisory-lock plan for one project data transaction."""

    global_mode: GateMode
    package_modes: tuple[tuple[int, GateMode], ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.global_mode, GateMode):
            raise TypeError("data transaction global mode must be a GateMode")
        previous: int | None = None
        for item in self.package_modes:
            if not isinstance(item, tuple) or len(item) != 2:
                raise TypeError("data transaction package fences must be pairs")
            package_id, mode = item
            GateKey.package_generation(package_id)
            if not isinstance(mode, GateMode):
                raise TypeError("data transaction package mode must be a GateMode")
            if previous is not None and package_id <= previous:
                raise ValueError(
                    "data transaction package fences must be unique and ordered"
                )
            previous = package_id

    @property
    def locks(self) -> tuple[tuple[GateKey, GateMode], ...]:
        return (
            (GLOBAL_EXECUTION_GATE, self.global_mode),
            *tuple(
                (GateKey.package_generation(package_id), mode)
                for package_id, mode in self.package_modes
            ),
        )

    @classmethod
    def project(cls) -> Self:
        return cls(GateMode.SHARED)

    @classmethod
    def router(cls, package_id: int) -> Self:
        GateKey.package_generation(package_id)
        return cls(GateMode.SHARED, ((package_id, GateMode.SHARED),))

    @classmethod
    def validation(cls) -> Self:
        return cls(GateMode.EXCLUSIVE)

    @classmethod
    def activation(cls, package_id: int) -> Self:
        validate_nonzero_signed_int32(package_id, label="activation package id")
        return cls(GateMode.EXCLUSIVE, ((package_id, GateMode.EXCLUSIVE),))

    @classmethod
    def package_write(cls, package_ids: object) -> Self:
        if isinstance(package_ids, (str, bytes)):
            raise TypeError("package fence ids must be an iterable of integers")
        try:
            normalized = tuple(sorted(set(package_ids)))  # type: ignore[arg-type]
        except TypeError as exc:
            raise TypeError(
                "package fence ids must be an iterable of integers"
            ) from exc
        for package_id in normalized:
            GateKey.package_generation(package_id)
        return cls(
            GateMode.SHARED,
            tuple((package_id, GateMode.EXCLUSIVE) for package_id in normalized),
        )

    def as_wire(self) -> dict[str, object]:
        return {
            "global_mode": self.global_mode.value,
            "packages": [
                {"package_id": package_id, "mode": mode.value}
                for package_id, mode in self.package_modes
            ],
        }

    @classmethod
    def from_wire(cls, value: object) -> Self:
        if not isinstance(value, Mapping) or set(value) != {
            "global_mode",
            "packages",
        }:
            raise ValueError("data transaction fence payload is invalid")
        raw_packages = value["packages"]
        if not isinstance(raw_packages, list):
            raise ValueError("data transaction package fence payload is invalid")
        packages: list[tuple[int, GateMode]] = []
        try:
            global_mode = GateMode(value["global_mode"])
            for item in raw_packages:
                if not isinstance(item, Mapping) or set(item) != {
                    "package_id",
                    "mode",
                }:
                    raise ValueError
                package_id = item["package_id"]
                if isinstance(package_id, bool) or not isinstance(package_id, int):
                    raise ValueError
                packages.append((package_id, GateMode(item["mode"])))
        except (TypeError, ValueError) as exc:
            raise ValueError("data transaction fence payload is invalid") from exc
        return cls(global_mode, tuple(packages))


__all__ = [
    "DataTransactionFence",
    "GLOBAL_EXECUTION_GATE",
    "GateFence",
    "GateKey",
    "GateKind",
    "GateMode",
]
