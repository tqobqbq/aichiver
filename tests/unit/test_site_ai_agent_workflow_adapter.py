from __future__ import annotations

import json
import os
import stat
from collections.abc import Mapping
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from webarchiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from webarchiver.route_packages.execution_context import bind_execution_scope
from webarchiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    LlmJob,
    ProxyEndpoint,
    SiteAiPackage,
)
from webarchiver.site_ai.agent_workflow_adapter import (
    AgentWorkflowAdapterError,
    AgentWorkflowGenerator,
    agent_workflow_generation_failure,
)
from webarchiver.site_ai import agent_workflow_adapter as adapter_module, review_assets
from webarchiver.site_ai.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    attest_candidate_visibility,
)
from webarchiver.site_ai.authoring_tool_broker import forward_request_from_env
from webarchiver.site_ai.package_asset_lock import package_asset_lock
from webarchiver.site_ai.mcp_runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from webarchiver.site_ai.package_layout import PackageLayout
from webarchiver.site_ai.package_releases import PackageReleaseStore
from webarchiver.site_ai.package_repository import PackageRepository
from webarchiver.site_ai.package_tree import (
    PackageTree,
    PackageTreeEntry,
    REGULAR_FILE_MODE,
)
from webarchiver.site_ai.review_assets import ApprovedKnowledgeSnapshot
from webarchiver.site_ai.workflow_runner import (
    GenerationDisposition,
    GenerationRequest,
    TargetKind,
)
from webarchiver.site_ai.workflow_state import (
    OP_CHANGE,
    OP_DELETE,
    OP_REUSE,
    OP_SELECT,
    STATE_AWAITING_REVIEW,
    STATE_FENCING,
    STATE_GENERATING,
    STATE_VALIDATING,
    JobSnapshot,
)
from webarchiver.url_identity import path_digest

GLOBAL_LIMITS = {
    "validation": {"wall_seconds": 10},
    "runtime": {"wall_seconds": 10},
}

CANONICAL_VALIDATION_FEEDBACK = json.dumps(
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


def _package_tree(marker: str) -> PackageTree:
    return PackageTree.from_entries(
        (
            PackageTreeEntry(
                path="router.py",
                data=("def run(ctx, request):\n" f"    return {marker!r}\n").encode(),
                mode=REGULAR_FILE_MODE,
            ),
            PackageTreeEntry(
                path="lifecycle.py",
                data=(
                    "LIMITS = {'validation': {}, 'runtime': {}}\n"
                    "def prepare(ctx):\n"
                    "    pass\n"
                    "def trial(ctx):\n"
                    "    pass\n"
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
        review_assets,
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
            "global_limits": lambda: GLOBAL_LIMITS,
            "selection_root": tmp_path / "selection",
            "run_root": tmp_path / "runs",
            "repo_root": project,
            "authoring_cgroup_root": tmp_path / "authoring-cgroup",
            "approved_knowledge_snapshot": ApprovedKnowledgeSnapshot.empty(),
        }
        arguments.update(overrides)
        return AgentWorkflowGenerator(**arguments)  # type: ignore[arg-type]

    return SimpleNamespace(
        adapter=adapter,
        engine=engine,
        maker=maker,
        layout=layout,
        project=project,
        publish=publish,
        tmp_path=tmp_path,
    )


def test_target_catalog_excludes_every_package_with_an_unfinished_writer(
    harness: SimpleNamespace,
) -> None:
    harness.publish(1, "eligible")
    harness.publish(2, "lifecycle-only-writer")
    harness.publish(3, "delete-fenced")
    with harness.maker() as db:
        db.add(SiteAiPackage(id=4, is_active=False))
        db.flush()
        db.add(
            ApexDomain(
                id=11,
                apex_hostname="writer.example",
                site_ai_package_id=2,
                site_ai_package_waiting=True,
            )
        )
        db.flush()
        db.add_all(
            (
                LlmJob(
                    id=12,
                    apex_domain_id=11,
                    target_package_id=2,
                    operation=OP_CHANGE,
                    state=STATE_AWAITING_REVIEW,
                    claim_epoch=0,
                ),
                LlmJob(
                    id=13,
                    apex_domain_id=None,
                    target_package_id=3,
                    operation=OP_DELETE,
                    state=STATE_FENCING,
                    claim_epoch=1,
                ),
            )
        )
        db.commit()

    observed: dict[str, object] = {}

    def choose_busy_package(**kwargs: object) -> SimpleNamespace:
        workspace = Path(kwargs["workspace"])
        catalog = json.loads((workspace / "catalog.json").read_text())
        observed["catalog"] = catalog
        observed["prompt"] = kwargs["prompt"]
        assert stat.S_IMODE(workspace.stat().st_mode) == 0o500
        assert stat.S_IMODE((workspace / "catalog.json").stat().st_mode) == 0o400
        assert (workspace / "packages" / "1" / "router.py").is_file()
        assert not (workspace / "packages" / "2").exists()
        assert not (workspace / "packages" / "3").exists()
        return SimpleNamespace(
            choice="reuse",
            package_id=2,
            metrics={"model_invoked": True},
        )

    generator = harness.adapter(target_selection=choose_busy_package)
    with pytest.raises(
        AgentWorkflowAdapterError,
        match="invalid or unavailable package decision",
    ):
        generator.select_target(
            _job(apex_id=10, target_package_id=None, operation=OP_SELECT)
        )

    catalog = observed["catalog"]
    prompt = observed["prompt"]
    assert isinstance(catalog, dict)
    assert isinstance(catalog["packages"], list)
    assert [row["package_id"] for row in catalog["packages"]] == [1]
    assert isinstance(prompt, str)
    assert "package 0 is intentionally unavailable" in prompt


def test_target_selection_returns_a_verified_negative_catalog_package(
    harness: SimpleNamespace,
) -> None:
    tree = harness.publish(-7, "selected")

    def choose(**kwargs: object) -> SimpleNamespace:
        workspace = Path(kwargs["workspace"])
        index = json.loads((workspace / "catalog.json").read_text())
        assert index["packages"] == [
            {
                "current_bindings": 0,
                "digest": tree.digest,
                "files": 2,
                "package_id": -7,
                "source": "packages/-7/",
                "source_bytes": sum(len(entry.data) for entry in tree.entries),
            }
        ]
        return SimpleNamespace(
            choice="reuse",
            package_id=-7,
            metrics={"turn_count": 1},
        )

    generator = harness.adapter(target_selection=choose)
    decision = generator.select_target(
        _job(apex_id=10, target_package_id=None, operation=OP_SELECT)
    )

    assert decision.kind is TargetKind.EXISTING
    assert decision.package_id == -7
    assert generator.last_selection_metrics == {
        "job_id": 91,
        "claim_epoch": 4,
        "catalog": {
            **generator.catalog_limits.payload(),
            "packages": 1,
            "files": 2,
            "source_bytes": sum(len(entry.data) for entry in tree.entries),
        },
        "agent": {"turn_count": 1},
    }


def test_empty_catalog_selects_create_without_invoking_a_model(
    harness: SimpleNamespace,
) -> None:
    called = False

    def select(**_kwargs: object) -> SimpleNamespace:
        nonlocal called
        called = True
        raise AssertionError("empty catalog must not invoke target selection")

    generator = harness.adapter(target_selection=select)
    decision = generator.select_target(
        _job(apex_id=10, target_package_id=None, operation=OP_SELECT)
    )

    assert decision.kind is TargetKind.CREATE
    assert called is False
    assert generator.last_selection_metrics is not None
    assert generator.last_selection_metrics["agent"] == {
        "model_invoked": False,
        "decision": "create_empty_catalog",
    }


@pytest.mark.parametrize("invalid_package_id", [True, 7.0, "7"])
def test_target_selection_does_not_coerce_a_malformed_package_id(
    harness: SimpleNamespace,
    invalid_package_id: object,
) -> None:
    harness.publish(7, "eligible")

    generator = harness.adapter(
        target_selection=lambda **_kwargs: SimpleNamespace(
            choice="reuse",
            package_id=invalid_package_id,
            metrics={},
        )
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="invalid or unavailable package decision",
    ):
        generator.select_target(
            _job(apex_id=10, target_package_id=None, operation=OP_SELECT)
        )


def test_adapter_conversation_binds_job_workspace_and_distinct_invocations(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "conversation-candidate"
    workspace.mkdir()
    for entry in _package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    observed: list[dict[str, object]] = []

    def generate(**kwargs: object) -> dict[str, object]:
        observed.append(dict(kwargs))
        report = _bind_visibility_attestation(
            kwargs["validate_candidate"](workspace),  # type: ignore[operator]
            workspace,
        )
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": report,
            "agent": {"turn_count": 1},
        }

    generator = harness.adapter(generation=generate)
    initial_job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
    )
    with (
        generator.generation_conversation(initial_job),
        package_asset_lock(harness.layout, 7) as asset_lease,
    ):
        first_handoff = asset_lease.authoring_handoff()
        assert (
            generator.generate(
                GenerationRequest(
                    job=initial_job,
                    workspace=workspace,
                    validation_feedback=None,
                    authoring_handoff=first_handoff,
                )
            )
            is GenerationDisposition.READY
        )
        digest = PackageTree.capture(workspace).digest
        revision_job = replace(
            initial_job,
            state=STATE_VALIDATING,
            candidate_digest=digest,
        )
        second_handoff = asset_lease.authoring_handoff()
        assert (
            generator.generate(
                GenerationRequest(
                    job=revision_job,
                    workspace=workspace,
                    validation_feedback=CANONICAL_VALIDATION_FEEDBACK,
                    authoring_handoff=second_handoff,
                )
            )
            is GenerationDisposition.READY
        )

    assert len(observed) == 2
    assert observed[0]["run_id"] == observed[1]["run_id"]
    assert observed[0]["conversation"] is observed[1]["conversation"]
    assert observed[0]["authoring_handoff"] is first_handoff
    assert observed[1]["authoring_handoff"] is second_handoff
    assert len(generator.generation_metrics_history) == 2
    first_metric, second_metric = generator.generation_metrics_history
    assert first_metric["conversation_id"] == second_metric["conversation_id"]
    assert (
        first_metric["generation_invocation_id"]
        != second_metric["generation_invocation_id"]
    )
    assert [
        first_metric["generation_invocations"],
        second_metric["generation_invocations"],
    ] == [1, 1]
    assert [first_metric["codex_turns"], second_metric["codex_turns"]] == [1, 1]


def _authoring_inputs_for_identity(
    *,
    apex_id: int = 10,
    hostname: str = "target.example",
    context: object | None = None,
) -> object:
    return adapter_module._AuthoringInputs(
        apex=SimpleNamespace(id=apex_id, apex_hostname=hostname),
        model_context=(
            {
                "entry_urls": [
                    "https://target.example/first",
                    "https://target.example/second",
                ],
                "subject_term": "stable subject",
            }
            if context is None
            else context
        ),
        sensitive_audit_values={},
    )


@pytest.mark.parametrize(
    "apex_id",
    (-(1 << 31), -1, 0, (1 << 31) - 1),
)
def test_authoring_identity_accepts_signed_int32_apex_ids(apex_id: int) -> None:
    job = _job(
        apex_id=apex_id,
        target_package_id=7,
        operation=OP_REUSE,
    )

    digest = adapter_module._authoring_conversation_identity_sha256(
        job,
        _authoring_inputs_for_identity(apex_id=apex_id),  # type: ignore[arg-type]
    )

    assert len(digest) == 64


@pytest.mark.parametrize(
    "job_id",
    (SIGNED_INT32_MIN, -1, 0, SIGNED_INT32_MAX),
)
def test_authoring_identity_accepts_signed_int32_job_ids(job_id: int) -> None:
    job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
        job_id=job_id,
    )

    digest = adapter_module._authoring_conversation_identity_sha256(
        job,
        _authoring_inputs_for_identity(),  # type: ignore[arg-type]
    )

    assert len(digest) == 64


@pytest.mark.parametrize(
    "job_id",
    (True, SIGNED_INT32_MIN - 1, SIGNED_INT32_MAX + 1),
)
def test_authoring_identity_rejects_non_signed_int32_job_ids(
    job_id: object,
) -> None:
    job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
        job_id=job_id,  # type: ignore[arg-type]
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="generation authoring identity is invalid",
    ):
        adapter_module._authoring_conversation_identity_sha256(
            job,
            _authoring_inputs_for_identity(),  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    "package_id",
    (SIGNED_INT32_MIN, -1, 1, SIGNED_INT32_MAX),
)
def test_authoring_identity_accepts_nondefault_signed_package_ids(
    package_id: int,
) -> None:
    job = _job(
        apex_id=10,
        target_package_id=package_id,
        operation=OP_REUSE,
    )

    digest = adapter_module._authoring_conversation_identity_sha256(
        job,
        _authoring_inputs_for_identity(),  # type: ignore[arg-type]
    )

    assert len(digest) == 64


@pytest.mark.parametrize(
    "package_id",
    (True, 0, SIGNED_INT32_MIN - 1, SIGNED_INT32_MAX + 1),
)
def test_authoring_identity_rejects_default_or_non_database_package_id(
    package_id: object,
) -> None:
    job = _job(
        apex_id=10,
        target_package_id=package_id,  # type: ignore[arg-type]
        operation=OP_REUSE,
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="generation authoring identity is invalid",
    ):
        adapter_module._authoring_conversation_identity_sha256(
            job,
            _authoring_inputs_for_identity(),  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    "apex_id",
    (-(1 << 31) - 1, 1 << 31, True),
)
def test_authoring_identity_rejects_non_signed_int32_apex_ids(
    apex_id: object,
) -> None:
    job = _job(
        apex_id=apex_id,  # type: ignore[arg-type]
        target_package_id=7,
        operation=OP_REUSE,
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="generation authoring identity is invalid",
    ):
        adapter_module._authoring_conversation_identity_sha256(
            job,
            _authoring_inputs_for_identity(
                apex_id=apex_id,  # type: ignore[arg-type]
            ),
        )


@pytest.mark.parametrize("apex_id", (-1, 0))
def test_candidate_baseline_lookup_does_not_treat_apex_id_as_absent(
    harness: SimpleNamespace,
    apex_id: int,
) -> None:
    generator = harness.adapter()
    baseline = review_assets.capture_candidate_knowledge_baseline(
        apex_domain_id=apex_id,
        candidate_scope_id="job-test",
    )
    generator._candidate_knowledge_review_baselines[(apex_id, "job-test")] = baseline

    assert (
        generator.candidate_knowledge_review_baseline(
            apex_domain_id=apex_id,
            candidate_scope_id="job-test",
        )
        is baseline
    )


@pytest.mark.parametrize(
    "drift",
    ("hostname", "subject", "entry_url", "review_instruction"),
)
def test_same_generation_conversation_rejects_authoring_context_drift(
    tmp_path: Path,
    drift: str,
) -> None:
    workspace = tmp_path / "candidate"
    workspace.mkdir()
    initial_job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
        instruction="stable review",
    )
    initial_inputs = _authoring_inputs_for_identity()
    changed_job = initial_job
    changed_inputs = initial_inputs
    if drift == "hostname":
        changed_inputs = _authoring_inputs_for_identity(hostname="changed.example")
    elif drift == "subject":
        changed_inputs = _authoring_inputs_for_identity(
            context={
                "entry_urls": [
                    "https://target.example/first",
                    "https://target.example/second",
                ],
                "subject_term": "changed subject",
            }
        )
    elif drift == "entry_url":
        changed_inputs = _authoring_inputs_for_identity(
            context={
                "entry_urls": [
                    "https://target.example/first",
                    "https://target.example/changed",
                ],
                "subject_term": "stable subject",
            }
        )
    else:
        changed_job = replace(initial_job, review_instruction="changed review")

    scope = adapter_module._AdapterGenerationConversation(
        job_id=initial_job.job_id,
        claim_epoch=initial_job.claim_epoch,
        apex_domain_id=initial_job.apex_domain_id,
        target_package_id=initial_job.target_package_id,
        operation=initial_job.operation,
        run_id="host-owned-conversation",
        initial_candidate_digest=None,
    )
    first_request = GenerationRequest(
        job=initial_job,
        workspace=workspace,
        validation_feedback=None,
        authoring_handoff=object(),  # type: ignore[arg-type]
    )
    scope.bind_request(
        first_request,
        workspace=workspace.resolve(strict=True),
        authoring_identity_sha256=(
            adapter_module._authoring_conversation_identity_sha256(
                initial_job,
                initial_inputs,  # type: ignore[arg-type]
            )
        ),
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="authoring identity changed",
    ):
        scope.bind_request(
            GenerationRequest(
                job=changed_job,
                workspace=workspace,
                validation_feedback=None,
                authoring_handoff=object(),  # type: ignore[arg-type]
            ),
            workspace=workspace.resolve(strict=True),
            authoring_identity_sha256=(
                adapter_module._authoring_conversation_identity_sha256(
                    changed_job,
                    changed_inputs,  # type: ignore[arg-type]
                )
            ),
        )

    assert scope.poisoned is True


def test_authoring_identity_allows_state_and_candidate_revision_only() -> None:
    initial_job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
        instruction="stable review",
    )
    revision_job = replace(
        initial_job,
        state=STATE_VALIDATING,
        candidate_digest="a" * 64,
    )
    inputs = _authoring_inputs_for_identity()

    assert adapter_module._authoring_conversation_identity_sha256(
        initial_job,
        inputs,  # type: ignore[arg-type]
    ) == adapter_module._authoring_conversation_identity_sha256(
        revision_job,
        inputs,  # type: ignore[arg-type]
    )


def test_authoring_identity_preserves_url_order_but_not_dict_insertion_order() -> None:
    job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
    )
    ordered = _authoring_inputs_for_identity(
        context={
            "entry_urls": ["https://target.example/a", "https://target.example/b"],
            "subject_term": "stable subject",
        }
    )
    reversed_urls = _authoring_inputs_for_identity(
        context={
            "entry_urls": ["https://target.example/b", "https://target.example/a"],
            "subject_term": "stable subject",
        }
    )
    reversed_keys = _authoring_inputs_for_identity(
        context={
            "subject_term": "stable subject",
            "entry_urls": ["https://target.example/a", "https://target.example/b"],
        }
    )

    ordered_digest = adapter_module._authoring_conversation_identity_sha256(
        job,
        ordered,  # type: ignore[arg-type]
    )
    assert ordered_digest != adapter_module._authoring_conversation_identity_sha256(
        job,
        reversed_urls,  # type: ignore[arg-type]
    )
    assert ordered_digest == adapter_module._authoring_conversation_identity_sha256(
        job,
        reversed_keys,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    "context",
    (
        {"entry_urls": ("https://target.example/a",)},
        {"entry_urls": [7]},
        {"subject_term": 7},
        {"unknown": "value"},
        [("entry_urls", ["https://target.example/a"])],
    ),
)
def test_authoring_identity_rejects_noncanonical_context(context: object) -> None:
    job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="authoring identity is invalid",
    ):
        adapter_module._authoring_conversation_identity_sha256(
            job,
            _authoring_inputs_for_identity(context=context),  # type: ignore[arg-type]
        )


def test_authoring_identity_rejects_a_wire_string_operation() -> None:
    malformed_job = replace(
        _job(
            apex_id=10,
            target_package_id=7,
            operation=OP_REUSE,
        ),
        operation="reuse",  # type: ignore[arg-type]
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="authoring identity is invalid",
    ):
        adapter_module._authoring_conversation_identity_sha256(
            malformed_job,
            _authoring_inputs_for_identity(),  # type: ignore[arg-type]
        )


def test_generation_conversation_resets_context_after_cleanup_failure(
    harness: SimpleNamespace,
) -> None:
    generator = harness.adapter()
    job = _job(apex_id=10, target_package_id=7, operation=OP_REUSE)

    class FailingRuntime:
        def close(self) -> None:
            raise RuntimeError("runtime cleanup sentinel")

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="generation conversation cleanup failed",
    ) as caught:
        with generator.generation_conversation(job):
            scope = generator._active_generation_conversation.get()
            assert scope is not None
            scope.runtime = FailingRuntime()  # type: ignore[assignment]

    assert "runtime cleanup sentinel" not in str(caught.value)
    assert generator._active_generation_conversation.get() is None


def test_generation_conversation_preserves_primary_and_cleanup_errors_and_resets_context(
    harness: SimpleNamespace,
) -> None:
    generator = harness.adapter()
    job = _job(apex_id=10, target_package_id=7, operation=OP_REUSE)
    primary = ValueError("primary sentinel")

    class FailingRuntime:
        def close(self) -> None:
            raise RuntimeError("runtime cleanup sentinel")

    with pytest.raises(ExceptionGroup) as caught:
        with generator.generation_conversation(job):
            scope = generator._active_generation_conversation.get()
            assert scope is not None
            scope.runtime = FailingRuntime()  # type: ignore[assignment]
            raise primary

    assert caught.value.message == "generation conversation body and cleanup failed"
    assert caught.value.exceptions[0] is primary
    assert isinstance(
        caught.value.exceptions[1],
        AgentWorkflowAdapterError,
    )
    assert generator._active_generation_conversation.get() is None


def test_generation_keeps_database_and_proxy_values_in_host_audit_only(
    harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS",
        "37",
    )
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS",
        "123456",
    )
    timeout_resolutions: list[str] = []

    def resolve_wall_time_limit() -> float:
        timeout_resolutions.append("resolved")
        return 2399.5

    monkeypatch.setattr(
        adapter_module,
        "autonomous_session_timeout_seconds",
        resolve_wall_time_limit,
    )
    broker_wall_limits: list[object] = []
    broker_entry_urls: list[object] = []
    real_broker = adapter_module.AuthoringToolBroker

    def recording_broker(**kwargs: object) -> object:
        broker_wall_limits.append(kwargs.get("wall_time_limit_seconds"))
        broker_entry_urls.append(kwargs.get("entry_urls"))
        return real_broker(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(adapter_module, "AuthoringToolBroker", recording_broker)
    database_url = "postgresql+psycopg://audit_user:db-secret@database.invalid/archive"
    proxy_url = "http://proxy_user:proxy-secret@proxy.invalid:8080"
    harness.engine.url = make_url(database_url)
    with harness.maker() as db:
        apex = db.get(ApexDomain, 10)
        assert apex is not None
        apex.notes_json = {"site_ai_subject_term": "structured subject"}
        db.add_all(
            (
                FullDomain(
                    id=20,
                    apex_domain_id=10,
                    subdomain=None,
                ),
                ProxyEndpoint(
                    id=22,
                    proxy_url=proxy_url,
                ),
            )
        )
        db.flush()
        db.add(
            GetUrl(
                id=21,
                full_domain_id=20,
                is_https=True,
                path="/entry",
                path_digest=path_digest("/entry"),
            )
        )
        db.commit()

    workspace = harness.tmp_path / "candidate"
    workspace.mkdir()
    for entry in _package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    captured: dict[str, object] = {}

    def generate(**kwargs: object) -> dict[str, object]:
        captured.update(kwargs)
        report = _bind_visibility_attestation(
            kwargs["validate_candidate"](workspace),  # type: ignore[operator]
            workspace,
        )
        assert report["status"] == "ok"
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": report,
        }

    generator = harness.adapter(generation=generate)
    validation_summary = {
        "status": "failed",
        "error_kinds": ["InvocationFailed"],
        "message": "candidate execution failed",
        "diagnostics": [
            {
                "kind": "InvocationFailed",
                "message": "candidate execution failed",
                "stage": "trial",
            }
        ],
    }
    with package_asset_lock(harness.layout, 7) as asset_lease:
        authoring_handoff = asset_lease.authoring_handoff()
        disposition = generator.generate(
            GenerationRequest(
                job=_job(
                    apex_id=10,
                    target_package_id=7,
                    operation=OP_REUSE,
                    instruction="Prefer the stable parser.",
                ),
                workspace=workspace,
                validation_feedback=json.dumps(
                    validation_summary,
                    separators=(",", ":"),
                ),
                authoring_handoff=authoring_handoff,
            )
        )

    assert disposition is GenerationDisposition.READY
    assert generator.last_audited_candidate is not None
    assert generator.last_audited_digest == PackageTree.capture(workspace).digest
    assert generator.last_candidate_visibility_attestation is not None
    assert (
        generator.last_candidate_visibility_attestation["candidate_digest"]
        == generator.last_audited_digest
    )
    assert str(captured["run_id"]).startswith("job-91-epoch-4-authoring-")
    assert captured["context"] == {
        "entry_urls": ["https://target.example/entry"],
        "subject_term": "structured subject",
        "validation_summary": validation_summary,
    }
    assert "review_instruction" not in captured["context"]
    capability = captured["authoring_mcp_env"]
    assert isinstance(capability, dict)
    assert set(capability) == {BROKER_SOCKET_ENV, BROKER_TOKEN_ENV}
    assert len(capability[BROKER_TOKEN_ENV]) == 64
    assert "DATABASE" not in json.dumps(capability).upper()
    assert captured["authoring_tool_call_limit"] == 37
    assert captured["authoring_uncached_token_limit"] == 123456
    assert timeout_resolutions == ["resolved"]
    assert broker_wall_limits == [2399.5]
    assert broker_entry_urls == [("https://target.example/entry",)]
    assert captured["authoring_wall_time_limit_seconds"] == 2399.5
    assert captured["authoring_handoff"] is authoring_handoff
    assert captured["forbidden_boundary_values"] == {
        "WEBARCHIVER_DATABASE_URL": database_url,
        "WEBARCHIVER_PROXY_URL_0": proxy_url,
    }
    model_input = json.dumps(
        {
            "apex": vars(captured["apex"]),
            "context": captured["context"],
            "build_prompt": captured["build_prompt"],
        },
        sort_keys=True,
    )
    for secret in (database_url, "db-secret", proxy_url, "proxy-secret"):
        assert secret not in model_input


@pytest.mark.parametrize(
    "value",
    (
        "",
        "not-json",
        "{}",
        "[]",
        "null",
        '{"value":NaN}',
        '{"message":"' + ("x" * 4000) + '"}',
    ),
)
def test_validation_summary_must_be_a_bounded_finite_json_object(
    value: str,
) -> None:
    with pytest.raises(
        AgentWorkflowAdapterError,
        match="validation feedback is invalid",
    ):
        adapter_module._decode_validation_summary(value)


@pytest.mark.parametrize("value", ("", "not-json", "{}"))
def test_generation_rejects_invalid_validation_feedback_before_broker_or_model(
    harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    value: str,
) -> None:
    workspace = harness.tmp_path / "invalid-feedback-candidate"
    workspace.mkdir()
    broker_starts: list[dict[str, object]] = []
    model_starts: list[dict[str, object]] = []

    def start_broker(**kwargs: object) -> object:
        broker_starts.append(dict(kwargs))
        raise AssertionError("invalid validation feedback must not start the broker")

    def start_model(**kwargs: object) -> dict[str, object]:
        model_starts.append(dict(kwargs))
        raise AssertionError("invalid validation feedback must not start the model")

    monkeypatch.setattr(adapter_module, "AuthoringToolBroker", start_broker)
    generator = harness.adapter(generation=start_model)

    with package_asset_lock(harness.layout, 7) as asset_lease:
        with pytest.raises(
            AgentWorkflowAdapterError,
            match="validation feedback is invalid",
        ):
            generator.generate(
                GenerationRequest(
                    job=_job(
                        apex_id=10,
                        target_package_id=7,
                        operation=OP_REUSE,
                    ),
                    workspace=workspace,
                    validation_feedback=value,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )

    assert broker_starts == []
    assert model_starts == []


def test_authoring_budget_context_fails_closed_when_uncached_limit_is_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS",
        "0",
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="authoring stream budget is not configured",
    ):
        adapter_module._current_authoring_budget_limits()


def test_generation_pins_and_attests_the_configured_reference_snapshot(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "pinned-candidate"
    workspace.mkdir()
    for entry in _package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)
    reference = harness.tmp_path / "pinned-reference"
    reference.mkdir()
    reference_sha256 = "d" * 64
    captured: dict[str, object] = {}

    def generate(**kwargs: object) -> dict[str, object]:
        captured.update(kwargs)
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": _validation_attestation(workspace),
            "reference_snapshot": {
                "status": "ok",
                "sha256": reference_sha256,
            },
        }

    generator = harness.adapter(
        generation=generate,
        agent_reference_root=reference,
        agent_reference_sha256=reference_sha256,
    )
    with package_asset_lock(harness.layout, 7) as asset_lease:
        disposition = generator.generate(
            GenerationRequest(
                job=_job(
                    apex_id=10,
                    target_package_id=7,
                    operation=OP_REUSE,
                ),
                workspace=workspace,
                validation_feedback=None,
                authoring_handoff=asset_lease.authoring_handoff(),
            )
        )

    assert disposition is GenerationDisposition.READY
    assert captured["agent_reference_root"] == reference
    assert captured["agent_reference_sha256"] == reference_sha256
    assert generator.last_reference_snapshot == {
        "status": "ok",
        "sha256": reference_sha256,
    }


def test_generation_revision_reuses_the_first_reference_baseline(
    harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = harness.tmp_path / "revision-candidate"
    workspace.mkdir()
    for entry in _package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    live_source = harness.project / "src" / "runtime_marker.py"
    live_source.parent.mkdir(parents=True)
    live_source.write_text("RUNTIME_MARKER = 'first'\n")
    first_payload = live_source.read_bytes()
    first_sha256 = sha256(first_payload).hexdigest()

    broker_references: list[tuple[Path, object, str, str, dict[str, str]]] = []
    real_broker = adapter_module.AuthoringToolBroker

    def recording_broker(**kwargs: object) -> object:
        broker_references.append(
            (
                Path(kwargs["reference_root"]),
                kwargs["reference_sha256"],
                str(kwargs["capability_profile"]),
                str(kwargs["candidate_knowledge_scope_id"]),
                dict(kwargs["candidate_knowledge_baseline"]),
            )
        )
        return real_broker(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(adapter_module, "AuthoringToolBroker", recording_broker)

    generation_references: list[tuple[Path, object, str]] = []
    builder_payloads: list[bytes] = []

    def generate(**kwargs: object) -> dict[str, object]:
        reference_root = Path(kwargs["agent_reference_root"])
        expected_sha256 = kwargs["agent_reference_sha256"]
        if expected_sha256 is None:
            payload = live_source.read_bytes()
            builder_payloads.append(payload)
            reference_root.mkdir(parents=True)
            (reference_root / "runtime_marker.py").write_bytes(payload)

        snapshot_payload = (reference_root / "runtime_marker.py").read_bytes()
        snapshot_sha256 = sha256(snapshot_payload).hexdigest()
        if expected_sha256 is not None:
            assert snapshot_sha256 == expected_sha256
        generation_references.append((reference_root, expected_sha256, snapshot_sha256))
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": _validation_attestation(workspace),
            "reference_snapshot": {
                "status": "ok",
                "sha256": snapshot_sha256,
            },
        }

    generator = harness.adapter(generation=generate)

    def run_once(*, validation_feedback: str | None, claim_epoch: int) -> None:
        with package_asset_lock(harness.layout, 7) as asset_lease:
            disposition = generator.generate(
                GenerationRequest(
                    job=_job(
                        apex_id=10,
                        target_package_id=7,
                        operation=OP_REUSE,
                        claim_epoch=claim_epoch,
                    ),
                    workspace=workspace,
                    validation_feedback=validation_feedback,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )
        assert disposition is GenerationDisposition.READY

    run_once(validation_feedback=None, claim_epoch=4)
    live_source.write_text("RUNTIME_MARKER = 'second'\n")
    second_live_sha256 = sha256(live_source.read_bytes()).hexdigest()
    run_once(validation_feedback=CANONICAL_VALIDATION_FEEDBACK, claim_epoch=9)

    first_root = generation_references[0][0]
    assert generation_references == [
        (first_root, None, first_sha256),
        (first_root, first_sha256, first_sha256),
    ]
    assert broker_references == [
        (first_root, None, "fresh_authoring", "job-91", {}),
        (first_root, first_sha256, "validation_revision", "job-91", {}),
    ]
    assert builder_payloads == [first_payload]
    assert second_live_sha256 != first_sha256
    assert (first_root / "runtime_marker.py").read_bytes() == first_payload


def test_fresh_invocations_seal_candidate_knowledge_and_revision_reuses_baseline(
    harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        review_assets,
        "scripts_root",
        lambda: harness.tmp_path / "knowledge-scripts",
    )
    workspace = harness.tmp_path / "knowledge-baseline-candidate"
    workspace.mkdir()
    for entry in _package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)
    reference = harness.tmp_path / "knowledge-baseline-reference"
    reference.mkdir()
    reference_sha256 = "b" * 64

    old_path = "candidate/principles/earlier.md"
    new_path = "candidate/site-types/forums/current.md"
    review_assets.write_candidate_knowledge(
        old_path,
        "Generic guidance retained from an earlier invocation.",
        apex_domain_id=10,
        candidate_scope_id="job-91",
    )
    initial = review_assets.candidate_knowledge_snapshot(
        apex_domain_id=10,
        candidate_scope_id="job-91",
    )
    broker_baselines: list[dict[str, str]] = []
    real_broker = adapter_module.AuthoringToolBroker

    def recording_broker(**kwargs: object) -> object:
        broker_baselines.append(dict(kwargs["candidate_knowledge_baseline"]))
        return real_broker(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(adapter_module, "AuthoringToolBroker", recording_broker)
    generation_calls = 0

    def generate(**_kwargs: object) -> dict[str, object]:
        nonlocal generation_calls
        generation_calls += 1
        if generation_calls == 1:
            review_assets.write_candidate_knowledge(
                new_path,
                "Generic guidance proposed by the current invocation.",
                apex_domain_id=10,
                candidate_scope_id="job-91",
            )
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": _validation_attestation(workspace),
            "reference_snapshot": {
                "status": "ok",
                "sha256": reference_sha256,
            },
        }

    generator = harness.adapter(
        generation=generate,
        agent_reference_root=reference,
        agent_reference_sha256=reference_sha256,
    )

    def run_once(*, validation_feedback: str | None, claim_epoch: int) -> None:
        with package_asset_lock(harness.layout, 7) as asset_lease:
            assert (
                generator.generate(
                    GenerationRequest(
                        job=_job(
                            apex_id=10,
                            target_package_id=7,
                            operation=OP_REUSE,
                            claim_epoch=claim_epoch,
                        ),
                        workspace=workspace,
                        validation_feedback=validation_feedback,
                        authoring_handoff=asset_lease.authoring_handoff(),
                    )
                )
                is GenerationDisposition.READY
            )

    run_once(validation_feedback=None, claim_epoch=4)
    after_first = review_assets.candidate_knowledge_snapshot(
        apex_domain_id=10,
        candidate_scope_id="job-91",
    )
    run_once(validation_feedback=CANONICAL_VALIDATION_FEEDBACK, claim_epoch=5)
    run_once(validation_feedback=None, claim_epoch=6)

    assert set(initial) == {old_path}
    assert set(after_first) == {old_path, new_path}
    assert broker_baselines == [initial, initial, after_first]
    sealed = generator.candidate_knowledge_review_baseline(
        apex_domain_id=10,
        candidate_scope_id="job-91",
    )
    assert sealed is not None
    assert sealed.as_dict() == after_first
    durable = review_assets.load_candidate_knowledge_invocation_baseline(
        apex_domain_id=10,
        candidate_scope_id="job-91",
    )
    assert durable == sealed


def test_generation_fails_closed_without_the_pinned_reference_attestation(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "unattested-candidate"
    workspace.mkdir()
    for entry in _package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)
    reference = harness.tmp_path / "unattested-reference"
    reference.mkdir()
    reference_sha256 = "e" * 64
    generator = harness.adapter(
        generation=lambda **_kwargs: {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": _validation_attestation(workspace),
        },
        agent_reference_root=reference,
        agent_reference_sha256=reference_sha256,
    )

    with package_asset_lock(harness.layout, 7) as asset_lease:
        with pytest.raises(
            AgentWorkflowAdapterError,
            match="did not attest the pinned agent reference snapshot",
        ):
            generator.generate(
                GenerationRequest(
                    job=_job(
                        apex_id=10,
                        target_package_id=7,
                        operation=OP_REUSE,
                    ),
                    workspace=workspace,
                    validation_feedback=None,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )


def test_adapter_reuses_round_approved_snapshot_across_generation_revisions(
    harness: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        review_assets,
        "scripts_root",
        lambda: harness.tmp_path / "knowledge-scripts",
    )
    review_assets.ensure_global_knowledge(
        [("principles/stable.md", "round-start bytes")]
    )
    workspace = harness.tmp_path / "snapshot-candidate"
    workspace.mkdir()
    for entry in _package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    observed: list[str] = []
    broker_snapshots: list[review_assets.ApprovedKnowledgeSnapshot] = []
    broker_limits: list[int] = []

    class RecordingBroker:
        def __init__(self, **kwargs: object) -> None:
            snapshot = kwargs["approved_knowledge_snapshot"]
            assert isinstance(snapshot, review_assets.ApprovedKnowledgeSnapshot)
            broker_snapshots.append(snapshot)
            self.limit = int(kwargs["tool_call_limit"])
            broker_limits.append(self.limit)
            self.binding = str(kwargs["usage_binding"])
            self.ledger_id = f"{len(broker_snapshots):032x}"
            self.sealed = False

        @contextmanager
        def serve(self):
            try:
                yield SimpleNamespace(environment=lambda: {})
            finally:
                self.sealed = True

        def usage_snapshot(self) -> dict[str, object]:
            return {
                "profile": "webarchiver-authoring-tool-usage-v1",
                "ledger_id": self.ledger_id,
                "usage_binding": self.binding,
                "state": "sealed" if self.sealed else "active",
                "limit": self.limit,
                "attempted_tool_calls": 0,
                "accepted_tool_calls": 0,
                "completed_tool_calls": 0,
                "failed_tool_calls": 0,
                "in_flight_tool_calls": 0,
                "rejected_tool_calls": 0,
                "response_delivery_failures": 0,
                "exhausted": False,
            }

        def audit_snapshot(self) -> dict[str, object]:
            return {
                "profile": "webarchiver-authoring-tool-audit-v4",
                "ledger_id": self.ledger_id,
                "usage_binding": self.binding,
                "state": "sealed" if self.sealed else "active",
                "events": [],
                "closure": {
                    "profile": "webarchiver-authoring-closure-audit-v2",
                    "lifetime_state": "sealed" if self.sealed else "active",
                    "state": "open",
                    "events": [],
                },
            }

    monkeypatch.setattr(adapter_module, "AuthoringToolBroker", RecordingBroker)

    def generate(**kwargs: object) -> dict[str, object]:
        assert kwargs["authoring_mcp_env"] == {}
        assert kwargs["authoring_tool_call_limit"] == broker_limits[-1]
        item = broker_snapshots[-1].get("principles/stable.md")
        assert item is not None
        observed.append(item.payload.decode("utf-8"))
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": _validation_attestation(workspace),
        }

    generator = harness.adapter(
        generation=generate,
        approved_knowledge_snapshot=None,
    )

    def run_once(adapter: AgentWorkflowGenerator) -> None:
        with package_asset_lock(harness.layout, 7) as asset_lease:
            disposition = adapter.generate(
                GenerationRequest(
                    job=_job(
                        apex_id=10,
                        target_package_id=7,
                        operation=OP_REUSE,
                    ),
                    workspace=workspace,
                    validation_feedback=None,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )
        assert disposition is GenerationDisposition.READY

    run_once(generator)
    review_assets.write_reviewed_global_knowledge(
        "principles/stable.md",
        "promoted between revisions",
        expected_approved_sha256=review_assets.approved_knowledge_sha256(
            "principles/stable.md"
        ),
    )
    run_once(generator)
    run_once(
        harness.adapter(
            generation=generate,
            approved_knowledge_snapshot=None,
        )
    )

    assert observed == [
        "round-start bytes",
        "round-start bytes",
        "promoted between revisions",
    ]
    assert broker_snapshots[0] is broker_snapshots[1]
    assert broker_snapshots[2] is not broker_snapshots[1]
    assert len(generator.generation_metrics_history) == 2
    first_usage = generator.generation_metrics_history[0]["authoring_tool_usage"]
    second_usage = generator.generation_metrics_history[1]["authoring_tool_usage"]
    assert first_usage["state"] == second_usage["state"] == "sealed"
    assert first_usage["ledger_id"] != second_usage["ledger_id"]
    assert first_usage["usage_binding"] != second_usage["usage_binding"]
    assert (
        generator.generation_metrics_history[0]["run_id"]
        != first_usage["usage_binding"]
    )
    assert (
        generator.generation_metrics_history[0]["generation_invocation_id"]
        == first_usage["usage_binding"]
    )
    latest = generator.last_generation_metrics
    history_latest = generator.generation_metrics_history[-1]
    assert latest is not None
    assert latest is not history_latest
    assert latest["authoring_tool_usage"] is not history_latest["authoring_tool_usage"]
    assert latest["authoring_tool_audit"] is not history_latest["authoring_tool_audit"]
    latest["authoring_tool_usage"]["state"] = "mutated"  # type: ignore[index]
    assert history_latest["authoring_tool_usage"]["state"] == "sealed"  # type: ignore[index]
    history_latest["authoring_tool_audit"]["events"].append(  # type: ignore[index,union-attr]
        {"sequence": "mutated"}
    )
    assert latest["authoring_tool_audit"]["events"] == []  # type: ignore[index]


def test_generation_failure_records_sealed_broker_usage_without_masking_error(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "failed-generation-candidate"
    workspace.mkdir()

    class GenerationFailure(RuntimeError):
        def __init__(self) -> None:
            self.metrics = {
                "elapsed_seconds": 1.25,
                "model_invoked": True,
                "run_id": "provider-controlled-run-id",
                "authoring_tool_audit": {
                    "events": [
                        {
                            "tool_name": "provider-private-tool-name",
                            "arguments": "provider-private-arguments",
                        }
                    ]
                },
            }
            super().__init__("original generation failure")

    failure = GenerationFailure()

    def generate(**_kwargs: object) -> dict[str, object]:
        raise failure

    generator = harness.adapter(generation=generate)
    with package_asset_lock(harness.layout, 7) as asset_lease:
        with pytest.raises(GenerationFailure) as raised:
            generator.generate(
                GenerationRequest(
                    job=_job(
                        apex_id=10,
                        target_package_id=7,
                        operation=OP_REUSE,
                    ),
                    workspace=workspace,
                    validation_feedback=None,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )

    assert raised.value is failure
    assert len(generator.generation_metrics_history) == 1
    metric = generator.generation_metrics_history[0]
    usage = metric["authoring_tool_usage"]
    assert metric["elapsed_seconds"] == 1.25
    assert metric["run_id"] != "provider-controlled-run-id"
    assert usage["state"] == "sealed"
    assert usage["accepted_tool_calls"] == 0
    assert usage["usage_binding"] != metric["run_id"]
    assert usage["usage_binding"] == metric["generation_invocation_id"]
    audit = metric["authoring_tool_audit"]
    assert audit["state"] == "sealed"
    assert audit["ledger_id"] == usage["ledger_id"]
    assert audit["events"] == []
    audit_paths = list(
        (harness.tmp_path / "runs").glob(
            "job-*-authoring-*/audit/supervisor_events.jsonl"
        )
    )
    assert len(audit_paths) == 1
    persisted = audit_paths[0].read_text(encoding="utf-8")
    event = json.loads(persisted)
    assert event == {"event": "authoring_tool_audit", **audit}
    assert "provider-private" not in persisted


def test_public_metrics_cannot_spoof_private_generation_failure_ledger(
    harness: SimpleNamespace,
) -> None:
    generator = harness.adapter(generation=lambda **_kwargs: {})
    # The benchmark accessor accepts the exact production adapter, but never
    # treats its mutable public telemetry as provenance for failure taxonomy.
    generator.generation_metrics_history.append(
        {
            "generation_failure": {
                "profile": "webarchiver-site-ai-generation-failure-v1",
                "phase": "provider_turn",
                "action": "transport_error",
            }
        }
    )
    assert agent_workflow_generation_failure(generator, 1) is None


def test_non_mapping_generation_result_still_records_sealed_audit(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "non-mapping-generation-candidate"
    workspace.mkdir()
    generator = harness.adapter(generation=lambda **_kwargs: "invalid")

    with package_asset_lock(harness.layout, 7) as asset_lease:
        with pytest.raises(
            AgentWorkflowAdapterError,
            match="invalid result",
        ):
            generator.generate(
                GenerationRequest(
                    job=_job(
                        apex_id=10,
                        target_package_id=7,
                        operation=OP_REUSE,
                    ),
                    workspace=workspace,
                    validation_feedback=None,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )

    assert len(generator.generation_metrics_history) == 1
    metric = generator.generation_metrics_history[0]
    assert metric["authoring_tool_usage"]["state"] == "sealed"
    assert metric["authoring_tool_audit"]["state"] == "sealed"


def test_invalid_broker_audit_is_replaced_without_retaining_raw_values(
    harness: SimpleNamespace,
) -> None:
    secret = "PRIVATE_INVALID_AUDIT"
    run_id = "job-91-authoring-invalid-audit"

    class Broker:
        @staticmethod
        def usage_snapshot() -> dict[str, object]:
            return {
                "profile": "webarchiver-authoring-tool-usage-v1",
                "ledger_id": "a" * 32,
                "usage_binding": run_id,
                "state": "sealed",
                "limit": 10,
                "attempted_tool_calls": 0,
                "accepted_tool_calls": 0,
                "completed_tool_calls": 0,
                "failed_tool_calls": 0,
                "in_flight_tool_calls": 0,
                "rejected_tool_calls": 0,
                "response_delivery_failures": 0,
                "exhausted": False,
            }

        @staticmethod
        def audit_snapshot() -> dict[str, object]:
            return {
                "profile": "webarchiver-authoring-tool-audit-v4",
                "ledger_id": "a" * 32,
                "usage_binding": run_id,
                "state": "sealed",
                "events": [],
                "closure": {
                    "profile": "webarchiver-authoring-closure-audit-v2",
                    "lifetime_state": "sealed",
                    "state": "open",
                    "events": [],
                    "raw_result": secret,
                },
            }

    generator = harness.adapter()
    with pytest.raises(
        AgentWorkflowAdapterError,
        match="audit is unavailable",
    ):
        generator._record_generation_usage(
            {"authoring_tool_audit": {"provider_raw": secret}},
            broker=Broker(),  # type: ignore[arg-type]
            run_id=run_id,
            expected_limit=10,
            preserve_error=False,
        )

    rendered = json.dumps(generator.generation_metrics_history, sort_keys=True)
    assert secret not in rendered
    assert generator.generation_metrics_history[-1]["authoring_tool_audit"] == {
        "profile": "unavailable",
        "usage_binding": run_id,
        "state": "unavailable",
        "events": [],
    }


@pytest.mark.parametrize(
    "case",
    (
        "missing",
        "not_mapping",
        "empty",
        "failed_status",
        "empty_digest",
        "non_hex_digest",
        "mismatched_digest",
    ),
)
def test_candidate_ready_requires_a_valid_static_validation_attestation(
    harness: SimpleNamespace,
    case: str,
) -> None:
    workspace = harness.tmp_path / f"invalid-validation-{case}"
    workspace.mkdir()
    for entry in _package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    invalid_validation: object
    if case == "not_mapping":
        invalid_validation = "invalid"
    elif case == "empty":
        invalid_validation = {}
    elif case == "failed_status":
        invalid_validation = {
            "status": "failed",
            "candidate_digest": PackageTree.capture(workspace).digest,
        }
    elif case == "empty_digest":
        invalid_validation = {"status": "ok", "candidate_digest": ""}
    elif case == "mismatched_digest":
        actual_digest = PackageTree.capture(workspace).digest
        invalid_validation = {
            "status": "ok",
            "candidate_digest": ("a" * 64 if actual_digest != "a" * 64 else "b" * 64),
        }
    else:
        invalid_validation = {"status": "ok", "candidate_digest": "G" * 64}

    def generate(**_kwargs: object) -> dict[str, object]:
        result: dict[str, object] = {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
        }
        if case != "missing":
            result["validation"] = invalid_validation
        return result

    generator = harness.adapter(generation=generate)
    with package_asset_lock(harness.layout, 7) as asset_lease:
        with pytest.raises(
            AgentWorkflowAdapterError,
            match=(
                "changed after static validation"
                if case == "mismatched_digest"
                else "invalid validation attestation"
            ),
        ):
            generator.generate(
                GenerationRequest(
                    job=_job(
                        apex_id=10,
                        target_package_id=7,
                        operation=OP_REUSE,
                    ),
                    workspace=workspace,
                    validation_feedback=None,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )


@pytest.mark.parametrize(
    "case",
    ("missing", "digest_mismatch", "failed_audit", "extra_key"),
)
def test_candidate_ready_requires_digest_bound_visibility_attestation(
    harness: SimpleNamespace,
    case: str,
) -> None:
    workspace = harness.tmp_path / f"invalid-visibility-{case}"
    workspace.mkdir()
    for entry in _package_tree("candidate").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)
    validation = deepcopy(_validation_attestation(workspace))
    if case == "missing":
        del validation[CANDIDATE_VISIBILITY_ATTESTATION_KEY]
    else:
        attestation = validation[CANDIDATE_VISIBILITY_ATTESTATION_KEY]
        assert isinstance(attestation, dict)
        if case == "digest_mismatch":
            attestation["candidate_digest"] = "0" * 64
        elif case == "failed_audit":
            audit = attestation["audit"]
            assert isinstance(audit, dict)
            audit["passed"] = False
        else:
            attestation["unexpected"] = True

    generator = harness.adapter(
        generation=lambda **_kwargs: {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
            "validation": validation,
        }
    )
    with package_asset_lock(harness.layout, 7) as asset_lease:
        with pytest.raises(
            AgentWorkflowAdapterError,
            match="invalid visibility attestation",
        ):
            generator.generate(
                GenerationRequest(
                    job=_job(
                        apex_id=10,
                        target_package_id=7,
                        operation=OP_REUSE,
                    ),
                    workspace=workspace,
                    validation_feedback=None,
                    authoring_handoff=asset_lease.authoring_handoff(),
                )
            )
    assert generator.last_audited_candidate is None
    assert generator.last_candidate_visibility_attestation is None


def test_refusal_retains_only_host_validated_visibility_audited_draft(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "validated-refusal"
    workspace.mkdir()
    for entry in _package_tree("validated-refusal").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    def generation(**kwargs: object) -> dict[str, object]:
        assert (
            _validate_draft_through_broker(
                kwargs["authoring_mcp_env"]  # type: ignore[arg-type]
            )["status"]
            == "ok"
        )
        return {"status": "refused", "reason": "cannot prove completeness"}

    generator = harness.adapter(generation=generation)
    with package_asset_lock(harness.layout, 7) as asset_lease:
        disposition = generator.generate(
            GenerationRequest(
                job=_job(
                    apex_id=10,
                    target_package_id=7,
                    operation=OP_REUSE,
                ),
                workspace=workspace,
                validation_feedback=None,
                authoring_handoff=asset_lease.authoring_handoff(),
            )
        )

    assert disposition is GenerationDisposition.STOP
    assert generator.last_audited_candidate is not None
    assert generator.last_audited_digest == PackageTree.capture(workspace).digest
    assert generator.last_candidate_visibility_attestation is not None


def test_refusal_without_broker_validation_is_not_retained(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "unvalidated-refusal"
    workspace.mkdir()
    for entry in _package_tree("unvalidated-refusal").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    generator = harness.adapter(
        generation=lambda **_kwargs: {
            "status": "refused",
            "reason": "cannot prove completeness",
        }
    )
    with package_asset_lock(harness.layout, 7) as asset_lease:
        disposition = generator.generate(
            GenerationRequest(
                job=_job(
                    apex_id=10,
                    target_package_id=7,
                    operation=OP_REUSE,
                ),
                workspace=workspace,
                validation_feedback=None,
                authoring_handoff=asset_lease.authoring_handoff(),
            )
        )

    assert disposition is GenerationDisposition.STOP
    assert generator.last_audited_candidate is None


def test_later_refusal_retains_prior_draft_without_relabeling_its_generation(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "prior-audit-refusal"
    workspace.mkdir()
    for entry in _package_tree("prior-audit-refusal").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    calls = 0

    def generation(**_kwargs: object) -> dict[str, object]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "status": "candidate_ready",
                "candidate_dir": str(workspace),
                "validation": _validation_attestation(workspace),
            }
        return {"status": "refused", "reason": "cannot prove completeness"}

    generator = harness.adapter(generation=generation)
    with package_asset_lock(harness.layout, 7) as asset_lease:
        request = GenerationRequest(
            job=_job(
                apex_id=10,
                target_package_id=7,
                operation=OP_REUSE,
            ),
            workspace=workspace,
            validation_feedback=None,
            authoring_handoff=asset_lease.authoring_handoff(),
        )
        assert generator.generate(request) is GenerationDisposition.READY
        prior_tree = generator.last_audited_candidate
        prior_attestation = generator.last_candidate_visibility_attestation
        assert generator.last_audited_candidate_generation == 1

        assert generator.generate(request) is GenerationDisposition.STOP

    assert generator.last_audited_candidate is prior_tree
    assert generator.last_candidate_visibility_attestation is prior_attestation
    assert generator.last_audited_candidate_generation == 1


def test_refusal_after_validated_tree_change_is_not_retained(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "changed-refusal"
    workspace.mkdir()
    for entry in _package_tree("before").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    def generation(**kwargs: object) -> dict[str, object]:
        assert (
            _validate_draft_through_broker(
                kwargs["authoring_mcp_env"]  # type: ignore[arg-type]
            )["status"]
            == "ok"
        )
        (workspace / "router.py").write_text(
            "def run(ctx, request):\n    return 'changed'\n",
            encoding="utf-8",
        )
        return {"status": "refused", "reason": "changed after validation"}

    generator = harness.adapter(generation=generation)
    with package_asset_lock(harness.layout, 7) as asset_lease:
        disposition = generator.generate(
            GenerationRequest(
                job=_job(
                    apex_id=10,
                    target_package_id=7,
                    operation=OP_REUSE,
                ),
                workspace=workspace,
                validation_feedback=None,
                authoring_handoff=asset_lease.authoring_handoff(),
            )
        )

    assert disposition is GenerationDisposition.STOP
    assert generator.last_audited_candidate is None


def test_refusal_with_visibility_leak_is_not_retained(
    harness: SimpleNamespace,
) -> None:
    workspace = harness.tmp_path / "leaking-refusal"
    workspace.mkdir()
    for entry in _package_tree("safe").entries:
        target = workspace.joinpath(*entry.path.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(entry.data)

    secret = "postgresql://refusal-secret@example.invalid/db"
    with harness.maker() as db:
        monkey_url = str(db.get_bind().url)

    def generation(**kwargs: object) -> dict[str, object]:
        (workspace / "router.py").write_text(
            f"# {monkey_url}\ndef run(ctx, request):\n    return None\n",
            encoding="utf-8",
        )
        assert (
            _validate_draft_through_broker(
                kwargs["authoring_mcp_env"]  # type: ignore[arg-type]
            )["status"]
            == "ok"
        )
        return {"status": "refused", "reason": secret}

    generator = harness.adapter(generation=generation)
    with package_asset_lock(harness.layout, 7) as asset_lease:
        disposition = generator.generate(
            GenerationRequest(
                job=_job(
                    apex_id=10,
                    target_package_id=7,
                    operation=OP_REUSE,
                ),
                workspace=workspace,
                validation_feedback=None,
                authoring_handoff=asset_lease.authoring_handoff(),
            )
        )

    assert disposition is GenerationDisposition.STOP
    assert generator.last_audited_candidate is None
