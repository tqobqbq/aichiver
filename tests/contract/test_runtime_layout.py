from __future__ import annotations

import ast

import aichiver.site_ai.runtime.protocol.activation as protocol_activation
import aichiver.site_ai.runtime.protocol.codec as protocol_codec
import aichiver.site_ai.runtime.protocol.contracts as protocol_contracts
import aichiver.site_ai.runtime.protocol.operations as protocol_operations
import aichiver.site_ai.runtime.protocol.results as protocol_results
from tests.contract.import_graph import import_edges, transitive_imports
from tests.contract.repository_structure_support import ROOT, parse_python


def test_runtime_frontend_has_one_canonical_owned_layout() -> None:
    runtime_root = ROOT / "src/aichiver/site_ai/runtime"
    frontend_root = runtime_root / "frontend"

    assert (runtime_root / "frontend.py").exists() is False
    assert {path.name for path in frontend_root.glob("*.py")} == {
        "__init__.py",
        "models.py",
        "repository.py",
        "resolver.py",
        "service.py",
        "storage.py",
    }


def test_runtime_operation_graphs_have_distinct_owned_entrypoints() -> None:
    runtime_root = ROOT / "src/aichiver/site_ai/runtime"
    assert {path.name for path in runtime_root.glob("*.py")} == {
        "__init__.py",
        "dispatch.py",
        "execution_entrypoint.py",
        "governance.py",
        "governance_entrypoint.py",
        "governance_frontend.py",
        "governance_snapshots.py",
        "limits.py",
        "operation_graph.py",
        "package_registry.py",
        "ports.py",
        "private_result.py",
        "production.py",
        "recovery.py",
        "render.py",
        "snapshots.py",
        "validation.py",
        "worker.py",
    }

    edges = import_edges()
    execution_entrypoint = "aichiver.site_ai.runtime.execution_entrypoint"
    governance_entrypoint = "aichiver.site_ai.runtime.governance_entrypoint"
    assert "aichiver.site_ai.runtime.dispatch" in edges[execution_entrypoint]
    assert all(
        not target.startswith(
            (
                "aichiver.site_ai.runtime.governance",
                "aichiver.site_ai.source.workspaces",
                "aichiver.site_ai.workflow",
                "aichiver.site_ai.authoring",
            )
        )
        for target in edges[execution_entrypoint]
    )
    assert edges[governance_entrypoint] == {
        "aichiver.site_ai.runtime.dispatch",
    }

    execution_closure = transitive_imports(execution_entrypoint, edges)
    assert all(
        not module.startswith(
            (
                "aichiver.site_ai.runtime.governance",
                "aichiver.site_ai.source.workspaces",
                "aichiver.site_ai.workflow",
                "aichiver.site_ai.authoring",
            )
        )
        for module in execution_closure
    )

    composition_closure = transitive_imports(
        "aichiver.composition.execution",
        edges,
    )
    assert "aichiver.site_ai.source.workspaces" not in composition_closure
    assert {
        module
        for module in composition_closure
        if module.startswith("aichiver.composition")
    } == {
        "aichiver.composition.coordinator_learning",
        "aichiver.composition.status",
    }
    assert (runtime_root / "production_entrypoint.py").exists() is False
    assert (runtime_root / "errors.py").exists() is False


def test_runtime_protocol_has_one_canonical_owned_layout() -> None:
    protocol_root = ROOT / "src/aichiver/site_ai/runtime/protocol"
    assert {path.name for path in protocol_root.glob("*.py")} == {
        "__init__.py",
        "activation.py",
        "codec.py",
        "contracts.py",
        "failure_kinds.py",
        "operations.py",
        "results.py",
        "services.py",
    }
    init_tree = parse_python(protocol_root / "__init__.py")
    assert len(init_tree.body) == 1
    assert ast.get_docstring(init_tree) is not None

    expected_definitions = {
        "activation.py": {
            "REVIEWABLE_OPERATIONS",
            "activation_baseline_matches_operation",
        },
        "contracts.py": {"OperationCodecError", "OperationKind"},
        "operations.py": {
            "ActivationPrepareOperation",
            "FrontendActionOperation",
            "Operation",
            "OperationEnvelope",
            "PeriodicOperation",
            "ProcessUrlOperation",
            "RenderOperation",
            "ValidationOperation",
            "operation_kind",
        },
        "results.py": {
            "ActivationPrepareCommitted",
            "OperationResult",
            "PeriodicResult",
            "ValidationRolledBack",
        },
        "codec.py": {
            "decode_operation",
            "decode_operation_envelope",
            "decode_operation_result",
            "encode_operation",
            "encode_operation_envelope",
            "encode_operation_result",
        },
    }
    for filename, expected in expected_definitions.items():
        path = protocol_root / filename
        tree = parse_python(path)
        actual = {
            node.name
            for node in tree.body
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and not node.name.startswith("_")
        }
        actual.update(
            node.target.id
            for node in tree.body
            if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and not node.target.id.startswith("_")
        )
        assert actual == expected, filename


def test_runtime_protocol_consumers_import_each_symbol_from_its_owner() -> None:
    module_owners = {
        "aichiver.site_ai.runtime.protocol.activation": {
            "REVIEWABLE_OPERATIONS",
            "activation_baseline_matches_operation",
        },
        "aichiver.site_ai.runtime.protocol.contracts": {
            "OperationCodecError",
            "OperationKind",
        },
        "aichiver.site_ai.runtime.protocol.operations": {
            "ActivationPrepareOperation",
            "FrontendActionOperation",
            "Operation",
            "OperationEnvelope",
            "PeriodicOperation",
            "ProcessUrlOperation",
            "RenderOperation",
            "ValidationOperation",
            "operation_kind",
        },
        "aichiver.site_ai.runtime.protocol.results": {
            "ActivationPrepareCommitted",
            "OperationResult",
            "PeriodicResult",
            "ValidationRolledBack",
        },
        "aichiver.site_ai.runtime.protocol.codec": {
            "decode_operation",
            "decode_operation_envelope",
            "decode_operation_result",
            "encode_operation",
            "encode_operation_envelope",
            "encode_operation_result",
        },
    }
    symbol_owner = {
        symbol: module
        for module, symbols in module_owners.items()
        for symbol in symbols
    }
    violations: list[str] = []
    for source_root in (ROOT / "src", ROOT / "tests"):
        for path in source_root.rglob("*.py"):
            tree = parse_python(path)
            for node in ast.walk(tree):
                if (
                    not isinstance(node, ast.ImportFrom)
                    or node.module not in module_owners
                ):
                    continue
                for alias in node.names:
                    owner = symbol_owner.get(alias.name)
                    if owner is not None and owner != node.module:
                        violations.append(
                            f"{path.relative_to(ROOT)} imports {alias.name} "
                            f"from {node.module}; owner is {owner}"
                        )

    assert violations == []


def test_runtime_protocol_old_reexport_surfaces_do_not_exist() -> None:
    forbidden = {
        protocol_activation: {
            "OP_CHANGE",
            "OP_CREATE",
            "OP_REPAIR",
            "OP_REUSE",
        },
        protocol_operations: {
            "ActivationPrepareCommitted",
            "OperationCodecError",
            "OperationKind",
            "PeriodicResult",
            "ValidationRolledBack",
            "decode_operation",
            "decode_operation_envelope",
            "decode_operation_result",
            "encode_operation",
            "encode_operation_envelope",
            "encode_operation_result",
        },
        protocol_codec: {"OperationCodecError"},
        protocol_contracts: {"operation_kind"},
        protocol_results: {"FrontendActionOperation"},
    }

    assert {
        module.__name__: sorted(name for name in names if hasattr(module, name))
        for module, names in forbidden.items()
        if any(hasattr(module, name) for name in names)
    } == {}


def test_runtime_context_has_one_canonical_owned_layout() -> None:
    runtime_root = ROOT / "src/aichiver/site_ai/runtime"
    context_root = runtime_root / "context"

    for old_leaf in (
        "direct_archive.py",
        "direct_context.py",
        "direct_controls.py",
        "direct_packages.py",
        "direct_urls.py",
    ):
        assert (runtime_root / old_leaf).exists() is False
    assert {path.name for path in context_root.glob("*.py")} == {
        "__init__.py",
        "archive.py",
        "base.py",
        "browser.py",
        "controls.py",
        "factory.py",
        "http.py",
        "packages.py",
        "urls.py",
    }
    context_init = parse_python(context_root / "__init__.py")
    assert len(context_init.body) == 1
    assert ast.get_docstring(context_init) is not None

    package_name = "aichiver.site_ai.runtime.context"
    edges = import_edges()
    leaf_modules = {module for module in edges if module.startswith(f"{package_name}.")}
    assert leaf_modules == {
        f"{package_name}.archive",
        f"{package_name}.base",
        f"{package_name}.browser",
        f"{package_name}.controls",
        f"{package_name}.factory",
        f"{package_name}.http",
        f"{package_name}.packages",
        f"{package_name}.urls",
    }
    assert all(package_name not in edges[module] for module in leaf_modules)


def test_runtime_settlement_has_one_canonical_owned_layout() -> None:
    settlement_root = ROOT / "src/aichiver/site_ai/runtime/settlement"

    assert (settlement_root / "contracts.py").exists() is False
    assert {path.name for path in settlement_root.glob("*.py")} == {
        "__init__.py",
        "activation.py",
        "driver.py",
        "errors.py",
        "frontend.py",
        "models.py",
        "periodic.py",
        "process_url.py",
        "transactions.py",
    }
    settlement_init = parse_python(settlement_root / "__init__.py")
    assert len(settlement_init.body) == 1
    assert ast.get_docstring(settlement_init) is not None

    package_name = "aichiver.site_ai.runtime.settlement"
    edges = import_edges()
    leaf_modules = {module for module in edges if module.startswith(f"{package_name}.")}
    assert leaf_modules == {
        f"{package_name}.activation",
        f"{package_name}.driver",
        f"{package_name}.errors",
        f"{package_name}.frontend",
        f"{package_name}.models",
        f"{package_name}.periodic",
        f"{package_name}.process_url",
        f"{package_name}.transactions",
    }
    assert all(package_name not in edges[module] for module in leaf_modules)
    assert all(
        f"{package_name}.driver" not in edges[module]
        for module in leaf_modules
        if module != f"{package_name}.driver"
    )

    expected_owners = {
        "activation.py": {"settle_activation_prepare"},
        "frontend.py": {"load_render", "require_render_binding"},
        "periodic.py": {
            "apply_periodic_mutation_overlay",
            "apply_periodic_settlement",
            "load_periodic",
            "record_periodic_failure",
            "require_periodic_binding",
            "settle_periodic",
        },
        "process_url.py": {
            "apply_processing_settlement",
            "apply_standard_fetch_failure",
            "apply_standard_fetch_observation",
            "load_process_url",
            "record_deferred_fetch_failure",
            "record_process_url_failure",
            "require_process_binding",
            "settle_process_url",
            "validate_fetch_failure_observation",
            "validate_fetch_observation",
        },
        "transactions.py": {
            "commit_root",
            "independent_session",
            "read_database_project_second",
            "record_failure",
            "rollback_root",
        },
    }
    for filename, expected_functions in expected_owners.items():
        tree = parse_python(settlement_root / filename)
        actual_functions = {
            node.name for node in tree.body if isinstance(node, ast.FunctionDef)
        }
        assert expected_functions <= actual_functions
