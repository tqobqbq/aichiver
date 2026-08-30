from __future__ import annotations

import ast

from tests.contract.import_graph import (
    import_edges,
    source_modules,
    strongly_connected_components,
)


EXPECTED_SCC_DEBT: set[frozenset[str]] = set()

def test_static_import_scc_debt_is_exact_and_cannot_grow_silently() -> None:
    components = strongly_connected_components(import_edges())
    actual = {frozenset(component) for component in components if len(component) > 1}

    assert actual == EXPECTED_SCC_DEBT


def test_internal_leaves_do_not_import_their_own_package_roots() -> None:
    violations: list[tuple[str, str]] = []
    for source, targets in import_edges().items():
        source_parts = source.split(".")
        ancestors = {
            ".".join(source_parts[:index])
            for index in range(1, len(source_parts))
        }
        violations.extend(
            (source, target) for target in targets if target in ancestors
        )

    assert sorted(violations) == []


def test_dynamic_import_targets_are_explicit_and_owned() -> None:
    calls: list[tuple[str, str]] = []
    for module_name, source in source_modules().items():
        tree = ast.parse(
            source.path.read_text(encoding="utf-8"),
            filename=str(source.path),
        )
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            function = node.func
            if (
                isinstance(function, ast.Attribute)
                and isinstance(function.value, ast.Name)
                and function.value.id == "importlib"
                and function.attr == "import_module"
            ):
                argument = ast.unparse(node.args[0]) if node.args else ""
                calls.append((module_name, argument))
            elif isinstance(function, ast.Name) and function.id in {
                "__import__",
                "import_module",
            }:
                argument = ast.unparse(node.args[0]) if node.args else ""
                calls.append((module_name, argument))

    assert calls == [
        (
            "aichiver.site_ai.authoring.process.lock_guard",
            "'aichiver.site_ai.authoring.process.resources'",
        ),
        ("aichiver.site_ai.runtime.worker", "module_name"),
    ]

    worker = source_modules()["aichiver.site_ai.runtime.worker"]
    tree = ast.parse(worker.path.read_text(encoding="utf-8"))
    worker_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "TrustedPackageWorker"
    )
    constructor = next(
        node
        for node in worker_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    target_index = [
        argument.arg for argument in constructor.args.kwonlyargs
    ].index("target")
    target_default = constructor.args.kw_defaults[target_index]
    assert target_default is not None
    assert ast.literal_eval(target_default) == (
        "aichiver.composition.execution_worker_entrypoint:"
        "dispatch_execution_envelope"
    )


def test_execution_operation_graph_has_no_governance_capabilities() -> None:
    edges = import_edges()
    execution_modules = {
        "aichiver.site_ai.runtime.operation_graph",
        "aichiver.site_ai.runtime.production",
        "aichiver.site_ai.runtime.snapshots",
    }
    forbidden_prefixes = (
        "aichiver.site_ai.runtime.governance",
        "aichiver.site_ai.source.workspaces",
    )

    violations = sorted(
        (module, imported)
        for module in execution_modules
        for imported in edges[module]
        if imported.startswith(forbidden_prefixes)
    )

    assert violations == []
    assert "aichiver.site_ai.runtime.production" not in edges[
        "aichiver.site_ai.runtime.governance"
    ]


def test_execution_child_transitively_cannot_reach_governance_writers() -> None:
    edges = import_edges()
    root = "aichiver.site_ai.runtime.execution_entrypoint"
    reachable: set[str] = set()
    pending = [root]
    while pending:
        module = pending.pop()
        for target in edges[module]:
            if target not in reachable:
                reachable.add(target)
                pending.append(target)

    forbidden_prefixes = (
        "aichiver.site_ai.authoring",
        "aichiver.site_ai.runtime.governance",
        "aichiver.site_ai.source.workspaces",
        "aichiver.site_ai.workflow",
    )
    assert sorted(
        module
        for module in reachable
        if module.startswith(forbidden_prefixes)
    ) == []


def test_runtime_operation_graphs_cannot_reach_workflow_implementation() -> None:
    edges = import_edges()
    roots = (
        "aichiver.site_ai.runtime.execution_entrypoint",
        "aichiver.site_ai.runtime.governance_entrypoint",
    )
    violations: dict[str, tuple[str, ...]] = {}
    for root in roots:
        reachable: set[str] = set()
        pending = [root]
        while pending:
            module = pending.pop()
            for target in edges[module]:
                if target not in reachable:
                    reachable.add(target)
                    pending.append(target)
        workflow_modules = tuple(
            sorted(
                module
                for module in reachable
                if module.startswith("aichiver.site_ai.workflow")
            )
        )
        if workflow_modules:
            violations[root] = workflow_modules

    assert violations == {}
