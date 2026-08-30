from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from aichiver.site_ai.authoring.generation.capabilities import (
    DirectAuthoringCapabilities,
    project_direct_authoring_capabilities,
)


def _capabilities(tmp_path: Path, dsn: str) -> DirectAuthoringCapabilities:
    source = tmp_path / "source"
    approved = tmp_path / "approved"
    packfiles = tmp_path / "packfiles"
    for path in (source, approved, packfiles):
        path.mkdir()
    return DirectAuthoringCapabilities(
        application_dsn=dsn,
        artifact_packfile_root=packfiles,
        approved_knowledge_root=approved,
        source_read_paths=(source,),
    )


def test_direct_access_exposes_exact_two_write_roots_and_raw_packfile_bytes(
    tmp_path: Path,
) -> None:
    capabilities = _capabilities(
        tmp_path,
        "postgresql+psycopg://author:secret@database.internal/aichiver",
    )
    candidate = tmp_path / "candidate"
    proposal = tmp_path / "proposal"
    run_root = tmp_path / "runs"
    for path in (candidate, proposal, run_root):
        path.mkdir()
    payload = b"\x00raw-packfile-range\xff"
    packfile = capabilities.artifact_packfile_root / "000001.pack"
    packfile.write_bytes(b"prefix" + payload + b"suffix")

    access = capabilities.bind(
        candidate_workspace=candidate,
        knowledge_proposal_workspace=proposal,
        run_root=run_root,
    )
    descriptor = os.open(packfile, os.O_RDONLY)
    try:
        observed = os.pread(descriptor, len(payload), len(b"prefix"))
    finally:
        os.close(descriptor)

    assert observed == payload
    assert access.write_paths == (candidate.resolve(), proposal.resolve())
    assert access.network_enabled is True
    assert access.network_domains == ("*",)
    assert access.unix_sockets == ()
    assert access.environment["AICHIVER_DATABASE_URL"] == capabilities.application_dsn
    assert access.environment["DATABASE_URL"] == (
        "postgresql://author:secret@database.internal/aichiver"
    )
    assert access.environment["AICHIVER_APPROVED_KNOWLEDGE_ROOT"] == str(
        capabilities.approved_knowledge_root
    )
    assert json.loads(access.environment["AICHIVER_SOURCE_PATHS_JSON"]) == [
        str(capabilities.source_read_paths[0])
    ]
    assert access.read_paths.count(capabilities.approved_knowledge_root) == 1
    assert access.clean_room_audit["writable_root_count"] == 2
    assert "candidate_only_writable" not in access.clean_room_audit


def test_direct_access_allows_the_dsn_unix_socket_and_rejects_history_overlap(
    tmp_path: Path,
) -> None:
    socket_root = tmp_path / "postgres"
    socket_root.mkdir()
    capabilities = _capabilities(
        tmp_path,
        "postgresql+psycopg://author@/aichiver?host=" + str(socket_root),
    )
    candidate = tmp_path / "candidate"
    run_root = tmp_path / "runs"
    proposal = tmp_path / "proposal"
    for path in (candidate, run_root, proposal):
        path.mkdir()

    access = capabilities.bind(
        candidate_workspace=candidate,
        knowledge_proposal_workspace=proposal,
        run_root=run_root,
    )

    assert access.unix_sockets == (socket_root / ".s.PGSQL.5432",)
    with pytest.raises(ValueError, match="outside authoring history"):
        capabilities.bind(
            candidate_workspace=candidate,
            knowledge_proposal_workspace=run_root,
            run_root=run_root,
        )


def test_project_capabilities_have_one_startup_and_preflight_definition(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    artifacts = tmp_path / "artifacts"
    (project / "scripts" / "site_packages" / "knowledge").mkdir(parents=True)
    artifacts.mkdir()

    capabilities = project_direct_authoring_capabilities(
        application_dsn="postgresql://author@db/aichiver",
        local_artifact_root=artifacts,
        project_root=project,
    )

    assert capabilities.artifact_packfile_root == artifacts / "packfiles"
    assert capabilities.approved_knowledge_root == (
        project / "scripts" / "site_packages" / "knowledge"
    )
    assert capabilities.source_read_paths[0] == project / "src"
    assert project / "README.md" in capabilities.source_read_paths
