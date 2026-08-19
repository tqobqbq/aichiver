from __future__ import annotations

import json
import os
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from aichiver.db.models import ApexDomain, SiteAiPackage
from aichiver.execution_gates.context import bind_execution_scope
from aichiver.site_ai.authoring.generation.workflow_adapter import (
    AgentWorkflowGenerator,
)
from aichiver.site_ai.authoring.inputs import AuthoringTopicContext
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.authoring.review import paths as review_paths
from aichiver.site_ai.authoring.review import snapshots as review_snapshots
from aichiver.site_ai.authoring.review.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    attest_candidate_visibility,
)
from aichiver.site_ai.authoring.tools.broker import forward_request_from_env
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.package.tree import (
    REGULAR_FILE_MODE,
    PackageTree,
    PackageTreeEntry,
)
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.workflow.state import STATE_GENERATING, JobSnapshot


def _package_tree(marker: str) -> PackageTree:
    return PackageTree.from_entries(
        (
            PackageTreeEntry(
                path="router.py",
                data=("def route(ctx, url):\n" f"    return {marker!r}\n").encode(),
                mode=REGULAR_FILE_MODE,
            ),
            PackageTreeEntry(
                path="lifecycle.py",
                data=(
                    "def prepare(ctx):\n" "    pass\n" "def trial(ctx):\n" "    pass\n"
                ).encode(),
                mode=REGULAR_FILE_MODE,
            ),
        )
    )


def _validation_attestation(workspace: Path) -> dict[str, object]:
    tree = PackageTree.capture(workspace)
    return {
        "status": "ok",
        "candidate_digest": tree.digest,
        CANDIDATE_VISIBILITY_ATTESTATION_KEY: attest_candidate_visibility(tree),
    }


def _bind_visibility_attestation(
    report: object,
    workspace: Path,
) -> dict[str, object]:
    result = dict(report)  # type: ignore[arg-type]
    tree = PackageTree.capture(workspace)
    result[CANDIDATE_VISIBILITY_ATTESTATION_KEY] = attest_candidate_visibility(tree)
    return result


def _validate_draft_through_broker(
    authoring_mcp_env: Mapping[str, str],
) -> dict[str, object]:
    names = (BROKER_SOCKET_ENV, BROKER_TOKEN_ENV)
    previous = {name: os.environ.get(name) for name in names}
    try:
        for name in names:
            os.environ[name] = authoring_mcp_env[name]
        response = forward_request_from_env(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "validate_candidate", "arguments": {}},
            }
        )
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    assert isinstance(response, dict)
    result = response["result"]
    assert isinstance(result, dict)
    content = result["content"]
    assert isinstance(content, list) and len(content) == 1
    payload = json.loads(content[0]["text"])
    assert isinstance(payload, dict)
    return payload


def _job(
    *,
    apex_id: int,
    target_package_id: int | None,
    operation: str,
    job_id: int = 91,
    instruction: str | None = None,
    claim_epoch: int = 4,
) -> JobSnapshot:
    return JobSnapshot(
        job_id=job_id,
        apex_domain_id=apex_id,
        target_package_id=target_package_id,
        operation=operation,
        state=STATE_GENERATING,
        review_instruction=instruction,
        candidate_digest=None,
        claim_owner="worker",
        claim_epoch=claim_epoch,
        claim_expires_at=None,
    )


@pytest.fixture
def harness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    postgres_database_engine: Engine,
    postgres_session_factory: sessionmaker[Session],
) -> SimpleNamespace:
    engine = postgres_database_engine
    maker = postgres_session_factory
    monkeypatch.setattr(
        review_paths,
        "scripts_root",
        lambda: tmp_path / "knowledge-scripts",
    )

    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )
    repository = PackageRepository(layout)
    repository.ensure()
    releases = PackageReleaseStore(layout, repository)

    with maker() as db:
        db.add(SiteAiPackage(id=0, is_active=True))
        db.flush()
        db.add(
            ApexDomain(
                id=10,
                apex_hostname="target.example",
                site_ai_package_id=0,
                pending_site_ai_package_id=None,
                site_ai_package_waiting=True,
            )
        )
        db.commit()

    @contextmanager
    def sessions():
        scope = SimpleNamespace(
            can_execute=True,
            assert_active=lambda: None,
            quarantine=lambda _cause=None: None,
        )
        with maker() as db:
            with bind_execution_scope(scope):
                yield db

    def publish(package_id: int, marker: str) -> PackageTree:
        tree = _package_tree(marker)
        prepared = repository.prepare_accepted(
            package_id=package_id,
            job_id=f"initial-{package_id}",
            candidate=tree,
            expected_digest=tree.digest,
            is_new_package=True,
        )
        repository.advance_accepted(prepared)
        release = releases.materialize_prepared(prepared)
        releases.activate(release, expected_current=None)
        with maker() as db:
            db.add(SiteAiPackage(id=package_id, is_active=True))
            db.commit()
        return tree

    def adapter(**overrides: object) -> AgentWorkflowGenerator:
        arguments: dict[str, object] = {
            "session_scope": sessions,
            "repository": repository,
            "releases": releases,
            "selection_root": tmp_path / "selection",
            "run_root": tmp_path / "runs",
            "repo_root": project,
            "authoring_cgroup_root": tmp_path / "authoring-cgroup",
            "approved_knowledge_snapshot": (
                review_snapshots.ApprovedKnowledgeSnapshot.empty()
            ),
            "authoring_topic_context": AuthoringTopicContext(
                subject_term="test subject",
            ),
        }
        arguments.update(overrides)
        return AgentWorkflowGenerator(**arguments)  # type: ignore[arg-type]

    validation_feedback = json.dumps(
        {
            "status": "failed",
            "error_kinds": ["ValidationFailure"],
            "message": "candidate validation failed",
            "diagnostics": [
                {
                    "kind": "ValidationFailure",
                    "message": "candidate validation failed",
                    "code": "ValidationFailure",
                }
            ],
        },
        separators=(",", ":"),
    )
    return SimpleNamespace(
        adapter=adapter,
        bind_visibility_attestation=_bind_visibility_attestation,
        engine=engine,
        job=_job,
        layout=layout,
        maker=maker,
        package_tree=_package_tree,
        project=project,
        publish=publish,
        tmp_path=tmp_path,
        validate_draft_through_broker=_validate_draft_through_broker,
        validation_attestation=_validation_attestation,
        validation_feedback=validation_feedback,
    )
