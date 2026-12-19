from __future__ import annotations

import json
from pathlib import Path

import pytest

from aichiver.authoring.generation.capabilities import (
    DirectAuthoringCapabilities,
    SITE_AI_AUTHORING_CANDIDATE_TOOL_ENV,
    SITE_AI_AUTHORING_EVIDENCE_TOOL_ENV,
    SITE_AI_AUTHORING_PROXY_POOL_ENV,
    SITE_AI_AUTHORING_PROXY_TOOL_ENV,
    SITE_AI_GLOBAL_NOTES_PATH_ENV,
    project_direct_authoring_capabilities,
)
from aichiver.config import Settings


def _capabilities(
    tmp_path: Path,
    dsn: str,
    *,
    proxy_pool_json: str | None = None,
) -> DirectAuthoringCapabilities:
    source = tmp_path / "source"
    approved = tmp_path / "approved"
    packfiles = tmp_path / "packfiles"
    for path in (source, approved, packfiles):
        path.mkdir()
    proxy_tool = source / "proxy-tool.py"
    proxy_tool.write_text("# test proxy tool\n", encoding="utf-8")
    candidate_tool = source / "candidate-tool.py"
    candidate_tool.write_text("# test candidate tool\n", encoding="utf-8")
    evidence_tool = source / "evidence-tool.py"
    evidence_tool.write_text("# test evidence tool\n", encoding="utf-8")
    kwargs: dict[str, object] = {
        "application_dsn": dsn,
        "artifact_packfile_root": packfiles,
        "approved_knowledge_root": approved,
        "source_read_paths": (source,),
        "proxy_tool_path": proxy_tool,
        "candidate_tool_path": candidate_tool,
        "evidence_tool_path": evidence_tool,
    }
    if proxy_pool_json is not None:
        kwargs["proxy_pool_json"] = proxy_pool_json
    return DirectAuthoringCapabilities(
        **kwargs,
    )


def test_environment_is_the_whole_model_visible_data_plane(tmp_path: Path) -> None:
    capabilities = _capabilities(
        tmp_path,
        "postgresql+psycopg://author:secret@database.internal/aichiver",
    )
    candidate = tmp_path / "candidate"

    authoring = capabilities.environment(candidate)
    discovery = capabilities.environment()

    assert authoring["AICHIVER_DATABASE_URL"] == capabilities.application_dsn
    assert authoring["DATABASE_URL"] == (
        "postgresql://author:secret@database.internal/aichiver"
    )
    assert authoring["AICHIVER_APPROVED_KNOWLEDGE_ROOT"] == str(
        capabilities.approved_knowledge_root
    )
    assert authoring["AICHIVER_ARTIFACT_PACKFILE_ROOT"] == str(
        capabilities.artifact_packfile_root
    )
    assert json.loads(authoring["AICHIVER_SOURCE_PATHS_JSON"]) == [
        str(path)
        for path in (
            *capabilities.source_read_paths,
            capabilities.proxy_tool_path,
            capabilities.evidence_tool_path,
            capabilities.candidate_tool_path,
        )
    ]
    assert json.loads(discovery["AICHIVER_SOURCE_PATHS_JSON"]) == [
        str(path)
        for path in (
            *capabilities.source_read_paths,
            capabilities.proxy_tool_path,
            capabilities.evidence_tool_path,
        )
    ]
    assert authoring[SITE_AI_AUTHORING_PROXY_TOOL_ENV] == str(capabilities.proxy_tool_path)
    assert authoring[SITE_AI_AUTHORING_CANDIDATE_TOOL_ENV] == str(
        capabilities.candidate_tool_path
    )
    assert authoring[SITE_AI_AUTHORING_EVIDENCE_TOOL_ENV] == str(
        capabilities.evidence_tool_path
    )
    assert SITE_AI_AUTHORING_CANDIDATE_TOOL_ENV not in discovery
    assert json.loads(authoring[SITE_AI_AUTHORING_PROXY_POOL_ENV]) == {"routes": []}
    assert authoring["AICHIVER_CANDIDATE_ROOT"] == str(candidate)
    assert authoring[SITE_AI_GLOBAL_NOTES_PATH_ENV] == str(candidate / "GLOBAL_NOTES.md")
    assert authoring["PYTHONDONTWRITEBYTECODE"] == "1"
    assert set(authoring) - set(discovery) == {
        "AICHIVER_CANDIDATE_ROOT",
        SITE_AI_GLOBAL_NOTES_PATH_ENV,
        SITE_AI_AUTHORING_CANDIDATE_TOOL_ENV,
    }
    assert all(
        discovery[name] == authoring[name]
        for name in discovery
        if name != "AICHIVER_SOURCE_PATHS_JSON"
    )
    # Review has no candidate root, but package_id keeps candidate_tool available for --api.
    review = capabilities.environment(package_id=3)
    assert review[SITE_AI_AUTHORING_CANDIDATE_TOOL_ENV] == str(capabilities.candidate_tool_path)
    assert json.loads(review["AICHIVER_SOURCE_PATHS_JSON"])[-1] == str(capabilities.candidate_tool_path)


def test_project_capabilities_have_one_startup_and_preflight_definition(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    artifacts = tmp_path / "artifacts"
    (project / "scripts" / "site_packages" / "knowledge").mkdir(parents=True)
    proxy_tool = project / "scripts" / "site_ai_authoring_proxy_pool.py"
    proxy_tool.write_text("# test proxy tool\n", encoding="utf-8")
    candidate_tool = project / "scripts" / "site_ai_authoring_candidate_tool.py"
    candidate_tool.write_text("# test candidate tool\n", encoding="utf-8")
    evidence_tool = project / "scripts" / "site_ai_authoring_evidence_tool.py"
    evidence_tool.write_text("# test evidence tool\n", encoding="utf-8")
    artifacts.mkdir()

    capabilities = project_direct_authoring_capabilities(
        Settings(
            _env_file=None,
            database_url="postgresql://author@db/aichiver",
            local_artifact_root=str(artifacts),
            site_ai_authoring_proxy_pool_json='{"routes":[{"name":"relay","url":"http://relay.test:8080"}]}',
        ),
        project_root=project,
    )

    assert capabilities.artifact_packfile_root == artifacts / "packfiles"
    assert json.loads(capabilities.proxy_pool_json)["routes"][0]["name"] == "relay"
    assert capabilities.approved_knowledge_root == (
        project / "scripts" / "site_packages" / "knowledge"
    )
    assert capabilities.source_read_paths[0] == (
        project / "docs" / "site-ai-authoring-quickstart.md"
    )
    assert capabilities.environment()["AICHIVER_AUTHORING_QUICKSTART"] == str(
        capabilities.source_read_paths[0]
    )
    assert project / "src" in capabilities.source_read_paths
    assert project / "README.md" in capabilities.source_read_paths
    assert {
        path.name
        for path in capabilities.source_read_paths
        if path.parent == project / "docs"
    } == {"site-ai-authoring-quickstart.md"}
    assert capabilities.proxy_tool_path == proxy_tool
    assert capabilities.candidate_tool_path == candidate_tool
    assert capabilities.evidence_tool_path == evidence_tool
    package_zero = project / "scripts" / "site_packages" / "0"
    assert package_zero not in capabilities.source_read_paths
    assert {
        path.name for path in capabilities.source_read_paths if path.parent == package_zero
    } == {"default_site.py", "lifecycle.py", "router.py"}


def test_proxy_pool_rejects_malformed_authority_without_urlsplit_traceback(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="route URL is invalid"):
        _capabilities(
            tmp_path,
            "postgresql://author@db/aichiver",
            proxy_pool_json='{"routes":[{"name":"bad","url":"http://["}]}',
        )
