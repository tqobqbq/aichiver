from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.site_ai.authoring.mcp.meta import SiteAiMetaTools
from aichiver.site_ai.authoring.preflight.mcp import (
    _build_direct_schemas_ready,
    _mcp_status,
)


def test_preflight_rejects_a_widened_build_validation_schema() -> None:
    definitions = {
        item["name"]: item
        for item in SiteAiMetaTools(
            SimpleNamespace(phase="build")
        ).mcp_tool_definitions()
    }
    assert _build_direct_schemas_ready(definitions) is True

    widened = deepcopy(definitions)
    widened["validate_candidate"]["inputSchema"]["properties"]["draft_root"] = {
        "type": "string"
    }

    assert _build_direct_schemas_ready(widened) is False

    missing_symbol = deepcopy(definitions)
    del missing_symbol["read_reference_file"]["inputSchema"]["properties"]["symbol"]
    assert _build_direct_schemas_ready(missing_symbol) is False

    optional_query = deepcopy(definitions)
    optional_query["search_reference_files"]["inputSchema"]["required"] = []
    assert _build_direct_schemas_ready(optional_query) is False

    missing_codec = deepcopy(definitions)
    del missing_codec["induce_page_codec"]
    assert _build_direct_schemas_ready(missing_codec) is False

    widened_codec = deepcopy(definitions)
    widened_codec["validate_page_codec"]["inputSchema"]["properties"][
        "response_handles"
    ]["maxItems"] = 9
    assert _build_direct_schemas_ready(widened_codec) is False

    stale_guide = deepcopy(definitions)
    stale_guide["read_generation_guide"]["inputSchema"]["properties"]["topic"][
        "enum"
    ].append("plans")
    assert _build_direct_schemas_ready(stale_guide) is False

    unguarded_delete = deepcopy(definitions)
    unguarded_delete["delete_draft_files"]["inputSchema"]["properties"]["files"][
        "items"
    ]["required"] = ["path"]
    assert _build_direct_schemas_ready(unguarded_delete) is False


@pytest.mark.parametrize(
    "context",
    [
        None,
        SimpleNamespace(),
        *(
            SimpleNamespace(phase=phase)
            for phase in (None, "", "select", "write", "author", "repair")
        ),
    ],
)
def test_preflight_mcp_surface_rejects_missing_or_non_build_context(context) -> None:
    with pytest.raises(ValueError, match="autonomous build context"):
        SiteAiMetaTools(context)


def test_preflight_mcp_surface_requires_real_stdio_handshake(monkeypatch) -> None:
    def failed_probe(**kwargs):
        return {
            "profile": "aichiver-site-ai-mcp-stdio-probe-v1",
            "status": "failed",
            "uses_real_llm": False,
            "transport": "stdio",
            "runtime_source": {
                "pinned": kwargs.get("runtime_source_root") is not None,
                "sha256": kwargs.get("runtime_source_sha256"),
            },
            "surface": {"status": "failed", "error": "timeout"},
        }

    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.mcp.probe_mcp_stdio",
        failed_probe,
    )

    result = _mcp_status()

    assert result["status"] == "not_ready"
    assert result["checks"]["stdio_initialize_and_tools_list"] is False
    assert result["stdio_restart"] == {
        "attempts": 2,
        "all_ready": False,
    }
    assert result["stdio"]["surface"] == {
        "status": "failed",
        "error": "timeout",
    }


def test_preflight_mcp_restart_probes_the_same_pinned_runtime(
    monkeypatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "reference"
    runtime_root.mkdir()
    digest = "c" * 64
    calls: list[dict[str, object]] = []

    def probe(**kwargs):
        calls.append(dict(kwargs))
        return {
            "profile": "aichiver-site-ai-mcp-stdio-probe-v1",
            "status": "ok",
            "uses_real_llm": False,
            "transport": "stdio",
            "runtime_source": {"pinned": True, "sha256": digest},
            "surface": {
                "status": "ok",
                "initialized": True,
                "exact_surface": True,
            },
        }

    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.mcp.probe_mcp_stdio",
        probe,
    )

    result = _mcp_status(
        runtime_source_root=runtime_root,
        runtime_source_sha256=digest,
    )

    assert result["status"] == "ready"
    assert result["runtime_source"] == {"pinned": True, "sha256": digest}
    assert result["checks"]["stdio_runtime_source_binding"] is True
    assert result["stdio_restart"] == {"attempts": 2, "all_ready": True}
    assert calls == [
        {
            "runtime_source_root": runtime_root,
            "runtime_source_sha256": digest,
        },
        {
            "runtime_source_root": runtime_root,
            "runtime_source_sha256": digest,
        },
    ]


def test_preflight_mcp_rejects_an_incomplete_runtime_binding(tmp_path: Path) -> None:
    result = _mcp_status(runtime_source_root=tmp_path)

    assert result["status"] == "not_ready"
    assert result["reason"] == "runtime_source_binding_incomplete"
    assert result["entrypoint"] == "python -B -m aichiver.site_ai.authoring.mcp.server"
