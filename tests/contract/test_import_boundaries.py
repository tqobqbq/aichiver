from __future__ import annotations

from tests.contract.import_graph import import_edges


EXPECTED_BOUNDARY_DEBT: set[tuple[str, str, str, str, str]] = set()


def test_cross_plane_boundary_debt_is_exact_and_cannot_grow() -> None:
    violations: set[tuple[str, str, str, str, str]] = set()
    for source, imported_modules in import_edges().items():
        source_owner = _owner(source)
        for target in imported_modules:
            target_owner = _owner(target)
            work_package = _forbidden_work_package(
                source_owner,
                target_owner,
                target,
            )
            if work_package is not None:
                violations.add(
                    (
                        source,
                        target,
                        source_owner or "",
                        target_owner or "",
                        work_package,
                    )
                )

    assert violations == EXPECTED_BOUNDARY_DEBT


def test_non_composition_modules_do_not_join_all_three_planes() -> None:
    violations: dict[str, tuple[str, ...]] = {}
    for source, targets in import_edges().items():
        if source.startswith("aichiver.composition"):
            continue
        planes = {_plane(target) for target in targets} - {None}
        if planes == {"execution", "learning", "authoring"}:
            violations[source] = tuple(sorted(planes))

    assert violations == {}


def test_api_uses_facades_instead_of_composition_or_site_ai_implementations() -> None:
    edges = import_edges()
    forbidden_route_prefixes = (
        "aichiver.site_ai.package",
        "aichiver.site_ai.source",
        "aichiver.site_ai.workflow",
        "aichiver.site_ai.runtime.protocol",
        "aichiver.site_ai.runtime.worker",
    )
    violations = sorted(
        (source, target)
        for source, targets in edges.items()
        if source.startswith("aichiver.api")
        for target in targets
        if target.startswith("aichiver.composition")
        or (
            source.startswith("aichiver.api.routes")
            and target.startswith(forbidden_route_prefixes)
        )
    )

    assert violations == []


def test_every_plane_module_has_the_same_boundary_owner() -> None:
    mismatches = {
        module: (plane, _owner(module))
        for module in import_edges()
        if (plane := _plane(module)) is not None and _owner(module) != plane
    }

    assert mismatches == {}


def _forbidden_work_package(
    source_owner: str | None,
    target_owner: str | None,
    target: str,
) -> str | None:
    if source_owner == "execution" and target_owner in {"authoring", "learning"}:
        return "WP-03"
    if source_owner == "execution" and target_owner == "application":
        return "WP-12A"
    if source_owner == "execution" and target_owner == "workflow":
        return "WP-12E"
    if source_owner == "learning" and target.startswith("aichiver.site_ai"):
        return "WP-05B"
    if source_owner == "source" and target_owner == "workflow":
        return "WP-12D"
    if source_owner == "workflow" and target_owner in {"authoring", "application"}:
        return "WP-12E"
    if source_owner == "authoring" and target_owner == "learning":
        return "WP-01"
    if source_owner == "package" and target_owner in {
        "source",
        "workflow",
        "execution",
        "authoring",
    }:
        return "WP-08"
    if source_owner == "db" and target_owner in {
        "api",
        "application",
        "learning",
        "workflow",
    }:
        return "WP-14C"
    return None


def _owner(module: str) -> str | None:
    if module.startswith("aichiver.site_ai.runtime.governance"):
        return "governance"
    if module.startswith(
        (
            "aichiver.capture",
            "aichiver.execution_gates",
            "aichiver.replay",
            "aichiver.site_ai.runtime",
            "aichiver.application.archive",
            "aichiver.application.execution",
        )
    ):
        return "execution"
    if module.startswith(
        (
            "aichiver.learning",
            "aichiver.application.learning",
        )
    ):
        return "learning"
    if module.startswith("aichiver.site_ai.authoring"):
        return "authoring"
    if module.startswith("aichiver.site_ai.source"):
        return "source"
    if module.startswith("aichiver.site_ai.workflow"):
        return "workflow"
    if module.startswith("aichiver.site_ai.package"):
        return "package"
    if module.startswith("aichiver.db"):
        return "db"
    if module.startswith("aichiver.api"):
        return "api"
    if module.startswith("aichiver.application"):
        return "application"
    return None


def _plane(module: str) -> str | None:
    if module.startswith("aichiver.site_ai.runtime.governance"):
        return "governance"
    if module.startswith(
        (
            "aichiver.capture",
            "aichiver.execution_gates",
            "aichiver.replay",
            "aichiver.site_ai.runtime",
            "aichiver.application.archive",
            "aichiver.application.execution",
        )
    ):
        return "execution"
    if module.startswith(("aichiver.learning", "aichiver.application.learning")):
        return "learning"
    if module.startswith("aichiver.site_ai.authoring"):
        return "authoring"
    return None
