"""Thin aichiver binding over migagent.cgroup Linux cgroup v2 containment."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from migagent import CgroupContainment, CgroupError, CgroupUnit, cleanup_deadline

AUTHORING_CGROUP_OWNER_PATTERN = r"(?:p(?:0|-?[1-9][0-9]*)|discovery)"

AuthoringProcessResourceError = CgroupError


def authoring_cgroup_owner(package_id: int | None) -> str:
    return "discovery" if package_id is None else f"p{package_id}"


def authoring_cgroup_containment(
    root: str | Path | Callable[[Mapping[str, Any] | None], str | Path | None] | None = None,
    *,
    owner_fn: Callable[[Mapping[str, Any] | None], str | None] | None = None,
) -> CgroupContainment:
    return CgroupContainment(
        root,
        prefix="authoring",
        owner_fn=owner_fn,
        owner_pattern=AUTHORING_CGROUP_OWNER_PATTERN,
        owner_required=True,
    )


class AuthoringProcessResources(CgroupUnit):
    """One cgroup leaf owned by an authoring or preview command."""

    @classmethod
    def create(
        cls, delegated_root: str | Path, *, package_id: int | None
    ) -> AuthoringProcessResources:
        unit = authoring_cgroup_containment(delegated_root).create(
            authoring_cgroup_owner(package_id)
        )
        return cls(unit.path)


def settle_all_authoring_cgroups(delegated_root: str | Path, *, deadline: float) -> int:
    """Recover abandoned authoring/preview cgroups after acquiring coordinator leadership."""
    return authoring_cgroup_containment(delegated_root).settle_all(deadline=deadline)


__all__ = [
    "AUTHORING_CGROUP_OWNER_PATTERN",
    "AuthoringProcessResourceError",
    "AuthoringProcessResources",
    "authoring_cgroup_containment",
    "authoring_cgroup_owner",
    "cleanup_deadline",
    "settle_all_authoring_cgroups",
]
