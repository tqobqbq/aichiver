from __future__ import annotations

import json
import stat
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from webarchiver.db.models import (
    ApexDomain,
    Base,
    FullDomain,
    GetUrl,
    LlmJob,
    ProxyEndpoint,
    SiteAiPackage,
)
from webarchiver.site_ai.agent_workflow_adapter import (
    AgentWorkflowAdapterError,
    AgentWorkflowGenerator,
)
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
    PACKAGE_ACTIVE,
    PACKAGE_UPDATING,
    STATE_AWAITING_REVIEW,
    STATE_FENCING,
    STATE_GENERATING,
    JobSnapshot,
)


GLOBAL_LIMITS = {
    "validation": {"wall_seconds": 10},
    "runtime": {"wall_seconds": 10},
}


def _package_tree(marker: str) -> PackageTree:
    return PackageTree.from_entries(
        (
            PackageTreeEntry(
                path="router.py",
                data=(
                    "def run(ctx, request):\n"
                    f"    return {marker!r}\n"
                ).encode(),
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


def _job(
    *,
    apex_id: int,
    target_package_id: int | None,
    operation: str,
    instruction: str | None = None,
) -> JobSnapshot:
    return JobSnapshot(
        job_id=91,
        apex_domain_id=apex_id,
        target_package_id=target_package_id,
        operation=operation,
        state=STATE_GENERATING,
        review_instruction=instruction,
        candidate_digest=None,
        claim_owner="worker",
        claim_epoch=4,
        claim_expires_at=None,
    )


@pytest.fixture
def harness(tmp_path: Path) -> SimpleNamespace:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine, expire_on_commit=False, future=True)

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
        db.add(SiteAiPackage(id=0, status=PACKAGE_ACTIVE))
        db.add(
            ApexDomain(
                id=10,
                apex_hostname="target.example",
                site_ai_package_id=0,
                pending_site_ai_package_id=None,
                site_ai_package_waiting=True,
                is_deleted=False,
            )
        )
        db.commit()

    @contextmanager
    def sessions():
        with maker() as db:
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
            db.add(SiteAiPackage(id=package_id, status=PACKAGE_ACTIVE))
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
        db.add_all(
            (
                ApexDomain(
                    id=11,
                    apex_hostname="writer.example",
                    site_ai_package_id=2,
                    site_ai_package_waiting=True,
                    is_deleted=False,
                ),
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
                SiteAiPackage(id=4, status=PACKAGE_UPDATING),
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


def test_target_selection_returns_only_a_verified_catalog_package(
    harness: SimpleNamespace,
) -> None:
    tree = harness.publish(7, "selected")

    def choose(**kwargs: object) -> SimpleNamespace:
        workspace = Path(kwargs["workspace"])
        index = json.loads((workspace / "catalog.json").read_text())
        assert index["packages"] == [
            {
                "current_bindings": 0,
                "digest": tree.digest,
                "files": 2,
                "package_id": 7,
                "source": "packages/7/",
                "source_bytes": sum(len(entry.data) for entry in tree.entries),
            }
        ]
        return SimpleNamespace(
            choice="reuse",
            package_id=7,
            metrics={"turn_count": 1},
        )

    generator = harness.adapter(target_selection=choose)
    decision = generator.select_target(
        _job(apex_id=10, target_package_id=None, operation=OP_SELECT)
    )

    assert decision.kind is TargetKind.EXISTING
    assert decision.package_id == 7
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


def test_generation_keeps_database_and_proxy_values_in_host_audit_only(
    harness: SimpleNamespace,
) -> None:
    database_url = (
        "postgresql+psycopg://audit_user:db-secret@database.invalid/archive"
    )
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
                    is_deleted=False,
                ),
                GetUrl(
                    id=21,
                    full_domain_id=20,
                    scheme_code=1,
                    path="/entry",
                    original_url="https://target.example/entry",
                    is_deleted=False,
                ),
                ProxyEndpoint(
                    id=22,
                    proxy_url=proxy_url,
                    is_deleted=False,
                ),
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
        report = kwargs["validate_candidate"](workspace)  # type: ignore[operator]
        assert report["status"] == "ok"
        return {
            "status": "candidate_ready",
            "candidate_dir": str(workspace),
        }

    generator = harness.adapter(generation=generate)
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
                validation_feedback="The previous candidate used an invalid limit.",
                authoring_handoff=authoring_handoff,
            )
        )

    assert disposition is GenerationDisposition.READY
    assert generator.last_audited_candidate is not None
    assert generator.last_audited_digest == PackageTree.capture(workspace).digest
    assert str(captured["run_id"]).startswith("job-91-epoch-4-authoring-")
    assert captured["context"] == {
        "entry_urls": ["https://target.example/entry"],
        "review_instruction": "Prefer the stable parser.",
        "subject_term": "structured subject",
        "validation_summary": "The previous candidate used an invalid limit.",
    }
    capability = captured["authoring_mcp_env"]
    assert isinstance(capability, dict)
    assert set(capability) == {BROKER_SOCKET_ENV, BROKER_TOKEN_ENV}
    assert len(capability[BROKER_TOKEN_ENV]) == 64
    assert "DATABASE" not in json.dumps(capability).upper()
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
