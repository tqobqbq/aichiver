from __future__ import annotations

import ast

from tests.contract.import_graph import import_edges
from tests.contract.repository_structure_support import ROOT, parse_python


def test_authoring_supervisor_has_one_owner_per_session_concern() -> None:
    agents_root = ROOT / "src/aichiver/site_ai/authoring/agents"
    supervisor = parse_python(agents_root / "supervisor.py")
    session_driver = parse_python(agents_root / "session_driver.py")
    failures = parse_python(agents_root / "failures.py")

    definitions = {
        path: {
            node.name
            for node in tree.body
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for path, tree in {
            "supervisor.py": supervisor,
            "session_driver.py": session_driver,
            "failures.py": failures,
        }.items()
    }
    assert "SiteAiAgentSupervisor" in definitions["supervisor.py"]
    assert "drive_autonomous_session" in definitions["session_driver.py"]
    assert "SessionOutcome" in definitions["session_driver.py"]
    assert "generation_failure_projection_payload" in definitions["failures.py"]
    assert "SupervisorStateError" in definitions["failures.py"]

    moved_definitions = {
        "AutonomousSessionDeadlineExceeded",
        "SessionOutcome",
        "SupervisorStateError",
        "TargetValidationError",
        "drive_autonomous_session",
        "generation_failure_projection_payload",
    }
    assert definitions["supervisor.py"].isdisjoint(moved_definitions)


def test_authoring_tool_broker_has_one_canonical_layout() -> None:
    broker_root = ROOT / "src/aichiver/site_ai/authoring/tools/broker"

    assert {path.name for path in broker_root.glob("*.py")} == {
        "__init__.py",
        "audit.py",
        "budget.py",
        "models.py",
        "lifetime.py",
        "broker.py",
        "stage_gate.py",
        "transport.py",
    }
    assert (broker_root / "service.py").exists() is False

    package_name = "aichiver.site_ai.authoring.tools.broker"
    edges = import_edges()
    leaf_modules = {module for module in edges if module.startswith(f"{package_name}.")}
    assert leaf_modules == {
        f"{package_name}.audit",
        f"{package_name}.budget",
        f"{package_name}.models",
        f"{package_name}.lifetime",
        f"{package_name}.broker",
        f"{package_name}.stage_gate",
        f"{package_name}.transport",
    }
    assert all(package_name not in edges[module] for module in leaf_modules)


def test_authoring_tool_facade_has_one_owner_per_execution_concern() -> None:
    tools_root = ROOT / "src/aichiver/site_ai/authoring/tools"
    tool_files = {
        "__init__.py",
        "candidate_validation.py",
        "capture_structure.py",
        "catalog.py",
        "codec.py",
        "context.py",
        "contracts.py",
        "discovery.py",
        "dispatch.py",
        "draft_files.py",
        "error_projection.py",
        "evidence.py",
        "evidence_candidates.py",
        "facade.py",
        "live_fetch.py",
        "live_fetch_contract.py",
        "live_fetch_provenance.py",
        "live_exploration.py",
        "live_response.py",
        "live_routes.py",
        "model_visibility.py",
        "phase_policy.py",
        "queries_apex.py",
        "queries_sql.py",
        "query_validation.py",
        "reference_tools.py",
    }
    assert {path.name for path in tools_root.glob("*.py")} == tool_files

    expected_owners = {
        "SiteAiToolContext": "context.py",
        "build_site_ai_tool_executor": "facade.py",
        "capture_model_visibility_context": "model_visibility.py",
        "capture_structure_summary": "capture_structure.py",
        "generation_guide_phase_error": "phase_policy.py",
        "invoke_site_ai_tool": "dispatch.py",
        "list_reference_files": "reference_tools.py",
        "model_safe_exception_payload": "error_projection.py",
        "prepare_tool_context": "context.py",
        "project_model_visible_payload": "model_visibility.py",
        "scrub_model_error_message": "error_projection.py",
        "tool_available_in_phase": "phase_policy.py",
        "validate_candidate": "candidate_validation.py",
        "write_capture_candidates": "evidence_candidates.py",
    }
    actual_owners = {name: [] for name in expected_owners}
    parsed = {
        filename: parse_python(tools_root / filename)
        for filename in tool_files - {"__init__.py"}
    }
    for filename, tree in parsed.items():
        for node in tree.body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name in actual_owners:
                    actual_owners[node.name].append(filename)
    assert actual_owners == {
        name: [filename] for name, filename in expected_owners.items()
    }

    query_bindings = {
        alias.asname or alias.name.rsplit(".", 1)[-1]
        for node in parsed["queries_apex.py"].body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert "capture_structure_summary" not in query_bindings

    facade_tree = parsed["facade.py"]
    facade_definitions = {
        node.name
        for node in facade_tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert facade_definitions == {"build_site_ai_tool_executor"}
    facade_bindings = {
        alias.asname or alias.name.rsplit(".", 1)[-1]
        for node in facade_tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        and not (isinstance(node, ast.ImportFrom) and node.module == "__future__")
        for alias in node.names
    }
    assert {name for name in facade_bindings if not name.startswith("_")} == set()


def test_authoring_review_assets_have_one_owner_per_state_machine() -> None:
    review_root = ROOT / "src/aichiver/site_ai/authoring/review"
    review_files = {
        "__init__.py",
        "assets.py",
        "budgets.py",
        "candidate_visibility.py",
        "forbidden_terms.py",
        "knowledge.py",
        "paths.py",
        "promotion.py",
        "snapshots.py",
    }
    assert {path.name for path in review_root.glob("*.py")} == review_files

    expected_owners = {
        "ApprovedKnowledgeSnapshot": "snapshots.py",
        "CandidateKnowledgeBaseline": "snapshots.py",
        "CandidateKnowledgeBudgetError": "budgets.py",
        "candidate_knowledge_noise_issues": "budgets.py",
        "list_global_knowledge": "assets.py",
        "promote_candidate_knowledge": "promotion.py",
        "require_candidate_knowledge_scope_id": "paths.py",
        "seal_candidate_knowledge_invocation_baseline": "snapshots.py",
        "write_candidate_knowledge": "assets.py",
    }
    actual_owners = {name: [] for name in expected_owners}
    for filename in review_files - {"__init__.py"}:
        tree = parse_python(review_root / filename)
        for node in tree.body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name in actual_owners:
                    actual_owners[node.name].append(filename)

    assert actual_owners == {
        name: [filename] for name, filename in expected_owners.items()
    }

    assets_tree = parse_python(review_root / "assets.py")
    assets_bindings = {
        alias.asname or alias.name.rsplit(".", 1)[-1]
        for node in assets_tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert assets_bindings.isdisjoint(expected_owners)


def test_codex_and_delete_leaves_do_not_depend_on_package_roots() -> None:
    edges = import_edges()
    expected = {
        "aichiver.site_ai.authoring.agents.codex": {
            "errors",
            "home",
            "native_runtime",
            "permissions",
            "policy",
            "private_storage",
            "provider",
            "stream_budget",
            "telemetry",
            "turn",
        },
        "aichiver.site_ai.workflow.delete": {
            "assets",
            "coordinator",
            "models",
            "store",
        },
    }
    for package, leaves in expected.items():
        actual = {module for module in edges if module.startswith(f"{package}.")}
        assert actual == {f"{package}.{leaf}" for leaf in leaves}
        assert all(package not in edges[module] for module in actual)


def test_template_tree_induction_has_one_canonical_stage_layout() -> None:
    template_tree = ROOT / "src/aichiver/site_ai/template_tree"
    induce_root = template_tree / "induce"

    assert (template_tree / "induce.py").exists() is False
    assert {path.name for path in induce_root.glob("*.py")} == {
        "__init__.py",
        "anchors.py",
        "api.py",
        "build.py",
        "certification.py",
        "hybrid_refinement.py",
        "lcs.py",
        "models.py",
        "repeat_candidates.py",
        "shared_markup.py",
        "structure.py",
    }

    tree = parse_python(induce_root / "__init__.py")
    exports = next(
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in node.targets
        )
    )
    assert ast.literal_eval(exports) == ["induce"]


def test_authoring_preflight_has_one_canonical_owner_per_check_family() -> None:
    preflight_root = ROOT / "src/aichiver/site_ai/authoring/preflight"
    assert {path.name for path in preflight_root.glob("*.py")} == {
        "__init__.py",
        "codex.py",
        "database.py",
        "filesystem.py",
        "host.py",
        "mcp.py",
        "paths.py",
        "providers.py",
        "report.py",
    }

    expected_functions = {
        "codex.py": {
            "_codex_apps_launch_config_canary",
            "_codex_apps_tool_guard_canary",
            "_codex_code_mode_host_canary",
            "_codex_permission_profile_status",
            "_codex_preflight_provider_flags",
            "_codex_strict_exec_config_canary",
            "_last_json_object",
        },
        "database.py": {"_database_status"},
        "filesystem.py": {
            "_codex_external_surface_target_is_clean",
            "_codex_prompt_input_skill_canary",
            "_codex_rollout_snapshot",
            "_install_codex_external_surface_plugin",
            "_materialize_codex_external_surface_source",
            "_walk_json_values",
        },
        "host.py": {
            "_authoring_cgroup_control_is_host_only",
            "_host_authoring_cgroup_root",
            "_reacquire_exact_package_lock",
            "_start_codex_host_process_canary",
            "_stop_codex_host_process_canary",
        },
        "mcp.py": {
            "_build_direct_schemas_ready",
            "_mcp_phase_rejected",
            "_mcp_status",
        },
        "paths.py": {
            "_git_status",
            "_instruction_ancestry_status",
            "_is_relative_to",
            "_path_status",
        },
        "providers.py": {
            "_provider_status",
            "build_authoring_provider_status",
        },
        "report.py": {
            "_missing_reasons",
            "build_site_ai_agent_preflight",
        },
    }
    for filename, expected in expected_functions.items():
        module = parse_python(preflight_root / filename)
        actual = {
            node.name
            for node in module.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        assert actual == expected


def test_model_visibility_has_one_canonical_owned_layout() -> None:
    visibility_root = ROOT / "src/aichiver/site_ai/authoring/visibility"
    assert (visibility_root / "aggregate").exists() is False
    assert {path.name for path in visibility_root.glob("*.py")} == {
        "__init__.py",
        "aggregate.py",
        "codex_rollout.py",
        "credentials.py",
        "mcp.py",
        "models.py",
        "python_source.py",
        "scan.py",
    }

    expected_public_definitions = {
        "aggregate.py": {
            "ModelVisibleLeakageError",
            "merge_model_visibility_audits",
        },
        "codex_rollout.py": {
            "audit_codex_jsonl_model_visible_output",
            "audit_codex_rollout",
        },
        "credentials.py": {
            "model_boundary_forbidden_values",
            "redact_model_visible_credential_assignment_values",
        },
        "mcp.py": set(),
        "models.py": set(),
        "python_source.py": set(),
        "scan.py": {
            "audit_model_visible_model_authored_source_tree",
            "audit_model_visible_model_authored_source_value",
            "audit_model_visible_source_value",
            "audit_model_visible_tree",
            "audit_model_visible_value",
        },
    }
    for filename, expected in expected_public_definitions.items():
        module = parse_python(visibility_root / filename)
        actual = {
            node.name
            for node in module.body
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and not node.name.startswith("_")
        }
        assert actual == expected


def test_codex_turn_tests_have_one_canonical_owned_layout() -> None:
    codex_test_root = ROOT / "tests/unit/site_ai/authoring/agents/codex"

    assert (codex_test_root / "test_turn.py").exists() is False
    assert {path.name for path in codex_test_root.glob("test_turn*.py")} == {
        "test_turn_continuation.py",
        "test_turn_failures.py",
        "test_turn_launch.py",
        "test_turn_mcp.py",
        "test_turn_recovery.py",
    }
