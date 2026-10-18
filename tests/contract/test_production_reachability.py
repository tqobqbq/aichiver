"""Every application module must be reachable from a production entry point."""

from __future__ import annotations

import ast
import re

from tests.contract.import_graph import ROOT, SourceModule, import_edges, source_modules


# Executed by file path (``python .../exec_in_cgroup.py``), never imported.
_PATH_EXECUTED = frozenset({"aichiver.infra.process.exec_in_cgroup"})
_DOTTED_REFERENCE = re.compile(
    r"((?:aichiver|site_package_sdk)(?:\.[A-Za-z_][A-Za-z0-9_]*)+)(?::[A-Za-z_][A-Za-z0-9_]*)?"
)


def test_every_application_module_is_reachable_from_production() -> None:
    modules = source_modules()
    edges = {
        name: targets | _string_references(modules[name], modules)
        for name, targets in import_edges(modules).items()
    }
    reached: set[str] = set()
    pending = list(_roots(modules))
    while pending:
        module = pending.pop()
        if module in reached:
            continue
        reached.add(module)
        pending.extend(edges[module])
        pending.extend(_parent_packages(module, modules))

    unreachable = sorted(
        name
        for name in modules
        if name and name not in reached and not _is_public_sdk(name)
    )
    assert unreachable == []


def _roots(modules: dict[str, SourceModule]) -> set[str]:
    roots = {"aichiver.main", "aichiver.app", *_PATH_EXECUTED}
    # The SDK is the stable package namespace: its public modules are entry
    # points by contract, so only private SDK helpers must be reached.
    roots.update(name for name in modules if _is_public_sdk(name))
    for pattern in (
        "migrations/**/*.py",
        "scripts/site_packages/0/*.py",
        "scripts/site_ai_authoring_*_tool.py",
    ):
        for path in sorted(ROOT.glob(pattern)):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            roots.update(_referenced_modules(tree, modules))
    return roots


def _string_references(
    module: SourceModule,
    modules: dict[str, SourceModule],
) -> frozenset[str]:
    tree = ast.parse(module.path.read_text(encoding="utf-8"), filename=str(module.path))
    return frozenset(
        name
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        for name in _dotted_modules(node.value, modules)
    )


def _referenced_modules(tree: ast.AST, modules: dict[str, SourceModule]) -> set[str]:
    referenced: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names = [node.value]
        else:
            continue
        for name in names:
            referenced.update(_dotted_modules(name, modules))
    return referenced


def _dotted_modules(value: str, modules: dict[str, SourceModule]) -> set[str]:
    match = _DOTTED_REFERENCE.fullmatch(value)
    if match is None:
        return set()
    candidate = match.group(1)
    while candidate and candidate not in modules:
        candidate = candidate.rpartition(".")[0]
    return {candidate} if candidate else set()


def _parent_packages(module: str, modules: dict[str, SourceModule]) -> list[str]:
    parts = module.split(".")
    return [
        parent
        for index in range(1, len(parts))
        if (parent := ".".join(parts[:index])) in modules
    ]


def _is_public_sdk(name: str) -> bool:
    parts = name.split(".")
    return parts[0] == "site_package_sdk" and not any(
        part.startswith("_") for part in parts[1:]
    )
