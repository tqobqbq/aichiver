from __future__ import annotations

import ast

from tests.contract.import_graph import import_edges
from tests.contract.repository_structure_support import ROOT, parse_python


AUTHORING = ROOT / "src/aichiver/site_ai/authoring"


def _definitions(path) -> set[str]:
    return {
        node.name
        for node in parse_python(path).body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }


def test_deleted_authoring_data_planes_are_physically_absent() -> None:
    for path in (
        AUTHORING / "audit.py",
        AUTHORING / "mcp",
        AUTHORING / "tools",
        AUTHORING / "visibility",
        AUTHORING / "generation/guide.py",
        AUTHORING / "generation/reference.py",
        AUTHORING / "generation/visibility_inputs.py",
        AUTHORING / "preflight/filesystem.py",
        AUTHORING / "preflight/mcp.py",
        AUTHORING / "review/assets.py",
        AUTHORING / "review/knowledge.py",
        AUTHORING / "review/paths.py",
        AUTHORING / "review/promotion.py",
        AUTHORING / "review/snapshots.py",
    ):
        assert not path.exists() if path.suffix else not any(path.rglob("*.py")), path


def test_direct_capabilities_and_proposals_each_have_one_owner() -> None:
    capability_definitions = _definitions(AUTHORING / "generation/capabilities.py")
    proposal_definitions = _definitions(AUTHORING / "review/proposals.py")
    workflow_contracts = _definitions(
        ROOT / "src/aichiver/site_ai/workflow/proposals.py"
    )

    assert {"DirectAuthoringAccess", "DirectAuthoringCapabilities"} <= (
        capability_definitions
    )
    assert "KnowledgeProposalStore" in proposal_definitions
    assert {
        "KnowledgeProposalIdentity",
        "KnowledgeProposalRound",
        "KnowledgeProposalPort",
    } <= workflow_contracts
    assert {path.name for path in (AUTHORING / "review").glob("*.py")} == {
        "__init__.py",
        "proposals.py",
    }


def test_authoring_state_machine_has_one_terminal_protocol_owner() -> None:
    terminal = _definitions(AUTHORING / "agents/terminal.py")
    supervisor = _definitions(AUTHORING / "agents/supervisor.py")
    run = (AUTHORING / "agents/run.py").read_text(encoding="utf-8")

    assert not (AUTHORING / "agents/lease.py").exists()
    assert {"ControlEnvelope", "DiscoveryEnvelope"} <= terminal
    assert {"FolderRequest", "Lease", "LeaseState"}.isdisjoint(terminal)
    assert {"AuthoringSessionState", "SiteAiAgentSupervisor"} <= supervisor
    assert "create_draft" not in run
    assert "discard_draft" not in run


def test_codex_transport_is_direct_and_has_no_custom_mcp_imports() -> None:
    edges = import_edges()
    package = "aichiver.site_ai.authoring.agents.codex"
    actual = {module for module in edges if module.startswith(f"{package}.")}
    expected = {
        f"{package}.{leaf}"
        for leaf in {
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
        }
    }

    assert actual == expected
    for module in actual:
        assert not any(
            dependency.startswith("aichiver.site_ai.authoring.mcp")
            or dependency.startswith("aichiver.site_ai.authoring.tools")
            or dependency.startswith("aichiver.site_ai.authoring.visibility")
            for dependency in edges[module]
        )


def test_preflight_contains_only_direct_capability_checks() -> None:
    preflight = AUTHORING / "preflight"

    assert {path.name for path in preflight.glob("*.py")} == {
        "__init__.py",
        "codex.py",
        "database.py",
        "host.py",
        "paths.py",
        "providers.py",
        "report.py",
    }
    assert "_codex_permission_profile_status" in _definitions(preflight / "codex.py")
    assert "_database_status" in _definitions(preflight / "database.py")


def test_authoring_tests_do_not_recreate_deleted_data_planes() -> None:
    test_root = ROOT / "tests/unit/site_ai/authoring"
    integration_root = ROOT / "tests/integration/site_ai/authoring"

    for root in (test_root, integration_root):
        for name in ("mcp", "tools", "visibility"):
            assert not any((root / name).rglob("*.py"))
