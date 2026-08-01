from __future__ import annotations

import hashlib
import json
import shutil
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
import xxhash
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.db.enums import CaptureStatus, ScriptStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    CrawlerScript,
    CrawlPlan,
    FullDomain,
    GetCapture,
    PostCapture,
    SchemeCode,
    SiteAiPackage,
    SiteAiRecordView,
    SiteAiTrialRun,
    GetUrl,
)
from webarchiver.db.session import Base, SavepointSettlementError
from webarchiver.capture.persistence import capture_persistence_identity
from webarchiver.script_runtime.binding import (
    PLATFORM_STORE_RECEIPT,
    RecordedCapture,
    current_runtime,
)
from webarchiver.site_ai.artifact_refs import source_capture_artifact_ref
from webarchiver.site_ai.policy import ApexGenerationSignal
from webarchiver.site_ai.service import SiteAiCrawlerGenerationService
from webarchiver.site_ai.contracts import (
    RecordSchemaContract,
    SemanticPolicyContract,
    SiteAiPackageManifest,
)
from webarchiver.site_ai.package_governance import (
    PRODUCTION_FINALIZE_THRESHOLD,
    approve_candidate_package,
    reject_candidate_package,
)
from webarchiver.site_ai.review_governance import record_human_instruction, record_production_review_decision
from webarchiver.site_ai.trial_governance import compact_failure_evidence
from webarchiver.site_ai.records import (
    PRODUCTION_STAGE,
    STAGING_STAGE,
    RecordViewPersistenceError,
)
from webarchiver.site_ai.production_review import run_due_production_review
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError
from webarchiver.site_ai.codec_loader import load_template_contract
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.execution import (
    SiteAiPlatformPersistenceError,
    _trusted_capture_provenance,
    store_site_ai_result,
)
from webarchiver.site_ai.generation_lease import (
    GenerationLeaseConflict,
    current_generation_lease,
    reserve_generation_lease,
)
from webarchiver.site_ai.governance_locks import SiteAiGovernanceConflict
from webarchiver.site_ai.gitops import PackageGitError
from webarchiver.site_ai.package_materialization import materialize_site_package
from webarchiver.site_ai.package_paths import site_package_dir
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.time import unix_seconds


_NO_ACTIVE_CRAWL = {
    "worthwhile": False,
    "reason": "no evidence-backed periodic discovery value",
}


class _ProductionReviewProvider:
    def __call__(self, *, summary: dict[str, object]) -> dict[str, object]:
        assert summary["raw_html_included"] is False
        return {"decision": "continue", "reason": "stable enough for final human review", "note": "ok"}


def _generation_signal(*, success_count: int = 11, failure_count: int = 0, attempt_count: int = 0) -> ApexGenerationSignal:
    score = success_count * 10 + failure_count
    return ApexGenerationSignal(
        True,
        "generation_score_threshold",
        "generation_score_threshold",
        success_count,
        failure_count,
        score,
        attempt_count,
        (attempt_count + 1) * 100,
        0,
    )


def _agent_fn(result: dict[str, object], draft_root):
    """Fake run_agent_generation: the agent authors 0.py + 0.codec.html + router.py into its draft."""
    draft = Path(draft_root)
    draft.mkdir(parents=True, exist_ok=True)

    def fn(*args, **kwargs):
        assert args and args[0].in_transaction() is False
        assert "max_switches" not in kwargs
        if result.get("status") == "refused":
            return {"status": "refused", "generated_spec": result.get("generated_spec"), "refusal": result.get("refusal")}
        src = Path(str(result["script_path"]))
        crawler_name = str(result.get("script_name") or "0.py")
        crawler = draft / crawler_name
        crawler.write_text(src.read_text(encoding="utf-8") if src.exists() else "def capture_url(**kwargs):\n    return {'capture_kind':'get','capture_id':1}\n", encoding="utf-8")
        (draft / "router.py").write_text(
            f"from pathlib import Path\n\ndef route_url(url):\n    return str(Path(__file__).resolve().parent / {crawler_name!r})\n", encoding="utf-8")
        codec = draft / f"{Path(crawler_name).stem}.codec.html"
        codec.write_text(to_codec_html(_template()), encoding="utf-8")
        registered = args[0].get(CrawlerScript, int(result["script_id"]))
        assert registered is not None
        registered.script_path = str(crawler)
        registered.status = ScriptStatus.TRIAL
        registered.is_active = False
        args[0].commit()
        return {
            "status": "agent_authored",
            "script_id": result["script_id"],
            "target_script_id": int(
                getattr(kwargs.get("apex"), "route_script_id", 0)
                or int(result["script_id"])
            ),
            "script_path": str(crawler),
            "authored": {
                "scripts": [str(crawler)],
                "codecs": [str(codec)],
                "router": str(draft / "router.py"),
                "active_crawl": _NO_ACTIVE_CRAWL,
            },
            "lease": {"folder_key": "new", "draft_root": str(draft)},
        }

    return fn


@pytest.fixture
def db(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    proof_payloads: dict[str, bytes] = {}
    engine.update_execution_options(g3_artifact_payloads=proof_payloads)

    class ProofStorage:
        def get_bytes(self, key: str) -> bytes:
            return proof_payloads[key]

    monkeypatch.setattr(
        "webarchiver.storage.factory.build_artifact_storage",
        lambda: ProofStorage(),
    )
    Session = sessionmaker(bind=engine, future=True)
    session = Session()
    session.add(SchemeCode(id=2, name="https"))
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture(autouse=True)
def isolated_site_package_root(monkeypatch, tmp_path) -> None:
    scripts_root = tmp_path / "scripts_root"
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: scripts_root)
    monkeypatch.setattr("webarchiver.site_ai.review_assets.get_script_root", lambda: scripts_root)


def test_staging_package_runs_naturally_and_stores_record_view(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path, db=db)

    with _physical_root_commits(db) as commits:
        result = service.execute_url(db, "https://example.com/a")

    assert commits == ["commit"]
    row = db.query(SiteAiRecordView).one()
    assert isinstance(result, TrialCapturedResult)
    assert result.package_id == package.id
    assert result.status == "trial_captured"
    assert row.stage == STAGING_STAGE
    assert row.record_json["body"] == "Body text for https://example.com/a"
    assert db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one().route_script_id == 0


def test_staging_package_routes_relative_script_against_package_root(db, tmp_path) -> None:
    package, script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path, db=db, relative_route=True)

    result = service.execute_url(db, "https://example.com/a")

    row = db.query(SiteAiRecordView).one()
    assert isinstance(result, TrialCapturedResult)
    assert result.package_id == package.id
    assert row.stage == STAGING_STAGE
    assert row.script_id == script.id
    assert row.record_json["title"] == "Title"


def test_generation_materializes_staging_package_without_production_route(db, tmp_path, monkeypatch) -> None:
    from webarchiver.site_ai import generation_workflow

    source = tmp_path / "generated.py"
    source.write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 1}\n", encoding="utf-8")
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    script = CrawlerScript(script_path=str(source), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, script])
    db.flush()
    sample_url = "https://example.com/a"
    sample_html = _matching_codec_html(sample_url)
    artifact = _add_html_capture_for_apex(db, apex, sample_html, url=sample_url, content_hash="generation-good")
    db.commit()

    workflow = SimpleNamespace(
        create_and_optionally_trial=lambda *args, **kwargs: {
            "script_id": script.id,
            "script_path": str(source),
            "acceptance": {"status": "accepted"},
            "generated_spec": _generated_spec_payload(),
        }
    )
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    real_prepare = generation_workflow.prepare_site_package
    prepare_transaction_states: list[bool] = []

    def prepare_without_transaction(**kwargs):
        prepare_transaction_states.append(db.in_transaction())
        return real_prepare(**kwargs)

    monkeypatch.setattr(generation_workflow, "prepare_site_package", prepare_without_transaction)
    service = SiteAiCrawlerGenerationService(
        agent_generation_fn=_agent_fn(workflow.create_and_optionally_trial(), tmp_path / "draft"),
        storage_factory=_artifact_storage_factory({artifact.storage_path: sample_html.encode("utf-8")}),
    )
    signal = _generation_signal()

    result = service.generate_for_apex(db, apex, signal)

    db.refresh(apex)
    db.refresh(script)
    package = db.query(SiteAiPackage).one()
    trial = db.query(SiteAiTrialRun).one()
    assert result["status"] == "staging"
    assert result["route_script_id"] == 0
    assert apex.route_script_id == 0
    assert script.is_active is False
    assert package.status == "staging"
    assert package.manifest_json["active_crawl"] == _NO_ACTIVE_CRAWL
    assert result["active_crawl"] == _NO_ACTIVE_CRAWL
    assert trial.site_package_id == package.id
    assert prepare_transaction_states == [False]


def test_generation_payload_requires_authored_active_crawl() -> None:
    from webarchiver.site_ai.generation_payloads import authored_artifacts

    with pytest.raises(RuntimeError, match="active_crawl"):
        authored_artifacts(
            {
                "authored": {
                    "scripts": ["0.py"],
                    "codecs": ["0.codec.html"],
                    "router": "router.py",
                }
            }
        )


def test_generation_durable_lease_blocks_overlapping_agent_run(db) -> None:
    apex = ApexDomain(
        apex_hostname="example.com",
        status="active",
        route_script_id=0,
        notes_json={"unrelated": {"preserved": True}},
    )
    db.add(apex)
    db.commit()
    apex_id = int(apex.id)
    other_session = sessionmaker(bind=db.get_bind(), future=True)
    overlapping_results: list[dict[str, object]] = []
    unexpected_agent_calls = 0

    def unexpected_agent(*_args, **_kwargs):
        nonlocal unexpected_agent_calls
        unexpected_agent_calls += 1
        raise AssertionError("overlapping generation must not start an agent")

    overlapping_service = SiteAiCrawlerGenerationService(
        agent_generation_fn=unexpected_agent,
    )

    def active_agent(active_db, **kwargs):
        assert active_db.in_transaction() is False
        agent_apex = kwargs["apex"]
        assert agent_apex.notes_json["unrelated"] == {"preserved": True}
        assert "site_ai_generation_lease" not in agent_apex.notes_json
        with other_session() as contender_db:
            contender_apex = contender_db.get(ApexDomain, apex_id)
            generation_state = contender_apex.notes_json["site_ai_generation"]
            lease_state = contender_apex.notes_json["site_ai_generation_lease"]
            assert isinstance(generation_state["started_at"], int)
            assert isinstance(lease_state["started_at"], int)
            assert isinstance(lease_state["expires_at"], int)
            overlapping_results.append(
                overlapping_service.generate_for_apex(
                    contender_db,
                    contender_apex,
                    _generation_signal(),
                )
            )
        return {
            "status": "refused",
            "generated_spec": {"decision": "refuse_generation"},
            "refusal": {"reason": "no stable template"},
        }

    result = SiteAiCrawlerGenerationService(
        agent_generation_fn=active_agent,
    ).generate_for_apex(db, apex, _generation_signal())

    db.refresh(apex)
    assert result["status"] == "refused"
    assert overlapping_results == [
        {
            "status": "skipped",
            "reason": "site_ai_generation_in_progress",
            "apex_domain_id": apex.id,
            "signal": _generation_signal().as_dict(),
        }
    ]
    assert unexpected_agent_calls == 0
    assert apex.site_ai_generation_attempt_count == 1
    assert current_generation_lease(apex) is None
    assert apex.notes_json["unrelated"] == {"preserved": True}
    assert isinstance(apex.notes_json["site_ai_generation"]["finished_at"], int)


def test_generation_reservation_failure_releases_apex_transaction(db) -> None:
    apex = ApexDomain(
        apex_hostname="example.com",
        status="active",
        route_script_id=0,
        notes_json={
            "site_ai_generation_lease": {"profile": "malformed-lease"},
        },
    )
    db.add(apex)
    db.commit()

    with pytest.raises(GenerationLeaseConflict, match="malformed"):
        SiteAiCrawlerGenerationService().generate_for_apex(
            db,
            apex,
            _generation_signal(),
        )

    assert db.in_transaction() is False


def test_generation_status_change_invalidates_reserved_agent_result(db) -> None:
    apex = ApexDomain(
        apex_hostname="example.com",
        status="active",
        route_script_id=0,
    )
    db.add(apex)
    db.commit()
    apex_id = int(apex.id)

    def stale_agent(active_db, **_kwargs):
        assert active_db.in_transaction() is False
        current = active_db.get(ApexDomain, apex_id)
        current.status = "paused"
        active_db.commit()
        return {
            "status": "refused",
            "generated_spec": {"decision": "refuse_generation"},
            "refusal": {"reason": "stale status"},
        }

    result = SiteAiCrawlerGenerationService(
        agent_generation_fn=stale_agent,
    ).generate_for_apex(db, apex, _generation_signal())

    db.refresh(apex)
    assert result["status"] == "failed"
    assert result["error_kind"] == "conflict"
    assert result["reason"] == "site_ai_generation_lease_lost"
    assert apex.status == "paused"
    assert current_generation_lease(apex) is None
    assert db.query(SiteAiPackage).count() == 0


def test_expired_generation_takeover_rejects_old_success_and_preserves_new_lease(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    source = tmp_path / "generated.py"
    source.write_text(
        "def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 1}\n",
        encoding="utf-8",
    )
    apex = ApexDomain(
        apex_hostname="example.com",
        status="active",
        route_script_id=0,
        notes_json={"unrelated": "preserved"},
    )
    script = CrawlerScript(
        script_path=str(source),
        status=ScriptStatus.TRIAL,
        is_active=False,
    )
    db.add_all([apex, script])
    db.flush()
    sample_url = "https://example.com/stale"
    sample_html = _matching_codec_html(sample_url)
    artifact = _add_html_capture_for_apex(
        db,
        apex,
        sample_html,
        url=sample_url,
        content_hash="generation-stale-takeover",
    )
    db.commit()
    apex_id = int(apex.id)
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: tmp_path / "scripts_root",
    )
    other_session = sessionmaker(bind=db.get_bind(), future=True)
    takeover = None
    superseded_token = ""
    authored_agent = _agent_fn(
        {"script_id": script.id, "script_path": str(source)},
        tmp_path / "draft",
    )

    def stale_agent(active_db, **_kwargs):
        nonlocal takeover, superseded_token
        assert active_db.in_transaction() is False
        with other_session() as contender_db:
            contender_apex = contender_db.get(ApexDomain, apex_id)
            current = current_generation_lease(contender_apex)
            assert current is not None
            superseded_token = current.token
            takeover = reserve_generation_lease(
                contender_apex,
                operation="generate",
                subject_version=current.subject_version,
                now=current.expires_at + timedelta(seconds=1),
            )
            contender_db.commit()
        assert takeover is not None
        return authored_agent(active_db, **_kwargs)

    result = SiteAiCrawlerGenerationService(
        agent_generation_fn=stale_agent,
        storage_factory=_artifact_storage_factory(
            {artifact.storage_path: sample_html.encode("utf-8")}
        ),
    ).generate_for_apex(db, apex, _generation_signal())

    db.refresh(apex)
    current = current_generation_lease(apex)
    assert result["status"] == "failed"
    assert result["error_kind"] == "conflict"
    assert result["reason"] == "site_ai_generation_lease_lost"
    assert result["next_action"] == "retry_later"
    assert db.query(SiteAiPackage).count() == 0
    assert takeover is not None and current is not None
    assert current.token == takeover.token
    assert apex.notes_json["unrelated"] == "preserved"
    assert not (tmp_path / "draft" / "site_package" / str(script.id)).exists()
    assert (
        tmp_path
        / "draft"
        / f".site_package-{superseded_token}.prepared"
        / str(script.id)
    ).is_dir()


def test_materialize_uses_authored_codec_change_plan_for_package_governance(db, tmp_path) -> None:
    draft = tmp_path / "draft-change-plan"
    draft.mkdir()
    script_path = draft / "0.py"
    router_path = draft / "router.py"
    codec_path = draft / "0.codec.html"
    script_path.write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 1}\n", encoding="utf-8")
    router_path.write_text("def route_url(url):\n    return '0.py'\n", encoding="utf-8")
    change_plan = {
        "decision": "rewrite",
        "reason": "Article body moved into a new stable container.",
        "change_type": "site_redesign",
    }
    codec_path.write_text(to_codec_html(Template(
        page_type="article",
        parts=["<main><h1>", Hole(field="title"), "</h1></main>"],
        meta={
            "record_schema": {
                "record_type": "article",
                "required_fields": ["source_url", "title"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["title"]},
            "change_plan": change_plan,
        },
    )), encoding="utf-8")
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    script = CrawlerScript(script_path=str(script_path), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, script])
    db.flush()

    result = materialize_site_package(
        db,
        active_crawl=_NO_ACTIVE_CRAWL,
        script_id=script.id,
        scripts=[str(script_path)],
        codecs=[str(codec_path)],
        router_path=str(router_path),
        apex_hostname="example.com",
        apex_domain_id=apex.id,
        root=tmp_path / "site_packages",
        round_trip_samples_by_codec={"0.codec.html": ["<main><h1>Title</h1></main>"]},
    )
    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == result["site_package_id"]).one()
    contract = load_template_contract(Path(result["folder_path"]), script_path=result["script_path"])

    assert package.change_plan_json == change_plan
    assert package.contract_json["change_plan"] == change_plan
    assert contract.record_schema.record_type == "article"


def test_materialize_uses_superseding_crawler_codec_meta_for_package_governance(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    draft = tmp_path / "draft-non-primary-change-plan"
    draft.mkdir()
    script0 = draft / "0.py"
    script1 = draft / "1.py"
    router = draft / "router.py"
    codec0 = draft / "0.codec.html"
    codec1 = draft / "1.codec.html"
    script0.write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 1}\n", encoding="utf-8")
    script1.write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 1}\n", encoding="utf-8")
    router.write_text("def route_url(url):\n    return '0.py' if '/a' in url else '1.py'\n", encoding="utf-8")
    primary_plan = {"decision": "generate", "reason": "new primary route"}
    changed_plan = {"decision": "rewrite", "reason": "secondary route changed", "change_type": "site_redesign"}
    codec0.write_text(to_codec_html(Template(
        page_type="primary",
        parts=["<main><h1>", Hole(field="title"), "</h1></main>"],
        meta={
            "record_schema": {
                "record_type": "primary",
                "required_fields": ["source_url", "title"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["title"]},
            "change_plan": primary_plan,
        },
    )), encoding="utf-8")
    codec1.write_text(to_codec_html(Template(
        page_type="secondary",
        parts=["<article><h2>", Hole(field="headline"), "</h2></article>"],
        meta={
            "record_schema": {
                "record_type": "secondary",
                "required_fields": ["source_url", "headline"],
                "optional_fields": [],
                "key_fields": ["source_url"],
            },
            "semantic_policy": {"useful_data": ["headline"]},
            "change_plan": changed_plan,
        },
    )), encoding="utf-8")
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    primary_script = CrawlerScript(script_path=str(script0), status=ScriptStatus.TRIAL, is_active=False)
    old_secondary = CrawlerScript(
        script_path=str(tmp_path / "pending-old.py"),
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
    db.add_all([apex, primary_script, old_secondary])
    db.flush()
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: tmp_path / "scripts_root",
    )
    apex.route_script_id = old_secondary.id
    predecessor_dir = site_package_dir(old_secondary.id)
    predecessor_dir.mkdir(parents=True)
    old_secondary.script_path = str(predecessor_dir / "9.py")
    (predecessor_dir / "9.py").write_text("# deployed predecessor\n", encoding="utf-8")
    (predecessor_dir / "9.codec.html").write_text("<main></main>\n", encoding="utf-8")
    (predecessor_dir / "router.py").write_text(
        "def route_url(url):\n    return '9.py'\n",
        encoding="utf-8",
    )
    predecessor_manifest = SiteAiPackageManifest(
        apex_hostname=apex.apex_hostname,
        apex_domain_id=apex.id,
        script_id=old_secondary.id,
        crawlers=[
            {
                "script_id": old_secondary.id,
                "script": "9.py",
                "codec": "9.codec.html",
            }
        ],
    )
    predecessor_payload = predecessor_manifest.model_dump(
        mode="json",
        exclude_none=True,
    )
    (predecessor_dir / "manifest.json").write_text(
        json.dumps(predecessor_payload),
        encoding="utf-8",
    )
    db.add(
        SiteAiPackage(
            apex_domain_id=apex.id,
            apex_hostname=apex.apex_hostname,
            script_id=old_secondary.id,
            package_path=str(predecessor_dir),
            status="frozen",
            manifest_json=predecessor_payload,
        )
    )
    db.flush()

    result = materialize_site_package(
        db,
        active_crawl=_NO_ACTIVE_CRAWL,
        script_id=primary_script.id,
        target_script_id=old_secondary.id,
        scripts=[str(script0), str(script1)],
        codecs=[str(codec0), str(codec1)],
        router_path=str(router),
        apex_hostname="example.com",
        apex_domain_id=apex.id,
        root=tmp_path / "site_packages",
        crawler_supersedes={"1.py": old_secondary.id},
        round_trip_samples_by_codec={
            "0.codec.html": ["<main><h1>Title</h1></main>"],
            "1.codec.html": ["<article><h2>Headline</h2></article>"],
        },
    )

    package = db.query(SiteAiPackage).filter(SiteAiPackage.id == result["site_package_id"]).one()
    assert package.change_plan_json == changed_plan
    assert package.contract_json["record_schema"]["record_type"] == "secondary"
    assert package.contract_json["change_plan"] == changed_plan


def test_materialize_rejects_multiple_superseded_crawlers_for_single_governance_row(db, tmp_path) -> None:
    draft = tmp_path / "draft-multi-supersedes"
    draft.mkdir()
    scripts: list[Path] = []
    codecs: list[Path] = []
    samples: dict[str, list[str]] = {}
    for stem in ("0", "1"):
        script = draft / f"{stem}.py"
        codec = draft / f"{stem}.codec.html"
        script.write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 1}\n", encoding="utf-8")
        codec.write_text(to_codec_html(Template(
            page_type=f"route_{stem}",
            parts=[f"<main data-route='{stem}'><h1>", Hole(field="title"), "</h1></main>"],
            meta={
                "record_schema": {
                    "record_type": f"route_{stem}",
                    "required_fields": ["source_url", "title"],
                    "optional_fields": [],
                    "key_fields": ["source_url"],
                },
                "semantic_policy": {"useful_data": ["title"]},
            },
        )), encoding="utf-8")
        scripts.append(script)
        codecs.append(codec)
        samples[f"{stem}.codec.html"] = [f"<main data-route='{stem}'><h1>Title</h1></main>"]
    router = draft / "router.py"
    router.write_text("def route_url(url):\n    return '0.py'\n", encoding="utf-8")
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    primary_script = CrawlerScript(script_path=str(scripts[0]), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, primary_script])
    db.flush()

    with pytest.raises(SitePackageError, match="one superseded crawler"):
        materialize_site_package(
            db,
            active_crawl=_NO_ACTIVE_CRAWL,
            script_id=primary_script.id,
            scripts=[str(path) for path in scripts],
            codecs=[str(path) for path in codecs],
            router_path=str(router),
            apex_hostname="example.com",
            apex_domain_id=apex.id,
            root=tmp_path / "site_packages",
            crawler_supersedes={"0.py": 10, "1.py": 11},
            round_trip_samples_by_codec=samples,
        )


def test_generation_fails_when_materialize_round_trip_sample_does_not_match_codec(
    db,
    tmp_path,
    monkeypatch,
    caplog,
) -> None:
    source = tmp_path / "generated.py"
    source.write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 1}\n", encoding="utf-8")
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    script = CrawlerScript(script_path=str(source), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, script])
    db.flush()
    sample_html = "<main><section><h2>Wrong shape</h2></section></main>"
    artifact = _add_html_capture_for_apex(db, apex, sample_html, url="https://example.com/bad", content_hash="generation-bad")
    db.commit()
    workflow = SimpleNamespace(
        create_and_optionally_trial=lambda *args, **kwargs: {
            "script_id": script.id,
            "script_path": str(source),
            "acceptance": {"status": "accepted"},
            "generated_spec": _generated_spec_payload(),
        }
    )
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    service = SiteAiCrawlerGenerationService(
        agent_generation_fn=_agent_fn(workflow.create_and_optionally_trial(), tmp_path / "draft"),
        storage_factory=_artifact_storage_factory({artifact.storage_path: sample_html.encode("utf-8")}),
    )
    caplog.set_level(
        "ERROR",
        logger="webarchiver.site_ai.generation_workflow",
    )

    result = service.generate_for_apex(db, apex, _generation_signal())

    assert result["status"] == "failed"
    assert result["error_kind"] == "site_ai_runtime_error"
    assert result["reason"] == "site_ai_generation_failed"
    assert result["next_action"] == "inspect_logs"
    assert "error" not in result
    assert "site AI generation failed for apex_domain_id=" in caplog.text


def test_generation_refusal_records_refused_site_ai_package(db, tmp_path, monkeypatch) -> None:
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    db.add(apex)
    db.commit()
    workflow = SimpleNamespace(
        create_and_optionally_trial=lambda *args, **kwargs: {
            "status": "refused",
            "generated_spec": {"decision": "refuse_generation"},
            "refusal": {"reason": "low template repetition", "recommended_action": "keep_default_capture"},
        }
    )
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    monkeypatch.setattr("webarchiver.site_ai.review_assets.get_script_root", lambda: tmp_path / "scripts_root")
    service = SiteAiCrawlerGenerationService(agent_generation_fn=_agent_fn(workflow.create_and_optionally_trial(), tmp_path / "draft"))
    signal = _generation_signal()

    result = service.generate_for_apex(db, apex, signal)

    package = db.query(SiteAiPackage).one()
    assert result["status"] == "refused"
    assert package.status == "refused"
    assert package.script_id is None
    assert package.change_plan_json["decision"] == "refuse_generation"


def test_kadoa_record_key_fields_read_authored_codec_record_schema() -> None:
    from webarchiver.site_ai.historical_acceptance import record_key_fields

    assert record_key_fields({
        "record_schema": {
            "record_type": "product",
            "required_fields": ["source_url", "sku"],
            "key_fields": ["sku"],
        }
    }) == ["sku"]


def test_kadoa_uses_routed_candidate_codec_schema_not_package_scalar(db, tmp_path, monkeypatch) -> None:
    from webarchiver.site_ai.historical_acceptance import assert_historical_acceptance

    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    old_script = CrawlerScript(
        script_path=str(tmp_path / "pending-old.py"),
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
    new_script = CrawlerScript(script_path=str(tmp_path / "candidate" / "1.py"), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, old_script, new_script])
    db.flush()
    artifact = _add_artifact(db, "<main><h1>Title</h1><article>Body</article></main>", content_hash="routed-meta")

    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: tmp_path / "scripts_root",
    )
    apex.route_script_id = old_script.id
    old_dir = site_package_dir(old_script.id)
    old_dir.mkdir(parents=True)
    old_script.script_path = str(old_dir / "0.py")
    (old_dir / "0.py").write_text("# old\n", encoding="utf-8")
    (old_dir / "0.codec.html").write_text(
        to_codec_html(Template(
            parts=["<main><h1>", Hole(field="title"), "</h1><article>", Hole(field="body"), "</article></main>"],
            meta=_template_meta(),
        )),
        encoding="utf-8",
    )
    candidate_dir = tmp_path / "candidate"
    candidate_dir.mkdir(parents=True, exist_ok=True)
    (candidate_dir / "1.py").write_text("# candidate\n", encoding="utf-8")
    (candidate_dir / "router.py").write_text(f"def route_url(url):\n    return {str(candidate_dir / '1.py')!r}\n", encoding="utf-8")
    (candidate_dir / "1.codec.html").write_text(
        to_codec_html(Template(
            parts=["<main><h1>", Hole(field="title"), "</h1><article>", Hole(field="body"), "</article></main>"],
            meta=_template_meta(),
        )),
        encoding="utf-8",
    )
    old_manifest = SiteAiPackageManifest(
        apex_hostname=apex.apex_hostname,
        apex_domain_id=apex.id,
        script_id=old_script.id,
        crawlers=[
            {
                "script_id": old_script.id,
                "script": "0.py",
                "codec": "0.codec.html",
            }
        ],
    )
    old_manifest_payload = old_manifest.model_dump(mode="json", exclude_none=True)
    (old_dir / "manifest.json").write_text(
        json.dumps(old_manifest_payload),
        encoding="utf-8",
    )
    candidate_manifest = SiteAiPackageManifest(
        apex_hostname=apex.apex_hostname,
        apex_domain_id=apex.id,
        script_id=old_script.id,
        crawlers=[
            {
                "script_id": new_script.id,
                "script": "1.py",
                "codec": "1.codec.html",
                "supersedes": old_script.id,
            }
        ],
    )
    candidate_manifest_payload = candidate_manifest.model_dump(
        mode="json",
        exclude_none=True,
    )
    (candidate_dir / "manifest.json").write_text(
        json.dumps(candidate_manifest_payload),
        encoding="utf-8",
    )
    package_scalar_meta = _template_meta()
    package_scalar_meta["record_schema"] = {
        "record_type": "product",
        "required_fields": ["source_url", "sku"],
        "key_fields": ["sku"],
    }
    old_package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=old_script.id,
        apex_hostname="example.com",
        package_path=str(old_dir),
        package_version="old",
        status="approved",
        manifest_json=old_manifest_payload,
        contract_json=_template_meta(),
    )
    candidate = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=old_script.id,
        apex_hostname="example.com",
        package_path=str(candidate_dir),
        package_version="new",
        status="candidate",
        manifest_json=candidate_manifest_payload,
        contract_json=package_scalar_meta,
    )
    db.add_all([old_package, candidate])
    db.flush()
    db.add(SiteAiRecordView(
        apex_domain_id=apex.id,
        site_package_id=old_package.id,
        script_id=old_script.id,
        source_url="https://example.com/a",
        record_key="https://example.com/a",
        record_type="article",
        stage=PRODUCTION_STAGE,
        staging_run_id="",
        record_json={
            "source_url": "https://example.com/a",
            "title": "Title",
            "body": "Body",
            "artifact_refs": _historical_source_refs(artifact),
        },
    ))
    db.commit()
    _patch_artifact_storage(monkeypatch, {artifact.storage_path: b"<main><h1>Title</h1><article>Body</article></main>"})

    assert_historical_acceptance(db, package=candidate)


def test_generation_signal_treats_approved_route_zero_package_as_already_routed(db) -> None:
    apex = ApexDomain(
        apex_hostname="example.com",
        status="active",
        route_script_id=0,
        success_count=11,
    )
    db.add(apex)
    db.flush()
    db.add(
        SiteAiPackage(
            apex_domain_id=apex.id,
            script_id=None,
            apex_hostname="example.com",
            package_path="/tmp/site_packages/0",
            status="approved",
        )
    )
    db.commit()

    signal = SiteAiCrawlerGenerationService().generation_signal(db, apex)

    assert signal.eligible is False
    assert signal.reason == "already_routed"
    assert signal.route_script_id == 0


def test_generation_signal_does_not_treat_nonzero_route_id_as_package_state(db) -> None:
    apex = ApexDomain(
        apex_hostname="example.com",
        status="active",
        route_script_id=17,
        success_count=11,
    )
    db.add(apex)
    db.commit()

    signal = SiteAiCrawlerGenerationService().generation_signal(db, apex)

    assert signal.eligible is True
    assert signal.reason == "generation_score_threshold"
    assert signal.route_script_id == 17


def test_generation_workflow_skips_route_zero_with_production_package(db) -> None:
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    db.add(apex)
    db.flush()
    db.add(
        SiteAiPackage(
            apex_domain_id=apex.id,
            script_id=None,
            apex_hostname="example.com",
            package_path="/tmp/site_packages/0",
            status="finalized",
        )
    )
    db.commit()

    def unexpected_agent_generation(*args, **kwargs):
        raise AssertionError("production package must block generation")

    service = SiteAiCrawlerGenerationService(agent_generation_fn=unexpected_agent_generation)
    result = service.generate_for_apex(db, apex, _generation_signal())

    assert result == {"status": "skipped", "reason": "already_routed", "apex_domain_id": apex.id}
    assert apex.site_ai_generation_attempt_count == 0


def test_generation_attempt_count_blocks_until_next_score_threshold(db) -> None:
    apex = ApexDomain(
        apex_hostname="example.com",
        status="active",
        route_script_id=0,
        success_count=11,
        failure_count=0,
        site_ai_generation_attempt_count=1,
    )
    db.add(apex)
    db.flush()
    db.add(
        SiteAiPackage(
            apex_domain_id=apex.id,
            script_id=None,
            apex_hostname="example.com",
            package_path="/tmp/site_packages/example.com",
            status="refused",
            change_plan_json={"decision": "refuse_generation"},
        )
    )
    db.commit()

    signal = SiteAiCrawlerGenerationService().generation_signal(db, apex)

    assert signal.eligible is False
    assert signal.reason == "generation_score_below_attempt_threshold"
    assert signal.generation_score == 110
    assert signal.next_generation_score == 200


def test_manual_generation_request_uses_manual_signal(db) -> None:
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    db.add(apex)
    db.commit()
    captured = {}
    service = SiteAiCrawlerGenerationService()

    def fake_generate(db_arg, apex_arg, signal_arg):
        captured["db"] = db_arg
        captured["apex"] = apex_arg
        captured["signal"] = signal_arg
        return {"status": "manual"}

    service.generate_for_apex = fake_generate  # type: ignore[method-assign]

    result = service.request_generation_for_apex(db, apex_hostname="example.com")

    assert result == {"status": "manual"}
    assert captured["apex"].id == apex.id
    assert captured["signal"].trigger == "manual_request"


def test_ten_staging_successes_make_candidate_without_production_route(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path, db=db)

    for index in range(10):
        service.execute_url(db, f"https://example.com/a-{index}")

    db.refresh(package)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    trial = db.query(SiteAiTrialRun).filter(SiteAiTrialRun.site_package_id == package.id).one()
    blocked = service.execute_url(db, "https://example.com/pending-review")

    assert package.status == "candidate"
    assert trial.consecutive_successes == 10
    assert apex.route_script_id == 0
    assert isinstance(blocked, TrialBlockedResult)
    assert blocked.reason == "site_ai_candidate_pending_review"


def test_approve_candidate_promotes_records_and_enables_production_render(db, tmp_path) -> None:
    package, script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path, db=db)
    service.execute_url(db, "https://example.com/a")
    for index in range(9):
        service.execute_url(db, f"https://example.com/extra-{index}")

    approve_candidate_package(db, package_id=package.id, review_note="looks good")

    db.refresh(package)
    db.refresh(script)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    rendered = service.render_site_ai_url(db, url="https://example.com/a")

    assert package.status == "approved"
    assert script.status == ScriptStatus.ACTIVE
    assert script.is_active is True
    assert apex.route_script_id == script.id
    assert db.query(SiteAiRecordView).filter(SiteAiRecordView.stage == PRODUCTION_STAGE).count() == 10
    assert "Body text for https://example.com/a" in rendered.html


@pytest.mark.parametrize(
    ("trial_status", "acceptance_status", "staging_run_id"),
    [
        ("failed", "needs_review", None),
        ("candidate", "accepted", "forged-other-run"),
    ],
)
def test_approve_candidate_requires_exact_accepted_current_trial(
    db,
    tmp_path,
    trial_status: str,
    acceptance_status: str,
    staging_run_id: str | None,
) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(
        db,
        tmp_path,
    )
    service = _service_for_package(crawler_path, db=db)
    service.execute_url(db, "https://example.com/only-one")
    trial = db.query(SiteAiTrialRun).filter(
        SiteAiTrialRun.site_package_id == package.id
    ).one()
    package.status = "candidate"
    trial.status = trial_status
    trial.acceptance_status = acceptance_status
    if staging_run_id is not None:
        trial.staging_run_id = staging_run_id
    db.commit()

    with pytest.raises(ValueError, match="exactly one accepted current trial"):
        approve_candidate_package(db, package_id=package.id)

    db.refresh(package)
    assert package.status == "candidate"
    assert db.query(SiteAiRecordView).filter(
        SiteAiRecordView.site_package_id == package.id,
        SiteAiRecordView.stage == STAGING_STAGE,
        SiteAiRecordView.is_deleted.is_(False),
    ).count() == 1


def test_approval_savepoint_release_failure_restores_publication_before_outer_commit(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    package, script, _router_path, crawler_path = _create_site_ai_package(
        db,
        tmp_path,
    )
    service = _service_for_package(crawler_path, db=db)
    for index in range(10):
        service.execute_url(db, f"https://example.com/accepted-{index}")
    db.commit()

    published = tmp_path / "published.py"
    published.write_bytes(b"original production bytes\n")
    original_bytes = published.read_bytes()
    events: list[str] = []

    @contextmanager
    def fake_atomic(_db, *, package):
        _ = package
        events.append("atomic_enter")
        published.write_bytes(b"candidate bytes\n")
        try:
            yield published.parent
        except BaseException:
            events.append("atomic_restore")
            published.write_bytes(original_bytes)
            raise
        else:
            events.append("atomic_success")

    real_begin_nested = db.begin_nested
    real_rollback = db.rollback

    def tracked_root_rollback():
        events.append("root_rollback")
        real_rollback()

    class FailedSavepointRelease:
        def __init__(self) -> None:
            events.append("savepoint_enter")
            self.transaction = real_begin_nested()

        @property
        def is_active(self) -> bool:
            return self.transaction.is_active

        def commit(self) -> None:
            self.transaction.commit()
            events.append("savepoint_exit")
            # Model an ambiguous network/driver outcome: PostgreSQL has
            # accepted RELEASE, but the client reports failure afterwards.
            raise RuntimeError("savepoint release failed")

        def rollback(self) -> None:
            self.transaction.rollback()

    monkeypatch.setattr(
        "webarchiver.site_ai.package_promotion.atomic_site_package_promotion",
        fake_atomic,
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.package_governance.promote_staging_records",
        lambda *_args, **_kwargs: 10,
    )
    monkeypatch.setattr(
        "webarchiver.site_ai.package_governance.prepare_approval_package_commit",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(db, "begin_nested", lambda: FailedSavepointRelease())
    monkeypatch.setattr(db, "rollback", tracked_root_rollback)

    with pytest.raises(
        SavepointSettlementError,
        match="SAVEPOINT release was uncertain; root transaction rolled back",
    ) as exc_info:
        approve_candidate_package(
            db,
            package_id=package.id,
            require_git_commit=False,
        )
    assert isinstance(exc_info.value.__cause__, RuntimeError)
    assert str(exc_info.value.__cause__) == "savepoint release failed"

    # Catching the settlement failure cannot make the Session committable
    # again.  The caller must explicitly roll back before starting new work.
    with pytest.raises(
        SavepointSettlementError,
        match="root transaction was aborted after uncertain settlement",
    ):
        db.commit()
    real_rollback()
    db.refresh(package)
    db.refresh(script)
    trial = db.query(SiteAiTrialRun).filter(
        SiteAiTrialRun.site_package_id == package.id
    ).one()
    assert events == [
        "atomic_enter",
        "savepoint_enter",
        "savepoint_exit",
        "root_rollback",
        "atomic_restore",
        "root_rollback",
    ]
    assert published.read_bytes() == original_bytes
    assert package.status == "candidate"
    assert script.status == ScriptStatus.TRIAL
    assert script.is_active is False
    assert trial.promoted_at is None


def test_approve_candidate_registers_manifest_plans_and_activates_plans_script(db, tmp_path) -> None:
    package, script, _router_path, crawler_path = _create_site_ai_package(
        db, tmp_path, plans=[{"entry": "plans.py:incremental", "interval_seconds": 86400}]
    )
    service = _service_for_package(crawler_path, db=db)
    for index in range(10):
        service.execute_url(db, f"https://example.com/a-{index}")

    approve_candidate_package(db, package_id=package.id, review_note="looks good")

    db.refresh(package)
    plan = db.query(CrawlPlan).filter(CrawlPlan.route_script_id == package.script_id).one()
    plans_script = db.query(CrawlerScript).filter(
        CrawlerScript.script_path == str(Path(package.package_path) / "plans.py")
    ).one()
    assert plan.entrypoint == "plans.py:incremental"
    assert plan.interval_seconds == 86400
    assert plan.status == "active"
    assert plan.next_run_at is not None
    assert plans_script.status == ScriptStatus.ACTIVE
    assert plans_script.is_active is True
    assert plans_script.reviewed_at is not None


def test_manifest_plan_registration_pauses_removed_entries(db, tmp_path) -> None:
    from webarchiver.application.crawl_plans import register_plan
    from webarchiver.site_ai.contracts import PlanRegistration
    from webarchiver.site_ai.package_governance import _register_manifest_plans

    package, _script, _router_path, _crawler_path = _create_site_ai_package(
        db,
        tmp_path,
        plans=[{"entry": "plans.py:incremental", "interval_seconds": 86400}],
    )
    register_plan(
        db,
        route_script_id=package.script_id,
        entrypoint="plans.py:removed",
        interval_seconds=3600,
        now=datetime.now(UTC),
    )
    db.flush()

    _register_manifest_plans(
        db,
        package=package,
        manifest=SimpleNamespace(
            plans=[PlanRegistration(entry="plans.py:incremental", interval_seconds=86400)]
        ),
        reviewed_at=datetime.now(UTC),
    )

    statuses = {
        row.entrypoint: row.status
        for row in db.query(CrawlPlan).filter(CrawlPlan.route_script_id == package.script_id)
    }
    assert statuses == {
        "plans.py:incremental": "active",
        "plans.py:removed": "paused",
    }


def test_approve_candidate_rejects_declared_plans_without_registered_script(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(
        db, tmp_path, plans=[{"entry": "plans.py:incremental", "interval_seconds": 86400}]
    )
    # Drop the plans.py CrawlerScript row so the manifest declares a plan the
    # scheduler cannot activate — approval must fail closed.
    db.query(CrawlerScript).filter(
        CrawlerScript.script_path == str(Path(package.package_path) / "plans.py")
    ).delete()
    db.commit()
    service = _service_for_package(crawler_path, db=db)
    for index in range(10):
        service.execute_url(db, f"https://example.com/a-{index}")
    db.commit()  # candidate state durable, as in production per-request commits

    with pytest.raises(ValueError, match="plans.py is not registered"):
        approve_candidate_package(db, package_id=package.id, review_note="looks good")

    db.rollback()
    db.refresh(package)
    assert package.status == "candidate"
    assert db.query(CrawlPlan).count() == 0


def test_production_review_freeze_pauses_registered_plans(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(
        db, tmp_path, plans=[{"entry": "plans.py:incremental", "interval_seconds": 86400}]
    )
    service = _service_for_package(crawler_path, db=db)
    for index in range(10):
        service.execute_url(db, f"https://example.com/a-{index}")
    approve_candidate_package(db, package_id=package.id, review_note="looks good")

    record_production_review_decision(db, package_id=package.id, decision="freeze_and_rewrite", reviewer="llm")

    db.refresh(package)
    plan = db.query(CrawlPlan).filter(CrawlPlan.route_script_id == package.script_id).one()
    assert package.status == "frozen"
    assert plan.status == "paused"
    from webarchiver.application.plan_process import package_publication_state

    assert package_publication_state(Path(package.package_path), int(package.script_id)).publishing is True
    db.commit()
    assert package_publication_state(Path(package.package_path), int(package.script_id)).publishing is False


def test_approve_candidate_restores_existing_package_tree_when_git_approval_fails(db, tmp_path, monkeypatch) -> None:
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    db.add(apex)
    db.flush()
    staging = tmp_path / "review" / "candidate"
    staging.mkdir(parents=True)
    candidate_script_path = staging / "1.py"
    candidate_script_path.write_text("# appended candidate\n", encoding="utf-8")
    (staging / "1.codec.html").write_text("<script>candidate codec</script>\n", encoding="utf-8")
    (staging / "router.py").write_text("def route_url(url):\n    return '1.py'\n", encoding="utf-8")
    script = CrawlerScript(script_path=str(candidate_script_path), status=ScriptStatus.TRIAL, is_active=False)
    db.add(script)
    db.flush()
    manifest = SiteAiPackageManifest(
        apex_hostname="example.com",
        apex_domain_id=apex.id,
        script_id=script.id,
        status="candidate",
        crawlers=[{"script_id": script.id, "script": "1.py", "codec": "1.codec.html", "supersedes": 0}],
    )
    (staging / "manifest.json").write_text(
        json.dumps(manifest.model_dump(mode="json"), sort_keys=True),
        encoding="utf-8",
    )
    package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=script.id,
        apex_hostname="example.com",
        package_path=str(staging),
        package_version="candidate",
        status="candidate",
        staging_run_id="git-failure",
        manifest_json=manifest.model_dump(mode="json"),
        contract_json=_template_meta(),
    )
    db.add(package)
    db.flush()
    _add_accepted_trial(db, package)
    db.add(
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=package.id,
            script_id=script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=STAGING_STAGE,
            staging_run_id=package.staging_run_id,
            record_json={"source_url": "https://example.com/a", "title": "Title", "body": "Body"},
        )
    )
    db.flush()

    production = tmp_path / "scripts_root" / "site_packages" / str(script.id)
    production.mkdir(parents=True)
    (production / "0.py").write_bytes(b"# original crawler\n")
    (production / "0.codec.html").write_bytes(b"<script>original codec</script>\n")
    (production / "router.py").write_bytes(b"def route_url(url):\n    return '0.py'\n")
    (production / "manifest.json").write_text(
        json.dumps(
            SiteAiPackageManifest(
                apex_hostname="example.com",
                apex_domain_id=apex.id,
                script_id=script.id,
                status="approved",
                crawlers=[{"script_id": 0, "script": "0.py", "codec": "0.codec.html"}],
            ).model_dump(mode="json"),
            sort_keys=True,
        ),
        encoding="utf-8",
    )

    def tree_bytes(root: Path) -> dict[str, bytes]:
        return {
            str(path.relative_to(root)): path.read_bytes()
            for path in sorted(root.rglob("*"))
            if path.is_file()
        }

    before = tree_bytes(production)
    monkeypatch.setattr("webarchiver.site_ai.package_governance.assert_historical_acceptance", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("webarchiver.site_ai.package_governance.promote_staging_records", lambda *_args, **_kwargs: 1)
    monkeypatch.setattr(
        "webarchiver.site_ai.package_governance.prepare_approval_package_commit",
        lambda **_kwargs: (_ for _ in ()).throw(PackageGitError("commit_failed")),
    )

    with pytest.raises(ValueError, match="cannot be approved without a Git commit"):
        approve_candidate_package(db, package_id=package.id)

    assert tree_bytes(production) == before
    assert not (production / "1.py").exists()
    assert not (production / "1.codec.html").exists()
    assert package.package_path == str(staging)
    assert script.script_path == str(candidate_script_path)


def test_approve_route_zero_preserves_unchanged_plan_schedule(db, tmp_path, monkeypatch) -> None:
    from webarchiver.application.crawl_plans import register_plan

    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    db.add(apex)
    db.flush()
    staging = tmp_path / "review" / "route-zero"
    staging.mkdir(parents=True)
    crawler_path = staging / "1.py"
    crawler_path.write_text("# route-zero candidate\n", encoding="utf-8")
    (staging / "1.codec.html").write_text("<script>candidate codec</script>\n", encoding="utf-8")
    (staging / "router.py").write_text("def route_url(url):\n    return '1.py'\n", encoding="utf-8")
    (staging / "plans.py").write_text(
        "def incremental(ctx):\n    return None\n",
        encoding="utf-8",
    )
    crawler = CrawlerScript(script_path=str(crawler_path), status=ScriptStatus.TRIAL, is_active=False)
    plans_script = CrawlerScript(
        script_path=str(staging / "plans.py"),
        status=ScriptStatus.TRIAL,
        is_active=False,
    )
    db.add_all([crawler, plans_script])
    db.flush()
    manifest = SiteAiPackageManifest(
        apex_hostname="example.com",
        apex_domain_id=apex.id,
        script_id=0,
        status="candidate",
        crawlers=[{"script_id": crawler.id, "script": "1.py", "codec": "1.codec.html"}],
        plans=[{"entry": "plans.py:incremental", "interval_seconds": 86400}],
    )
    (staging / "manifest.json").write_text(
        json.dumps(manifest.model_dump(mode="json"), sort_keys=True),
        encoding="utf-8",
    )
    package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=0,
        apex_hostname="example.com",
        package_path=str(staging),
        package_version="candidate",
        status="candidate",
        staging_run_id="route-zero-approval",
        manifest_json=manifest.model_dump(mode="json"),
        contract_json=_template_meta(),
    )
    old_package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=0,
        apex_hostname="example.com",
        package_path=str(tmp_path / "old-route-zero"),
        package_version="old",
        status="approved",
        contract_json=_template_meta(),
    )
    db.add_all([old_package, package])
    db.flush()
    _add_accepted_trial(db, package)
    existing_plan = register_plan(
        db,
        route_script_id=0,
        entrypoint="plans.py:incremental",
        interval_seconds=86400,
        now=datetime(2000, 1, 1, tzinfo=UTC),
    )
    old_next_run_at = existing_plan.next_run_at
    db.add(
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=package.id,
            script_id=crawler.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=STAGING_STAGE,
            staging_run_id=package.staging_run_id,
            record_json={"source_url": "https://example.com/a", "title": "Title", "body": "Body"},
        )
    )
    db.flush()
    monkeypatch.setattr("webarchiver.site_ai.package_governance.assert_historical_acceptance", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("webarchiver.site_ai.package_governance.promote_staging_records", lambda *_args, **_kwargs: 1)
    monkeypatch.setattr(
        "webarchiver.site_ai.package_governance.prepare_approval_package_commit",
        lambda **_kwargs: None,
    )

    approved = approve_candidate_package(db, package_id=package.id, require_git_commit=False)

    db.refresh(apex)
    db.refresh(crawler)
    db.refresh(old_package)
    db.refresh(existing_plan)
    assert approved.status == "approved"
    assert old_package.status == "frozen"
    assert apex.route_script_id == 0
    assert crawler.status == ScriptStatus.ACTIVE
    assert crawler.is_active is True
    assert crawler.script_path == str(tmp_path / "scripts_root" / "site_packages" / "0" / "1.py")
    assert existing_plan.status == "active"
    assert existing_plan.next_run_at.replace(tzinfo=None) == old_next_run_at.replace(tzinfo=None)
    assert plans_script.status == ScriptStatus.ACTIVE
    assert plans_script.is_active is True


def test_approve_candidate_rejects_historical_record_coverage_loss(db, tmp_path, monkeypatch) -> None:
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    old_script = CrawlerScript(script_path=str(tmp_path / "old.py"), status=ScriptStatus.ACTIVE, is_active=True)
    new_script = CrawlerScript(script_path=str(tmp_path / "new.py"), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, old_script, new_script])
    db.flush()
    artifact = _add_artifact(db, "<main><h1>Title</h1><article>Body</article></main>", content_hash="coverage")
    candidate_dir = tmp_path / ".site_ai_staging" / str(apex.id)
    candidate_dir.mkdir(parents=True)
    (candidate_dir / "0.py").write_text("# candidate\n", encoding="utf-8")
    (candidate_dir / "router.py").write_text(f"def route_url(url):\n    return {str(candidate_dir / '0.py')!r}\n", encoding="utf-8")
    (candidate_dir / "0.codec.html").write_text(
        to_codec_html(Template(parts=[
            "<main><h1>", Hole(field="title"),
            "</h1><article>", Hole(field="ignored"),
            "</article></main>",
        ])),
        encoding="utf-8",
    )
    old_package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=old_script.id,
        apex_hostname="example.com",
        package_path=str(tmp_path / "old-package"),
        package_version="old",
        status="approved",
        contract_json=_template_meta(),
    )
    candidate = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=new_script.id,
        apex_hostname="example.com",
        package_path=str(candidate_dir),
        package_version="new",
        status="candidate",
        staging_run_id="staging-kadoa",
        contract_json=_template_meta(),
    )
    db.add_all([old_package, candidate])
    db.flush()
    _bind_historical_lineage(
        db,
        apex=apex,
        old_package=old_package,
        old_scripts=[old_script],
        candidate=candidate,
        new_script=new_script,
    )
    _add_accepted_trial(db, candidate)
    db.add_all([
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=old_package.id,
            script_id=old_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=PRODUCTION_STAGE,
            staging_run_id="",
            record_json={
                "source_url": "https://example.com/a",
                "title": "Title",
                "body": "Body",
                "artifact_refs": _historical_source_refs(artifact),
            },
        ),
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=candidate.id,
            script_id=new_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=STAGING_STAGE,
            staging_run_id=candidate.staging_run_id,
            record_json={"source_url": "https://example.com/a", "title": "Title"},
        ),
    ])
    db.commit()
    _patch_artifact_storage(monkeypatch, {artifact.storage_path: b"<main><h1>Title</h1><article>Body</article></main>"})

    with pytest.raises(SiteAiAssertionError) as exc:
        approve_candidate_package(db, package_id=candidate.id)

    assert exc.value.failure_kind == "historical_acceptance_fail"
    assert exc.value.evidence["status"] == "rejected"
    assert exc.value.evidence["issues"][0]["kind"] == "field_coverage_down"


def test_approve_candidate_does_not_guess_single_crawler_when_router_is_unrouted(db, tmp_path, monkeypatch) -> None:
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    old_script = CrawlerScript(script_path=str(tmp_path / "old.py"), status=ScriptStatus.ACTIVE, is_active=True)
    new_script = CrawlerScript(script_path=str(tmp_path / "new.py"), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, old_script, new_script])
    db.flush()
    artifact = _add_artifact(db, "<main><h1>Title</h1><article>Body</article></main>", content_hash="unrouted")
    candidate_dir = tmp_path / ".site_ai_staging" / str(apex.id)
    candidate_dir.mkdir(parents=True)
    (candidate_dir / "router.py").write_text("def route_url(url):\n    return ''\n", encoding="utf-8")
    (candidate_dir / "0.py").write_text("# candidate\n", encoding="utf-8")
    (candidate_dir / "0.codec.html").write_text(
        to_codec_html(Template(parts=["<main><h1>", Hole(field="title"), "</h1><article>", Hole(field="body"), "</article></main>"])),
        encoding="utf-8",
    )
    old_package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=old_script.id,
        apex_hostname="example.com",
        package_path=str(tmp_path / "old-package"),
        package_version="old",
        status="approved",
        contract_json=_template_meta(),
    )
    candidate = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=new_script.id,
        apex_hostname="example.com",
        package_path=str(candidate_dir),
        package_version="new",
        status="candidate",
        staging_run_id="staging-unrouted",
        contract_json=_template_meta(),
    )
    db.add_all([old_package, candidate])
    db.flush()
    _bind_historical_lineage(
        db,
        apex=apex,
        old_package=old_package,
        old_scripts=[old_script],
        candidate=candidate,
        new_script=new_script,
    )
    _add_accepted_trial(db, candidate)
    db.add_all([
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=old_package.id,
            script_id=old_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=PRODUCTION_STAGE,
            staging_run_id="",
            record_json={
                "source_url": "https://example.com/a",
                "title": "Title",
                "body": "Body",
                "artifact_refs": _historical_source_refs(artifact),
            },
        ),
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=candidate.id,
            script_id=new_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=STAGING_STAGE,
            staging_run_id=candidate.staging_run_id,
            record_json={"source_url": "https://example.com/a", "title": "Title", "body": "Body"},
        ),
    ])
    db.commit()
    _patch_artifact_storage(monkeypatch, {artifact.storage_path: b"<main><h1>Title</h1><article>Body</article></main>"})

    with pytest.raises(SiteAiAssertionError) as exc:
        approve_candidate_package(db, package_id=candidate.id)

    assert exc.value.failure_kind == "historical_acceptance_fail"
    assert exc.value.evidence["status"] == "unrouted"


def test_approve_candidate_requires_historical_artifact_refs(db, tmp_path) -> None:
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    old_script = CrawlerScript(script_path=str(tmp_path / "old.py"), status=ScriptStatus.ACTIVE, is_active=True)
    new_script = CrawlerScript(script_path=str(tmp_path / "new.py"), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, old_script, new_script])
    db.flush()
    old_package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=old_script.id,
        apex_hostname="example.com",
        package_path=str(tmp_path / "old-package"),
        package_version="old",
        status="approved",
        contract_json=_template_meta(),
    )
    candidate = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=new_script.id,
        apex_hostname="example.com",
        package_path=str(tmp_path / "candidate-package"),
        package_version="new",
        status="candidate",
        staging_run_id="staging-kadoa",
        contract_json=_template_meta(),
    )
    db.add_all([old_package, candidate])
    db.flush()
    _bind_historical_lineage(
        db,
        apex=apex,
        old_package=old_package,
        old_scripts=[old_script],
        candidate=candidate,
        new_script=new_script,
    )
    _add_accepted_trial(db, candidate)
    db.add_all([
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=old_package.id,
            script_id=old_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=PRODUCTION_STAGE,
            staging_run_id="",
            record_json={"source_url": "https://example.com/a", "title": "Title", "body": "Body"},
        ),
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=candidate.id,
            script_id=new_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=STAGING_STAGE,
            staging_run_id=candidate.staging_run_id,
            record_json={"source_url": "https://example.com/a", "title": "Title", "body": "Body"},
        ),
    ])
    db.commit()

    with pytest.raises(SiteAiAssertionError) as exc:
        approve_candidate_package(db, package_id=candidate.id)

    assert exc.value.failure_kind == "historical_acceptance_fail"
    assert exc.value.evidence["missing_source_capture_ref_count"] == 1


def test_approve_candidate_allows_declared_schema_migration(db, tmp_path, monkeypatch) -> None:
    _init_git_repo(tmp_path)
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    old_script = CrawlerScript(script_path=str(tmp_path / "old.py"), status=ScriptStatus.ACTIVE, is_active=True)
    new_script = CrawlerScript(script_path=str(tmp_path / "new.py"), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, old_script, new_script])
    db.flush()
    artifact = _add_artifact(
        db,
        "<main><h1>Title</h1><article>Body</article><aside>Short</aside></main>",
        content_hash="migration",
    )
    old_dir = tmp_path / "site_packages" / str(apex.id)
    candidate_dir = tmp_path / ".site_ai_staging" / str(apex.id)
    old_dir.mkdir(parents=True)
    candidate_dir.mkdir(parents=True)
    new_script.script_path = str(candidate_dir / "0.py")
    for directory in (old_dir, candidate_dir):
        (directory / "0.py").write_text("", encoding="utf-8")
        (directory / "router.py").write_text(f"def route_url(url):\n    return {str(directory / '0.py')!r}\n", encoding="utf-8")
        (directory / "manifest.json").write_text(
            json.dumps(SiteAiPackageManifest(apex_hostname="example.com", apex_domain_id=apex.id, script_id=new_script.id).model_dump(mode="json")),
            encoding="utf-8",
        )
    (candidate_dir / "manifest.json").write_text(
        json.dumps(
            SiteAiPackageManifest(
                apex_hostname="example.com",
                apex_domain_id=apex.id,
                script_id=new_script.id,
                crawlers=[{"script_id": new_script.id, "script": "0.py", "codec": "0.codec.html"}],
            ).model_dump(mode="json")
        ),
        encoding="utf-8",
    )
    (old_dir / "0.codec.html").write_text(
        to_codec_html(Template(parts=["<main><h1>", Hole(field="title"), "</h1></main>"])),
        encoding="utf-8",
    )
    old_meta = _template_meta()
    new_meta = _template_meta()
    new_meta["schema_migration"] = {"renamed": {"body": "content"}, "added": ["summary"]}
    (candidate_dir / "0.codec.html").write_text(
        to_codec_html(Template(
            parts=[
                "<main><h1>", Hole(field="title"),
                "</h1><article>", Hole(field="content"),
                "</article><aside>", Hole(field="summary"),
                "</aside></main>",
            ],
            meta=new_meta,
        )),
        encoding="utf-8",
    )
    old_package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=old_script.id,
        apex_hostname="example.com",
        package_path=str(old_dir),
        package_version="old",
        status="approved",
        contract_json=old_meta,
        approved_git_commit="old",
    )
    candidate = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=new_script.id,
        apex_hostname="example.com",
        package_path=str(candidate_dir),
        package_version="new",
        status="candidate",
        staging_run_id="staging-kadoa",
        contract_json=new_meta,
    )
    db.add_all([old_package, candidate])
    db.flush()
    _bind_historical_lineage(
        db,
        apex=apex,
        old_package=old_package,
        old_scripts=[old_script],
        candidate=candidate,
        new_script=new_script,
    )
    _add_accepted_trial(db, candidate)
    db.add_all([
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=old_package.id,
            script_id=old_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=PRODUCTION_STAGE,
            staging_run_id="",
            record_json={
                "source_url": "https://example.com/a",
                "title": "Title",
                "body": "Body",
                "artifact_refs": _historical_source_refs(artifact),
            },
        ),
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=candidate.id,
            script_id=new_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=STAGING_STAGE,
            staging_run_id=candidate.staging_run_id,
            record_json={"source_url": "https://example.com/a", "title": "Title", "content": "Body", "summary": "Short"},
        ),
    ])
    db.commit()
    _patch_artifact_storage(monkeypatch, {
        artifact.storage_path: b"<main><h1>Title</h1><article>Body</article><aside>Short</aside></main>",
    })
    approved = approve_candidate_package(db, package_id=candidate.id, require_git_commit=False)

    assert approved.status == "approved"


def test_approve_candidate_reextracts_historical_artifact_with_candidate_codec(db, tmp_path, monkeypatch) -> None:
    _init_git_repo(tmp_path)
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    old_script = CrawlerScript(script_path=str(tmp_path / "old.py"), status=ScriptStatus.ACTIVE, is_active=True)
    new_script = CrawlerScript(script_path=str(tmp_path / "new.py"), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, old_script, new_script])
    db.flush()
    artifact = _add_artifact(
        db,
        "<main><h1>Title</h1><article>Historical Body</article></main>",
        content_hash="historical-reextract",
    )
    old_package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=old_script.id,
        apex_hostname="example.com",
        package_path=str(tmp_path / "old-package"),
        package_version="old",
        status="approved",
        contract_json=_template_meta(),
        approved_git_commit="old",
    )
    refused_package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=old_script.id,
        apex_hostname="example.com",
        package_path=str(tmp_path / "refused-package"),
        package_version="refused",
        status="refused",
        contract_json=_template_meta(),
    )
    candidate_dir = tmp_path / ".site_ai_staging" / str(apex.id)
    candidate_dir.mkdir(parents=True)
    (candidate_dir / "router.py").write_text(
        "from pathlib import Path\n\ndef route_url(url):\n    return str(Path(__file__).resolve().parent / '0.py')\n",
        encoding="utf-8",
    )
    (candidate_dir / "0.py").write_text("# candidate\n", encoding="utf-8")
    codec = Template(parts=["<main><h1>", Hole(field="title"), "</h1><article>", Hole(field="body"), "</article></main>"])
    (candidate_dir / "0.codec.html").write_text(to_codec_html(codec), encoding="utf-8")
    new_script.script_path = str(candidate_dir / "0.py")
    (candidate_dir / "manifest.json").write_text(
        json.dumps(
            SiteAiPackageManifest(
                apex_hostname="example.com",
                apex_domain_id=apex.id,
                script_id=new_script.id,
                crawlers=[{"script_id": new_script.id, "script": "0.py", "codec": "0.codec.html"}],
            ).model_dump(mode="json")
        ),
        encoding="utf-8",
    )
    candidate = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=new_script.id,
        apex_hostname="example.com",
        package_path=str(candidate_dir),
        package_version="new",
        status="candidate",
        staging_run_id="staging-reextract",
        contract_json=_template_meta(),
    )
    db.add_all([old_package, refused_package, candidate])
    db.flush()
    _bind_historical_lineage(
        db,
        apex=apex,
        old_package=old_package,
        old_scripts=[old_script],
        candidate=candidate,
        new_script=new_script,
    )
    _add_accepted_trial(db, candidate)
    old_record = {
        "source_url": "https://example.com/a",
        "title": "Title",
        "body": "Historical Body",
        "artifact_refs": _historical_source_refs(artifact),
    }
    db.add_all([
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=old_package.id,
            script_id=old_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=PRODUCTION_STAGE,
            staging_run_id="",
            record_json=old_record,
        ),
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=candidate.id,
            script_id=new_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=STAGING_STAGE,
            staging_run_id=candidate.staging_run_id,
            record_json={"source_url": "https://example.com/a", "title": "Title", "body": "wrong staging body"},
        ),
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=refused_package.id,
            script_id=old_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=PRODUCTION_STAGE,
            staging_run_id="",
            record_json={"source_url": "https://example.com/a", "title": "Wrong", "body": "Wrong"},
        ),
    ])
    db.commit()

    class Storage:
        def get_bytes(self, key):
            assert key == artifact.storage_path
            return b"<main><h1>Title</h1><article>Historical Body</article></main>"

    monkeypatch.setattr("webarchiver.site_ai.historical_acceptance.build_artifact_storage", lambda: Storage())
    approved = approve_candidate_package(db, package_id=candidate.id, require_git_commit=False)

    assert approved.status == "approved"


def test_approve_candidate_scopes_historical_acceptance_to_superseded_crawler(db, tmp_path, monkeypatch) -> None:
    _init_git_repo(tmp_path)
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    old_script = CrawlerScript(script_path=str(tmp_path / "old.py"), status=ScriptStatus.ACTIVE, is_active=True)
    unrelated_old_script = CrawlerScript(script_path=str(tmp_path / "unrelated.py"), status=ScriptStatus.ACTIVE, is_active=True)
    new_script = CrawlerScript(script_path=str(tmp_path / "new.py"), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, old_script, unrelated_old_script, new_script])
    db.flush()
    artifact = _add_artifact(db, "<main><h1>Title</h1><article>Body</article></main>", content_hash="lineage")

    old_package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=old_script.id,
        apex_hostname="example.com",
        package_path=str(tmp_path / "old-package"),
        package_version="old",
        status="approved",
        contract_json=_template_meta(),
        approved_git_commit="old",
    )
    candidate_dir = tmp_path / ".site_ai_staging" / str(apex.id)
    candidate_dir.mkdir(parents=True)
    (candidate_dir / "0.py").write_text("# candidate\n", encoding="utf-8")
    (candidate_dir / "router.py").write_text(f"def route_url(url):\n    return {str(candidate_dir / '0.py')!r}\n", encoding="utf-8")
    (candidate_dir / "0.codec.html").write_text(
        to_codec_html(Template(parts=["<main><h1>", Hole(field="title"), "</h1><article>", Hole(field="body"), "</article></main>"])),
        encoding="utf-8",
    )
    new_script.script_path = str(candidate_dir / "0.py")
    manifest = SiteAiPackageManifest(
        apex_hostname="example.com",
        apex_domain_id=apex.id,
        script_id=new_script.id,
        crawlers=[{"script_id": new_script.id, "script": "0.py", "codec": "0.codec.html", "supersedes": old_script.id}],
    )
    (candidate_dir / "manifest.json").write_text(json.dumps(manifest.model_dump(mode="json")), encoding="utf-8")
    candidate = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=new_script.id,
        apex_hostname="example.com",
        package_path=str(candidate_dir),
        package_version="new",
        status="candidate",
        staging_run_id="staging-lineage",
        contract_json=_template_meta(),
        manifest_json=manifest.model_dump(mode="json"),
    )
    db.add_all([old_package, candidate])
    db.flush()
    _bind_historical_lineage(
        db,
        apex=apex,
        old_package=old_package,
        old_scripts=[old_script, unrelated_old_script],
        candidate=candidate,
        new_script=new_script,
        supersedes=old_script.id,
    )
    _add_accepted_trial(db, candidate)
    db.add_all([
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=old_package.id,
            script_id=old_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=PRODUCTION_STAGE,
            staging_run_id="",
            record_json={
                "source_url": "https://example.com/a",
                "title": "Title",
                "body": "Body",
                "artifact_refs": _historical_source_refs(artifact),
            },
        ),
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=old_package.id,
            script_id=unrelated_old_script.id,
            source_url="https://example.com/unrelated",
            record_key="https://example.com/unrelated",
            record_type="article",
            stage=PRODUCTION_STAGE,
            staging_run_id="",
            record_json={"source_url": "https://example.com/unrelated", "title": "Unrelated", "body": "No artifact ref"},
        ),
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=candidate.id,
            script_id=new_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=STAGING_STAGE,
            staging_run_id=candidate.staging_run_id,
            record_json={"source_url": "https://example.com/a", "title": "Title", "body": "Body"},
        ),
    ])
    db.commit()
    _patch_artifact_storage(monkeypatch, {artifact.storage_path: b"<main><h1>Title</h1><article>Body</article></main>"})
    approved = approve_candidate_package(db, package_id=candidate.id, require_git_commit=False)

    assert approved.status == "approved"


def test_approve_candidate_rejects_candidate_codec_drift_on_historical_artifact(db, tmp_path, monkeypatch) -> None:
    _init_git_repo(tmp_path)
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    old_script = CrawlerScript(script_path=str(tmp_path / "old.py"), status=ScriptStatus.ACTIVE, is_active=True)
    new_script = CrawlerScript(script_path=str(tmp_path / "new.py"), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, old_script, new_script])
    db.flush()
    artifact = _add_artifact(
        db,
        "<main><h1>Title</h1><article>Historical Body</article></main>",
        content_hash="historical-drift",
    )
    old_package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=old_script.id,
        apex_hostname="example.com",
        package_path=str(tmp_path / "old-package"),
        package_version="old",
        status="approved",
        contract_json=_template_meta(),
        approved_git_commit="old",
    )
    candidate_dir = tmp_path / ".site_ai_staging" / str(apex.id)
    candidate_dir.mkdir(parents=True)
    (candidate_dir / "0.py").write_text("# candidate\n", encoding="utf-8")
    (candidate_dir / "router.py").write_text(f"def route_url(url):\n    return {str(candidate_dir / '0.py')!r}\n", encoding="utf-8")
    codec = Template(parts=["<main><section><h1>", Hole(field="title"), "</h1><article>", Hole(field="body"), "</article></section></main>"])
    (candidate_dir / "0.codec.html").write_text(to_codec_html(codec), encoding="utf-8")
    (candidate_dir / "manifest.json").write_text(
        json.dumps(SiteAiPackageManifest(apex_hostname="example.com", apex_domain_id=apex.id, script_id=new_script.id).model_dump(mode="json")),
        encoding="utf-8",
    )
    candidate = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=new_script.id,
        apex_hostname="example.com",
        package_path=str(candidate_dir),
        package_version="new",
        status="candidate",
        staging_run_id="staging-reextract",
        contract_json=_template_meta(),
    )
    db.add_all([old_package, candidate])
    db.flush()
    _bind_historical_lineage(
        db,
        apex=apex,
        old_package=old_package,
        old_scripts=[old_script],
        candidate=candidate,
        new_script=new_script,
    )
    _add_accepted_trial(db, candidate)
    old_record = {
        "source_url": "https://example.com/a",
        "title": "Title",
        "body": "Historical Body",
        "artifact_refs": _historical_source_refs(artifact),
    }
    db.add_all([
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=old_package.id,
            script_id=old_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=PRODUCTION_STAGE,
            staging_run_id="",
            record_json=old_record,
        ),
        SiteAiRecordView(
            apex_domain_id=apex.id,
            site_package_id=candidate.id,
            script_id=new_script.id,
            source_url="https://example.com/a",
            record_key="https://example.com/a",
            record_type="article",
            stage=STAGING_STAGE,
            staging_run_id=candidate.staging_run_id,
            record_json={"source_url": "https://example.com/a", "title": "Title", "body": "Historical Body"},
        ),
    ])
    db.commit()

    class Storage:
        def get_bytes(self, key):
            assert key == artifact.storage_path
            return b"<main><h1>Title</h1><article>Historical Body</article></main>"

    monkeypatch.setattr("webarchiver.site_ai.historical_acceptance.build_artifact_storage", lambda: Storage())

    with pytest.raises(SiteAiAssertionError) as exc:
        approve_candidate_package(db, package_id=candidate.id, require_git_commit=False)

    assert exc.value.failure_kind == "historical_acceptance_fail"
    assert exc.value.evidence["status"] in {"drift", "route_mismatch"}


def test_render_dispatcher_routes_approved_apex_to_package_render(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path, db=db)
    for index in range(10):
        service.execute_url(db, f"https://example.com/a-{index}")
    approve_candidate_package(db, package_id=package.id)

    via_render = service.render(db, url="https://example.com/a-0")
    via_site_ai = service.render_site_ai_url(db, url="https://example.com/a-0")

    assert via_render.html == via_site_ai.html
    assert "Body text for https://example.com/a-0" in via_render.html


def test_production_execution_marks_finalize_review_at_threshold(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path, db=db)
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)
    db.commit()

    for index in range(PRODUCTION_FINALIZE_THRESHOLD):
        service.execute_url(db, f"https://example.com/production-{index}")

    db.refresh(package)
    assert package.production_success_count == PRODUCTION_FINALIZE_THRESHOLD
    assert package.review_checkpoint_json["action"] == "human_finalize_due"
    assert package.review_checkpoint_json["llm_review_status"] == "completed"
    assert package.review_checkpoint_json["threshold"] == PRODUCTION_FINALIZE_THRESHOLD
    assert isinstance(package.review_checkpoint_json["created_at"], int)


def test_production_success_uses_exactly_one_physical_root_commit(
    db,
    tmp_path,
) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path, db=db)
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)
    db.commit()

    with _physical_root_commits(db) as commits:
        result = service.execute_url(db, "https://example.com/one-root-commit")

    assert isinstance(result, ScriptExecutionResult)
    assert commits == ["commit"]


@pytest.mark.parametrize(
    "failure_seam",
    ["governance", "records", "projection"],
)
def test_production_precommit_platform_failure_has_zero_root_commits(
    db,
    tmp_path,
    monkeypatch,
    failure_seam: str,
) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path, db=db)
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)
    db.commit()
    before = _durable_site_ai_counts(db)

    failure = {
        "governance": SiteAiGovernanceConflict("injected governance failure"),
        "records": RecordViewPersistenceError("injected record failure"),
        "projection": SiteAiPlatformPersistenceError("injected projection failure"),
    }[failure_seam]
    target = {
        "governance": "record_production_success",
        "records": "_persist_site_ai_records",
        "projection": "site_ai_public_result",
    }[failure_seam]

    def fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(
        f"webarchiver.site_ai.execution.{target}",
        fail,
    )

    with _physical_root_commits(db) as commits:
        with pytest.raises(type(failure), match=str(failure)):
            service.execute_url(db, f"https://example.com/failed-{failure_seam}")

    assert commits == []
    Session = sessionmaker(bind=db.get_bind(), future=True)
    with Session() as verify:
        persisted = verify.get(SiteAiPackage, package.id)
        assert _durable_site_ai_counts(verify) == before
        assert persisted.status == "approved"
        assert persisted.production_success_count == 0


@pytest.mark.parametrize(
    "failure_seam",
    ["governance", "records", "projection"],
)
def test_nonisolated_trial_precommit_platform_failure_has_zero_root_commits(
    db,
    tmp_path,
    monkeypatch,
    failure_seam: str,
) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path, db=db)
    before = _durable_site_ai_counts(db)

    failure = {
        "governance": SiteAiGovernanceConflict("injected governance failure"),
        "records": RecordViewPersistenceError("injected record failure"),
        "projection": SiteAiPlatformPersistenceError("injected projection failure"),
    }[failure_seam]
    target = {
        "governance": "record_trial_success",
        "records": "_persist_site_ai_records",
        "projection": "site_ai_public_result",
    }[failure_seam]

    def fail(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(
        f"webarchiver.site_ai.execution.{target}",
        fail,
    )

    with _physical_root_commits(db) as commits:
        with pytest.raises(type(failure), match=str(failure)):
            service.execute_url(db, f"https://example.com/failed-{failure_seam}")

    assert commits == []
    Session = sessionmaker(bind=db.get_bind(), future=True)
    with Session() as verify:
        persisted_package = verify.get(SiteAiPackage, package.id)
        persisted_trial = verify.query(SiteAiTrialRun).filter(
            SiteAiTrialRun.site_package_id == package.id
        ).one()
        assert _durable_site_ai_counts(verify) == before
        assert persisted_package.status == "staging"
        assert persisted_trial.status == "running"
        assert persisted_trial.executed_url_count == 0


def test_human_finalize_decision_is_terminal(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path, db=db)
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)
    db.commit()
    for index in range(PRODUCTION_FINALIZE_THRESHOLD):
        service.execute_url(db, f"https://example.com/production-{index}")

    run_due_production_review(db, package=package, review_runner=_ProductionReviewProvider())
    record_production_review_decision(db, package_id=package.id, decision="finalize", reviewer="human")

    db.refresh(package)
    assert package.status == "finalized"
    assert package.reviewed_at is not None

    # finalized is terminal: further production captures never re-open review.
    package.review_checkpoint_json = None
    db.flush()
    for index in range(PRODUCTION_FINALIZE_THRESHOLD):
        service.execute_url(db, f"https://example.com/post-final-{index}")
    db.refresh(package)
    assert package.review_checkpoint_json is None


def test_update_notes_after_review_does_not_rearm_auto_review(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path, db=db)
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)
    db.commit()
    for index in range(PRODUCTION_FINALIZE_THRESHOLD):
        service.execute_url(db, f"https://example.com/production-{index}")

    run_due_production_review(db, package=package, review_runner=_ProductionReviewProvider())
    db.refresh(package)
    assert package.review_checkpoint_json["action"] == "human_finalize_due"

    # The human declines to finalize and merely updates notes; the auto @10 review
    # has already fired once and must NOT re-arm on subsequent production captures.
    record_production_review_decision(db, package_id=package.id, decision="update_notes", reviewer="human", note="tweak")
    for index in range(PRODUCTION_FINALIZE_THRESHOLD):
        service.execute_url(db, f"https://example.com/more-{index}")

    db.refresh(package)
    assert package.status == "approved"
    assert (package.review_checkpoint_json or {}).get("action") != "llm_review_due"


def test_human_finalize_requires_llm_review(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)

    def failed_review(**_kwargs):
        raise RuntimeError("review unavailable")

    service = _service_for_package(
        crawler_path,
        db=db,
        production_review_runner=failed_review,
    )
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)
    db.commit()
    for index in range(PRODUCTION_FINALIZE_THRESHOLD):
        service.execute_url(db, f"https://example.com/production-{index}")

    with pytest.raises(ValueError, match="completed LLM production review"):
        record_production_review_decision(db, package_id=package.id, decision="finalize", reviewer="human")


def test_human_instruction_freezes_package_and_records_review_history(db, tmp_path) -> None:
    from webarchiver.application.crawl_plans import register_plan

    package, _script, _router_path, _crawler_path = _create_site_ai_package(db, tmp_path)
    plan = register_plan(
        db,
        route_script_id=package.script_id,
        entrypoint="plans.py:incremental",
        interval_seconds=86400,
        now=datetime.now(UTC),
    )
    db.add(
        SiteAiRecordView(
            apex_domain_id=package.apex_domain_id,
            site_package_id=package.id,
            script_id=package.script_id,
            source_url="https://example.com/old",
            record_key="https://example.com/old",
            record_type="article",
            stage=STAGING_STAGE,
            staging_run_id=package.staging_run_id,
            record_json={"source_url": "https://example.com/old", "title": "Old", "body": "Old body"},
        )
    )
    db.commit()

    record_human_instruction(db, package_id=package.id, instruction="Do not save recommendations", reviewer="human")

    history_path = Path(package.package_path, "reviews", "review_history.jsonl")
    assert not history_path.exists()
    db.commit()

    db.refresh(package)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    history = history_path.read_text(encoding="utf-8")
    assert package.status == "frozen"
    assert apex.status == "paused"
    assert package.failure_summary_json["instruction"] == "Do not save recommendations"
    assert isinstance(package.failure_summary_json["created_at"], int)
    assert "human_instruction" in history
    assert db.query(SiteAiRecordView).filter(SiteAiRecordView.is_deleted.is_(False)).count() == 0
    assert plan.status == "paused"
    trial = db.query(SiteAiTrialRun).filter(
        SiteAiTrialRun.site_package_id == package.id
    ).one()
    assert trial.status == "failed"
    assert trial.acceptance_reason == "human_rewrite_requested"


def test_rewrite_discards_agent_result_when_reserved_context_changes(db, tmp_path) -> None:
    script = CrawlerScript(
        script_path=str(tmp_path / "old.py"),
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
    apex = ApexDomain(
        apex_hostname="example.com",
        status="paused",
        route_script_id=0,
        notes_json={"unrelated": "preserved"},
    )
    db.add_all([script, apex])
    db.flush()
    package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=script.id,
        apex_hostname=apex.apex_hostname,
        package_path=str(tmp_path / "old-package"),
        status="frozen",
        staging_run_id="old-run",
        failure_summary_json={"reason": "original"},
    )
    db.add(package)
    db.commit()

    def stale_agent(active_db, **kwargs):
        assert active_db.in_transaction() is False
        agent_apex = kwargs["apex"]
        assert agent_apex.notes_json["unrelated"] == "preserved"
        assert "site_ai_generation_lease" not in agent_apex.notes_json
        current = active_db.get(SiteAiPackage, package.id)
        current.failure_summary_json = {"reason": "newer governance evidence"}
        active_db.commit()
        return {
            "status": "refused",
            "generated_spec": {"decision": "refuse_generation"},
            "refusal": {"reason": "stale rewrite result"},
        }

    service = SiteAiCrawlerGenerationService(agent_generation_fn=stale_agent)
    with pytest.raises(GenerationLeaseConflict, match="changed"):
        service.rewrite_frozen_package(
            db,
            package_id=package.id,
            instruction="repair the original failure",
        )

    db.refresh(apex)
    db.refresh(package)
    assert db.query(SiteAiPackage).count() == 1
    assert package.status == "frozen"
    assert package.failure_summary_json == {"reason": "newer governance evidence"}
    assert current_generation_lease(apex) is None
    assert apex.notes_json["unrelated"] == "preserved"


def test_rewrite_frozen_package_materializes_new_staging_candidate(db, tmp_path, monkeypatch) -> None:
    package, deployed_script, _router_path, _crawler_path = _create_site_ai_package(db, tmp_path)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    production_dir = site_package_dir(int(package.script_id))
    production_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(package.package_path, production_dir)
    package.package_path = str(production_dir)
    package.status = "approved"
    deployed_script.script_path = str(production_dir / "0.py")
    deployed_script.status = ScriptStatus.ACTIVE
    deployed_script.is_active = True
    apex.route_script_id = int(package.script_id)
    db.commit()
    sample_url = "https://example.com/rewrite"
    sample_html = _matching_codec_html(sample_url)
    artifact = _add_html_capture_for_apex(db, apex, sample_html, url=sample_url, content_hash="rewrite-good")
    record_human_instruction(db, package_id=package.id, instruction="rewrite body selector")
    source = tmp_path / "rewrite.py"
    source.write_text("def capture_url(**kwargs):\n    return {'record_view': {}}\n", encoding="utf-8")
    workflow = SimpleNamespace(
        create_and_optionally_trial=lambda *args, **kwargs: {
            "status": "trial",
            "script_id": 99,
            "script_path": str(source),
            "generated_spec": _generated_spec_payload(decision="rewrite"),
        }
    )
    script = CrawlerScript(script_path=str(source), status=ScriptStatus.TRIAL, is_active=False)
    db.add(script)
    db.flush()
    workflow.create_and_optionally_trial = lambda *args, **kwargs: {  # type: ignore[method-assign]
        "status": "trial",
        "script_id": script.id,
        "script_path": str(source),
        "script_name": "1.py",
        "generated_spec": _generated_spec_payload(decision="rewrite"),
    }
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: tmp_path / "scripts_root")
    service = SiteAiCrawlerGenerationService(
        agent_generation_fn=_agent_fn(workflow.create_and_optionally_trial(), tmp_path / "draft"),
        storage_factory=_artifact_storage_factory({artifact.storage_path: sample_html.encode("utf-8")}),
    )

    result = service.rewrite_frozen_package(db, package_id=package.id, instruction="skip recommendations")

    db.refresh(package)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    new_package = db.query(SiteAiPackage).filter(SiteAiPackage.id == result["site_package_id"]).one()
    assert result["status"] == "staging"
    assert package.status == "refused"
    assert new_package.status == "staging"
    assert apex.status == "active"


def test_degraded_plans_feed_the_rewrite_repair_context(db, tmp_path) -> None:
    from webarchiver.application.crawl_plans import pause_plans
    from webarchiver.site_ai.generation_payloads import rewrite_context as build_rewrite_context
    from webarchiver.site_ai.generation_workflow import _degraded_plans

    package, script, _router_path, _crawler_path = _create_site_ai_package(db, tmp_path)
    now = datetime.now(UTC)
    db.add(
        CrawlPlan(
            route_script_id=script.id,
            entrypoint="plans.py:incremental",
            interval_seconds=86400,
            status="degraded",
            next_run_at=now,
            consecutive_failures=5,
            last_error="AssertionError: search page no longer time-ordered",
        )
    )
    db.add(
        CrawlPlan(
            route_script_id=script.id,
            entrypoint="plans.py:full",
            interval_seconds=None,
            status="active",
            next_run_at=now,
        )
    )
    db.commit()

    assert pause_plans(db, route_script_id=script.id) == 1

    degraded = _degraded_plans(db, package)
    context = build_rewrite_context(package, instruction="fix pagination assert", degraded_plans=degraded)

    assert [row["entrypoint"] for row in degraded] == ["plans.py:incremental"]
    assert degraded[0]["last_error"].startswith("AssertionError")
    assert context["degraded_plans"] == degraded
    assert context["human_instruction"] == "fix pagination assert"


def test_rewrite_context_omits_degraded_plans_when_none(db, tmp_path) -> None:
    from webarchiver.site_ai.generation_payloads import rewrite_context as build_rewrite_context

    package, _script, _router_path, _crawler_path = _create_site_ai_package(db, tmp_path)

    context = build_rewrite_context(package, instruction=None, degraded_plans=[])

    assert "degraded_plans" not in context
    assert "human_instruction" not in context


def test_staging_assert_failure_freezes_apex_and_clears_staging(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    db.add(
        SiteAiRecordView(
            apex_domain_id=package.apex_domain_id,
            site_package_id=package.id,
            script_id=package.script_id,
            source_url="https://example.com/old",
            record_key="https://example.com/old",
            record_type="article",
            stage=STAGING_STAGE,
            staging_run_id=package.staging_run_id,
            record_json={"source_url": "https://example.com/old", "title": "Old", "body": "Old body"},
        )
    )
    db.commit()
    service = _service_for_package(crawler_path, db=db, fail=True)

    with pytest.raises(TrialExecutionError):
        service.execute_url(db, "https://example.com/bad")

    db.refresh(package)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    assert package.status == "frozen"
    assert apex.status == "paused"
    assert db.query(SiteAiRecordView).filter(SiteAiRecordView.stage == STAGING_STAGE, SiteAiRecordView.is_deleted.is_(False)).count() == 0


def test_unknown_route_fails_platform_route_assert(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)

    def load_module(path: str):
        if path.endswith("router.py"):
            return SimpleNamespace(route_url=lambda _url: "")  # the router rejects the URL -> unknown route
        return SimpleNamespace(capture_url=lambda **_kw: {}, __file__=str(crawler_path))

    service = ScriptExecutionService(
        load_script_module_fn=load_module,
        production_review_runner=lambda **_kwargs: {"decision": "continue"},
    )

    with pytest.raises(TrialExecutionError) as exc:
        service.execute_url(db, "https://example.com/other")

    assert exc.value.error_kind == "unknown_route"
    assert exc.value.evidence["status"] == "unrouted"


def test_trial_uses_routed_numbered_script_for_render_assert(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    crawler_path.write_text(
        "def render_url(url, *, db=None, stage='production'):\n"
        "    return {'html': '<main>empty package render</main>', 'record_keys': []}\n"
        "def get_record_by_url(url, *, db=None, stage='production'):\n    return []\n",
        encoding="utf-8",
    )
    service = _service_for_package(crawler_path, db=db)

    with pytest.raises(TrialExecutionError) as exc:
        service.execute_url(db, "https://example.com/a")

    assert exc.value.error_kind == "render_assert_fail"


def test_production_uses_routed_numbered_script_for_render_assert(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    crawler_path.write_text(
        "def render_url(url, *, db=None, stage='production'):\n"
        "    if stage == 'production':\n"
        "        return {'html': '<main><dt>title</dt><dt>body</dt></main>', 'record_keys': []}\n"
        "    body = 'Body text for ' + url\n"
        "    return {'html': '<main><dt>title</dt><dd>Title</dd><dt>body</dt><dd>' + body + '</dd></main>', 'record_keys': [url]}\n"
        "def get_record_by_url(url, *, db=None, stage='production'):\n    return []\n",
        encoding="utf-8",
    )
    service = _service_for_package(crawler_path, db=db)
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)
    db.commit()

    with pytest.raises(SiteAiAssertionError) as exc:
        service.execute_url(db, "https://example.com/production")

    db.refresh(package)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    assert exc.value.failure_kind == "render_assert_fail"
    assert package.status == "frozen"
    assert apex.status == "paused"


@pytest.mark.parametrize("stage", [STAGING_STAGE, PRODUCTION_STAGE])
def test_codec_assert_requires_capture_artifact_even_with_script_payload(db, tmp_path, stage: str) -> None:
    package, script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    package.status = "approved" if stage == PRODUCTION_STAGE else "staging"
    db.flush()
    url = "https://example.com/no-artifact"
    result = ScriptExecutionResult(
        script_path=str(crawler_path),
        capture_id=404,
        capture_kind="get",
        script_id=script.id,
        result={
            "record_view": {"source_url": url, "title": "Title", "body": f"Body text for {url}"},
            "_site_ai_assert_html": _matching_codec_html(url),
            "_site_ai_codec_assert": {"status": "ok", "drift": [], "quality": {}, "residual_breakdown": {}},
        },
    )

    with pytest.raises(SiteAiAssertionError) as exc:
        store_site_ai_result(
            db,
            url=url,
            package=package,
            contract=load_template_contract(Path(package.package_path), script_path=crawler_path),
            result=result,
            stage=stage,
            staging_run_id=package.staging_run_id or "",
            route_name="0",
            script_id=script.id,
            script_path=str(crawler_path),
        )

    assert exc.value.failure_kind == "structure_assert_fail"
    assert exc.value.evidence["status"] == "codec_artifact_missing"


def test_platform_record_view_uses_capture_codec_extraction_over_script_payload(db, tmp_path) -> None:
    package, script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    url = "https://example.com/script-lies"
    html = _matching_codec_html(url)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    artifact = _add_html_capture_for_apex(db, apex, html, url=url, content_hash="script-lies")
    capture_id = db.query(GetCapture).filter(GetCapture.artifact_id == artifact.id).one().id
    result = ScriptExecutionResult(
        script_path=str(crawler_path),
        capture_id=capture_id,
        capture_kind="get",
        script_id=script.id,
        result={
            "artifact_id": artifact.id,
            "record_view": {"source_url": url, "title": "Script Title", "body": "script lies"},
            "_site_ai_assert_html": '<main><article><h1 class="title">Script Title</h1><div class="body">script lies</div></article></main>',
            "_site_ai_codec_assert": {
                "status": "ok",
                "drift": [],
                "extracted": {"title": "Script Title", "body": "script lies"},
                "quality": {},
                "residual_breakdown": {},
            },
        },
    )

    records = store_site_ai_result(
        db,
        url=url,
        package=package,
        contract=load_template_contract(Path(package.package_path), script_path=crawler_path),
        result=result,
        stage=STAGING_STAGE,
        staging_run_id=package.staging_run_id or "",
        route_name="0",
        script_id=script.id,
        script_path=str(crawler_path),
        artifact_storage_factory=_artifact_storage_factory({artifact.storage_path: html.encode("utf-8")}),
    )

    row = db.query(SiteAiRecordView).filter(SiteAiRecordView.source_url == url).one()
    assert records[0]["title"] == "Title"
    assert records[0]["body"] == f"Body text for {url}"
    assert row.record_json["title"] == "Title"
    assert row.record_json["body"] == f"Body text for {url}"
    assert row.record_json["artifact_refs"]["source_capture"]["artifact_id"] == artifact.id
    assert "record_view" not in result.result


def test_platform_overwrites_script_crawl_time_from_capture_finished_at(
    db,
    tmp_path,
) -> None:
    package, script, _router_path, crawler_path = _create_site_ai_package(
        db,
        tmp_path,
    )
    url = "https://example.com/trusted-crawl-time"
    html = _matching_codec_html(url)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    artifact = _add_html_capture_for_apex(
        db,
        apex,
        html,
        url=url,
        content_hash="trusted-crawl-time",
    )
    capture = db.query(GetCapture).filter(GetCapture.artifact_id == artifact.id).one()
    capture.finished_at = datetime(2026, 7, 21, 12, 34, 56, 789000)
    result = ScriptExecutionResult(
        script_path=str(crawler_path),
        capture_id=capture.id,
        capture_kind="get",
        script_id=script.id,
        result={
            "artifact_id": artifact.id,
            "record_view": {
                "source_url": "https://attacker.invalid/forged",
                "title": "Script Title",
                "body": "script body",
                "crawl_time": "1900-01-01T00:00:00Z",
                "source_capture_id": 999999,
                "artifact_refs": {
                    "source_capture": {
                        "artifact_id": 999999,
                        "capture_kind": "post",
                        "content_type": "application/json",
                        "kind": "forged",
                    }
                },
            },
            "_site_ai_assert_html": html,
        },
    )

    records = store_site_ai_result(
        db,
        url=url,
        package=package,
        contract=load_template_contract(
            Path(package.package_path),
            script_path=crawler_path,
        ),
        result=result,
        stage=STAGING_STAGE,
        staging_run_id=package.staging_run_id or "",
        route_name="0",
        script_id=script.id,
        script_path=str(crawler_path),
        artifact_storage_factory=_artifact_storage_factory(
            {artifact.storage_path: html.encode("utf-8")}
        ),
    )

    expected = unix_seconds(capture.finished_at)
    row = db.query(SiteAiRecordView).filter(SiteAiRecordView.source_url == url).one()
    assert records[0]["crawl_time"] == expected
    assert records[0]["source_url"] == url
    assert records[0]["source_capture_id"] == capture.id
    assert records[0]["artifact_refs"]["source_capture"] == {
        "artifact_id": artifact.id,
        "capture_kind": "get",
        "content_type": "text/html",
        "kind": "site_ai_source_capture",
    }
    assert row.record_json["crawl_time"] == expected
    assert row.record_json["source_url"] == url
    assert row.record_json["source_capture_id"] == capture.id
    assert row.record_json["artifact_refs"]["source_capture"] == records[0][
        "artifact_refs"
    ]["source_capture"]
    assert "record_view" not in result.result


def test_platform_rejects_record_when_capture_finished_at_is_missing(
    db,
    tmp_path,
) -> None:
    package, script, _router_path, crawler_path = _create_site_ai_package(
        db,
        tmp_path,
    )
    url = "https://example.com/missing-crawl-time"
    html = _matching_codec_html(url)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    artifact = _add_html_capture_for_apex(
        db,
        apex,
        html,
        url=url,
        content_hash="missing-crawl-time",
    )
    capture = db.query(GetCapture).filter(GetCapture.artifact_id == artifact.id).one()
    capture.finished_at = None
    result = ScriptExecutionResult(
        script_path=str(crawler_path),
        capture_id=capture.id,
        capture_kind="get",
        script_id=script.id,
        result={
            "artifact_id": artifact.id,
            "record_view": {
                "source_url": url,
                "title": "Script Title",
                "body": "script body",
            },
            "_site_ai_assert_html": html,
        },
    )

    with pytest.raises(SiteAiAssertionError) as exc:
        store_site_ai_result(
            db,
            url=url,
            package=package,
            contract=load_template_contract(
                Path(package.package_path),
                script_path=crawler_path,
            ),
            result=result,
            stage=STAGING_STAGE,
            staging_run_id=package.staging_run_id or "",
            route_name="0",
            script_id=script.id,
            script_path=str(crawler_path),
            artifact_storage_factory=_artifact_storage_factory(
                {artifact.storage_path: html.encode("utf-8")}
            ),
        )

    assert exc.value.failure_kind == "record_assert_fail"
    assert exc.value.evidence["status"] == "record_capture_finished_at_missing"
    assert (
        db.query(SiteAiRecordView)
        .filter(SiteAiRecordView.source_url == url)
        .count()
        == 0
    )


@pytest.mark.parametrize(
    ("field", "value", "expected_status"),
    [
        ("status", CaptureStatus.FAILED, "record_capture_unsuccessful"),
        ("http_status", 500, "record_capture_unsuccessful"),
        ("artifact_id", None, "record_capture_unsuccessful"),
        ("is_deleted", True, "record_capture_missing"),
    ],
)
def test_trusted_capture_provenance_rejects_unsuccessful_get_capture(
    db,
    tmp_path,
    field: str,
    value: object,
    expected_status: str,
) -> None:
    package, script, _router_path, crawler_path = _create_site_ai_package(
        db,
        tmp_path,
    )
    url = "https://example.com/untrusted-get-capture"
    html = _matching_codec_html(url)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    artifact = _add_html_capture_for_apex(
        db,
        apex,
        html,
        url=url,
        content_hash=f"untrusted-get-{field}",
    )
    capture = db.query(GetCapture).filter(GetCapture.artifact_id == artifact.id).one()
    setattr(capture, field, value)
    db.flush()

    with pytest.raises(SiteAiAssertionError) as exc:
        _trusted_capture_provenance(
            db,
            result=ScriptExecutionResult(
                script_path=str(crawler_path),
                capture_id=capture.id,
                capture_kind="get",
                script_id=script.id,
                result={},
            ),
            url=url,
            package_id=package.id,
        )

    assert exc.value.failure_kind == "record_assert_fail"
    assert exc.value.evidence["status"] == expected_status


def test_trusted_capture_provenance_uses_successful_post_response_artifact(
    db,
    tmp_path,
) -> None:
    package, script, _router_path, crawler_path = _create_site_ai_package(
        db,
        tmp_path,
    )
    artifact = _add_artifact(db, "{}", content_hash="trusted-post-response")
    captured_at = datetime(2026, 7, 21, 13, 14, 15, tzinfo=UTC)
    capture = PostCapture(
        url_id=1,
        script_id=script.id,
        request_body_id=1,
        response_artifact_id=artifact.id,
        status=CaptureStatus.COMPLETED,
        http_status=204,
        started_at=captured_at,
        finished_at=captured_at,
    )
    db.add(capture)
    db.flush()
    result = ScriptExecutionResult(
        script_path=str(crawler_path),
        capture_id=capture.id,
        capture_kind="post",
        script_id=script.id,
        result={},
    )

    provenance = _trusted_capture_provenance(
        db,
        result=result,
        url="https://example.com/trusted-post-capture",
        package_id=package.id,
    )
    assert provenance.source_url == "https://example.com/trusted-post-capture"
    assert provenance.crawl_time == unix_seconds(captured_at)
    assert provenance.artifact_id == artifact.id
    assert provenance.capture_kind == "post"
    assert provenance.content_type == "text/html"

    capture.response_artifact_id = None
    db.flush()
    with pytest.raises(SiteAiAssertionError) as exc:
        _trusted_capture_provenance(
            db,
            result=result,
            url="https://example.com/trusted-post-capture",
            package_id=package.id,
        )
    assert exc.value.evidence["status"] == "record_capture_unsuccessful"
    assert exc.value.evidence["artifact_field"] == "response_artifact_id"


def test_platform_rejects_script_multiple_record_rows_for_single_codec_record(db, tmp_path) -> None:
    package, script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    url = "https://example.com/script-many"
    html = _matching_codec_html(url)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    artifact = _add_html_capture_for_apex(db, apex, html, url=url, content_hash="script-many")
    capture_id = db.query(GetCapture).filter(GetCapture.artifact_id == artifact.id).one().id
    result = ScriptExecutionResult(
        script_path=str(crawler_path),
        capture_id=capture_id,
        capture_kind="get",
        script_id=script.id,
        result={
            "artifact_id": artifact.id,
            "saved_records": [
                {"source_url": url, "title": "Script Title A", "body": "script row a"},
                {"source_url": url, "title": "Script Title B", "body": "script row b"},
            ],
        },
    )

    with pytest.raises(SiteAiAssertionError) as exc:
        store_site_ai_result(
            db,
            url=url,
            package=package,
            contract=load_template_contract(Path(package.package_path), script_path=crawler_path),
            result=result,
            stage=STAGING_STAGE,
            staging_run_id=package.staging_run_id or "",
            route_name="0",
            script_id=script.id,
            script_path=str(crawler_path),
            artifact_storage_factory=_artifact_storage_factory({artifact.storage_path: html.encode("utf-8")}),
        )

    assert exc.value.failure_kind == "record_assert_fail"
    assert exc.value.evidence["status"] == "codec_record_cardinality_mismatch"
    assert db.query(SiteAiRecordView).filter(SiteAiRecordView.source_url == url).count() == 0


def test_failure_evidence_is_temporary_and_cleared_after_rewrite(db, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: tmp_path,
    )
    package, script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    assert Path(package.package_path) == site_package_dir(script.id)
    apex.route_script_id = script.id
    script.status = ScriptStatus.ACTIVE
    script.is_active = True
    sample_url = "https://example.com/rewrite-after-failure"
    sample_html = _matching_codec_html(sample_url)
    artifact = _add_html_capture_for_apex(db, apex, sample_html, url=sample_url, content_hash="rewrite-failure-good")
    # Historical rewrite input is a prior durable fact. The later failing
    # execution must be free to roll back its whole transaction before it
    # commits failure governance.
    db.commit()
    failing_service = _service_for_package(crawler_path, fail=True)

    with pytest.raises(TrialExecutionError):
        failing_service.execute_url(db, "https://example.com/bad")

    db.refresh(package)
    # 暂时落盘: evidence is persisted so a deferred rewrite can consume it, but
    # it must never carry raw HTML.
    assert package.status == "frozen"
    assert package.failure_summary_json is not None
    assert package.failure_summary_json["raw_html_included"] is False

    source = tmp_path / "rewrite.py"
    source.write_text("def capture_url(**kwargs):\n    return {'record_view': {}}\n", encoding="utf-8")
    rewrite_script = CrawlerScript(script_path=str(source), status=ScriptStatus.TRIAL, is_active=False)
    db.add(rewrite_script)
    db.flush()
    workflow = SimpleNamespace(
        create_and_optionally_trial=lambda *args, **kwargs: {
            "status": "trial",
            "script_id": rewrite_script.id,
            "script_path": str(source),
            "script_name": "1.py",
            "generated_spec": _generated_spec_payload(decision="rewrite"),
        }
    )
    rewrite_service = SiteAiCrawlerGenerationService(
        agent_generation_fn=_agent_fn(workflow.create_and_optionally_trial(), tmp_path / "draft"),
        storage_factory=_artifact_storage_factory({artifact.storage_path: sample_html.encode("utf-8")}),
    )

    rewrite_service.rewrite_frozen_package(db, package_id=package.id, instruction="fix body selector")

    db.refresh(package)
    # 用完即删: once the rewrite has consumed the evidence it is deleted.
    assert package.status == "refused"
    assert package.failure_summary_json is None


def test_failure_evidence_cleared_when_frozen_package_rejected(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    failing_service = _service_for_package(crawler_path, db=db, fail=True)

    with pytest.raises(TrialExecutionError):
        failing_service.execute_url(db, "https://example.com/bad")

    db.refresh(package)
    assert package.failure_summary_json is not None

    reject_candidate_package(db, package_id=package.id, review_note="not worth a script")

    db.refresh(package)
    assert package.status == "refused"
    assert package.failure_summary_json is None


def test_reject_keeps_draft_files_when_root_transaction_rolls_back(
    db,
    tmp_path,
) -> None:
    package, _script, _router_path, _crawler_path = _create_site_ai_package(db, tmp_path)
    draft = Path(package.package_path)

    reject_candidate_package(db, package_id=package.id, review_note="rollback")
    assert draft.is_dir()
    db.rollback()

    db.refresh(package)
    assert draft.is_dir()
    assert package.status == "staging"


def test_reject_discards_draft_files_only_after_root_commit(db, tmp_path) -> None:
    package, _script, _router_path, _crawler_path = _create_site_ai_package(db, tmp_path)
    draft = Path(package.package_path)

    reject_candidate_package(db, package_id=package.id, review_note="commit")
    assert draft.is_dir()
    db.commit()

    assert not draft.exists()
    db.refresh(package)
    assert package.status == "refused"


def test_reject_commit_failure_preserves_draft_and_database_state(
    db,
    tmp_path,
) -> None:
    package, _script, _router_path, _crawler_path = _create_site_ai_package(db, tmp_path)
    package_id = package.id
    draft = Path(package.package_path)

    reject_candidate_package(db, package_id=package_id, review_note="failed commit")

    def fail_commit(_session) -> None:
        raise RuntimeError("injected commit failure")

    event.listen(db, "before_commit", fail_commit)
    try:
        with pytest.raises(RuntimeError, match="injected commit failure"):
            db.commit()
    finally:
        event.remove(db, "before_commit", fail_commit)
    assert draft.is_dir()
    db.rollback()

    Session = sessionmaker(bind=db.get_bind(), future=True)
    with Session() as verify:
        assert verify.get(SiteAiPackage, package_id).status == "staging"
    assert draft.is_dir()


def test_rejecting_frozen_production_package_clears_its_active_route(
    db,
    tmp_path,
) -> None:
    package, script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path, db=db)
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)
    db.commit()

    package.status = "frozen"
    apex = db.get(ApexDomain, package.apex_domain_id)
    apex.status = "paused"
    db.commit()

    reject_candidate_package(db, package_id=package.id, review_note="retire")
    db.commit()

    db.refresh(package)
    db.refresh(script)
    db.refresh(apex)
    assert package.status == "refused"
    assert apex.status == "active"
    assert apex.route_script_id == 0
    assert script.status == ScriptStatus.VALIDATED
    assert script.is_active is False


def _custom_table_service_for_package(crawler_path: Path, *, db=None) -> ScriptExecutionService:
    payloads: dict[str, bytes] = {}

    def load_module(path: str):
        if path.endswith("router.py"):
            return SimpleNamespace(route_url=lambda _url: str(crawler_path))

        def capture_url(*, script_id: int, url: str):
            html = _matching_codec_html(url)
            execution_db = current_runtime().db
            apex = execution_db.query(ApexDomain).filter(
                ApexDomain.apex_hostname == "example.com"
            ).one()
            artifact = _add_html_capture_for_apex(
                execution_db,
                apex,
                html,
                url=url,
                content_hash=_content_hash("custom-table", url, len(payloads)),
            )
            payloads[artifact.storage_path] = html.encode("utf-8")
            capture_id = execution_db.query(GetCapture).filter(
                GetCapture.artifact_id == artifact.id
            ).one().id
            runtime = current_runtime()
            recorded = RecordedCapture(
                kind="get",
                id=capture_id,
                persistence_receipt=PLATFORM_STORE_RECEIPT,
                result={"_site_ai_assert_html": html},
            )
            runtime.record_platform_store(recorded)
            runtime.write_capture_record(recorded, None)
            return {"authored_return_is_ignored": True}

        return SimpleNamespace(capture_url=capture_url, __file__=str(crawler_path))

    return ScriptExecutionService(
        load_script_module_fn=load_module,
        production_review_runner=lambda **_kwargs: {"decision": "continue"},
        artifact_storage_factory=_artifact_storage_factory(payloads),
    )


def test_self_storing_contract_skips_record_view_and_still_trials(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    template = _template()
    template.meta["record_identity"] = {"url_to_record_cardinality": "none"}
    (crawler_path.parent / "0.codec.html").write_text(to_codec_html(template), encoding="utf-8")
    service = _custom_table_service_for_package(crawler_path, db=db)

    for index in range(10):
        service.execute_url(db, f"https://example.com/c-{index}")

    db.refresh(package)
    assert package.status == "candidate"
    # The script self-stored via its custom table, so no platform record_view rows exist.
    assert db.query(SiteAiRecordView).filter(SiteAiRecordView.is_deleted.is_(False)).count() == 0


def _add_artifact(db, html: str, *, content_hash: str) -> Artifact:
    data = html.encode("utf-8")
    # Replay fixtures must model the real Artifact identity, not merely use a
    # label padded to a digest-shaped string.
    _ = content_hash
    content_hash = xxhash.xxh3_128_hexdigest(data)
    artifact_file = ArtifactFile(written_bytes=len(data))
    db.add(artifact_file)
    db.flush()
    artifact = Artifact(file_id=artifact_file.id, offset=0, size_bytes=len(data), content_hash=content_hash)
    db.add(artifact)
    db.flush()
    return artifact


def _historical_source_refs(artifact: Artifact) -> dict[str, object]:
    return {
        "source_capture": source_capture_artifact_ref(
            artifact_id=int(artifact.id),
            capture_kind="get",
            content_type="text/html",
        ).to_json()
    }


def _add_accepted_trial(db, package: SiteAiPackage) -> SiteAiTrialRun:
    trial = SiteAiTrialRun(
        site_package_id=package.id,
        apex_domain_id=package.apex_domain_id,
        script_id=package.script_id,
        staging_run_id=package.staging_run_id or "",
        status="candidate",
        acceptance_status="accepted",
        acceptance_reason="required_consecutive_successes_satisfied",
        consecutive_successes=10,
        executed_url_count=10,
        successful_url_count=10,
    )
    db.add(trial)
    db.flush()
    return trial


def _bind_historical_lineage(
    db,
    *,
    apex: ApexDomain,
    old_package: SiteAiPackage,
    old_scripts: list[CrawlerScript],
    candidate: SiteAiPackage,
    new_script: CrawlerScript,
    supersedes: int | None = None,
) -> None:
    target_id = int(old_package.script_id)
    production_dir = site_package_dir(target_id)
    production_dir.mkdir(parents=True, exist_ok=True)
    old_crawlers = []
    for index, script in enumerate(old_scripts):
        stem = str(9 - index)
        script_name = f"{stem}.py"
        codec_name = f"{stem}.codec.html"
        (production_dir / script_name).write_text("# deployed\n", encoding="utf-8")
        (production_dir / codec_name).write_text(
            to_codec_html(_template()),
            encoding="utf-8",
        )
        script.script_path = str(production_dir / script_name)
        script.status = ScriptStatus.ACTIVE
        script.is_active = True
        old_crawlers.append(
            {"script_id": script.id, "script": script_name, "codec": codec_name}
        )
    (production_dir / "router.py").write_text(
        "def route_url(url):\n    return '9.py'\n",
        encoding="utf-8",
    )
    old_manifest = SiteAiPackageManifest(
        apex_hostname=apex.apex_hostname,
        apex_domain_id=apex.id,
        script_id=target_id,
        crawlers=old_crawlers,
    ).model_dump(mode="json", exclude_none=True)
    (production_dir / "manifest.json").write_text(
        json.dumps(old_manifest),
        encoding="utf-8",
    )
    old_package.package_path = str(production_dir)
    old_package.status = "approved"
    old_package.manifest_json = old_manifest
    apex.route_script_id = target_id

    candidate_dir = Path(candidate.package_path)
    candidate_dir.mkdir(parents=True, exist_ok=True)
    (candidate_dir / "0.py").write_text("# candidate\n", encoding="utf-8")
    if not (candidate_dir / "0.codec.html").is_file():
        (candidate_dir / "0.codec.html").write_text(
            to_codec_html(_template()),
            encoding="utf-8",
        )
    if not (candidate_dir / "router.py").is_file():
        (candidate_dir / "router.py").write_text(
            "def route_url(url):\n    return '0.py'\n",
            encoding="utf-8",
        )
    new_script.script_path = str(candidate_dir / "0.py")
    candidate.script_id = target_id
    candidate_manifest = SiteAiPackageManifest(
        apex_hostname=apex.apex_hostname,
        apex_domain_id=apex.id,
        script_id=target_id,
        crawlers=[
            {
                "script_id": new_script.id,
                "script": "0.py",
                "codec": "0.codec.html",
                **({"supersedes": supersedes} if supersedes is not None else {}),
            }
        ],
    ).model_dump(mode="json", exclude_none=True)
    (candidate_dir / "manifest.json").write_text(
        json.dumps(candidate_manifest),
        encoding="utf-8",
    )
    candidate.manifest_json = candidate_manifest
    db.flush()


def _add_html_capture_for_apex(
    db,
    apex: ApexDomain,
    html: str,
    *,
    url: str,
    content_hash: str,
) -> Artifact:
    artifact = _add_artifact(db, html, content_hash=content_hash)
    proof_payloads = db.get_bind().get_execution_options().get(
        "g3_artifact_payloads"
    )
    if isinstance(proof_payloads, dict):
        proof_payloads[artifact.storage_path] = html.encode("utf-8")
    full_domain = (
        db.query(FullDomain)
        .filter(FullDomain.apex_domain_id == apex.id, FullDomain.subdomain.is_(None))
        .one_or_none()
    )
    if full_domain is None:
        full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
        db.add(full_domain)
        db.flush()
    after_scheme = url.split("://", 1)[-1]
    path = "/" + after_scheme.split("/", 1)[1] if "/" in after_scheme else "/"
    url_row = GetUrl(
        full_domain_id=full_domain.id,
        scheme_code=2,
        path=path,
        original_url=url,
    )
    db.add(url_row)
    db.flush()
    captured_at = datetime.now(UTC)
    capture = GetCapture(
        url_id=url_row.id,
        script_id=0,
        artifact_id=artifact.id,
        status=CaptureStatus.COMPLETED,
        http_status=200,
        final_url=url,
        started_at=captured_at,
        finished_at=captured_at,
    )
    db.add(capture)
    db.flush()
    capture_persistence_identity(
        db,
        capture_kind="get",
        capture_id=int(capture.id),
    )
    return artifact


def _artifact_storage_factory(payloads: dict[str, bytes]):
    class Storage:
        def get_bytes(self, key):
            return payloads[key]

    return lambda: Storage()


def _patch_artifact_storage(monkeypatch, payloads: dict[str, bytes]) -> None:
    class Storage:
        def get_bytes(self, key):
            return payloads[key]

    monkeypatch.setattr("webarchiver.site_ai.historical_acceptance.build_artifact_storage", lambda: Storage())


def _create_site_ai_package(
    db,
    tmp_path: Path,
    *,
    plans: list[dict[str, object]] | None = None,
) -> tuple[SiteAiPackage, CrawlerScript, Path, Path]:
    _init_git_repo(tmp_path)
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    db.add(apex)
    db.flush()
    package_dir = tmp_path / "site_packages" / str(apex.id)
    package_dir.mkdir(parents=True)
    (package_dir / "contracts").mkdir()
    router_path = package_dir / "router.py"
    crawler_path = package_dir / "0.py"
    router_path.write_text(
        "from pathlib import Path\n\n"
        "def route_url(url: str) -> str:\n"
        "    return str(Path(__file__).resolve().parent / '0.py')\n",
        encoding="utf-8",
    )
    crawler_path.write_text(_site_script_source(), encoding="utf-8")
    manifest = SiteAiPackageManifest(
        apex_hostname="example.com",
        apex_domain_id=apex.id,
        script_id=None,
        package_version="test-v1",
    )
    (package_dir / "manifest.json").write_text(json.dumps(manifest.model_dump(mode="json"), sort_keys=True), encoding="utf-8")
    (package_dir / "0.codec.html").write_text(to_codec_html(_template()), encoding="utf-8")
    script = CrawlerScript(script_path=str(crawler_path), status=ScriptStatus.TRIAL, is_active=False)
    db.add(script)
    db.flush()
    if plans:
        (package_dir / "plans.py").write_text(
            "def incremental(ctx):\n    return None\n\n\ndef full(ctx):\n    return None\n",
            encoding="utf-8",
        )
        db.add(CrawlerScript(script_path=str(package_dir / "plans.py"), status=ScriptStatus.TRIAL, is_active=False))
        db.flush()
    manifest = SiteAiPackageManifest(
        apex_hostname="example.com",
        apex_domain_id=apex.id,
        script_id=script.id,
        package_version="test-v1",
        crawlers=[{"script_id": script.id, "script": "0.py", "codec": "0.codec.html"}],
        plans=plans or [],
    )
    (package_dir / "manifest.json").write_text(
        json.dumps(manifest.model_dump(mode="json"), sort_keys=True),
        encoding="utf-8",
    )
    package = SiteAiPackage(
        apex_domain_id=apex.id,
        script_id=script.id,
        apex_hostname="example.com",
        package_path=str(package_dir),
        package_version="test-v1",
        status="staging",
        staging_run_id="staging-test",
        manifest_json=manifest.model_dump(mode="json"),
        contract_json=_template_meta(),
        change_plan_json={"decision": "generate", "reason": "test"},
    )
    db.add(package)
    db.flush()
    db.add(
        SiteAiTrialRun(
            site_package_id=package.id,
            apex_domain_id=apex.id,
            script_id=script.id,
            staging_run_id=package.staging_run_id,
        )
    )
    db.commit()
    return package, script, router_path, crawler_path


def _durable_site_ai_counts(db) -> tuple[int, int, int, int]:
    return (
        db.query(Artifact).count(),
        db.query(GetCapture).count(),
        db.query(PostCapture).count(),
        db.query(SiteAiRecordView).count(),
    )


@contextmanager
def _physical_root_commits(db):
    engine = db.get_bind()
    commits: list[str] = []

    def count_commit(_connection) -> None:
        commits.append("commit")

    event.listen(engine, "commit", count_commit)
    try:
        yield commits
    finally:
        event.remove(engine, "commit", count_commit)


def _generated_spec_payload(*, decision: str = "generate") -> dict[str, object]:
    return {
        "site_profile": {
            "site_name": "Example",
            "domains": ["example.com"],
            "site_type": "article_site",
            "confidence": 0.9,
        },
        "route_spec": {
            "routes": [
                {
                    "name": "article",
                    "url_patterns": ["*"],
                    "page_type": "article",
                    "extraction_target": "article",
                    "extractor": "0.py",
                }
            ]
        },
        "extraction_spec": {
            "record_type": "article",
            "fields": [
                {"name": "source_url", "field_type": "url", "required": True, "description": "Source URL"},
                {"name": "title", "field_type": "string", "required": True, "description": "Title"},
                {"name": "body", "field_type": "text", "required": True, "description": "Body"},
            ],
            "key_fields": ["source_url"],
        },
        "save_policy": {
            "useful_information": ["title", "full body text"],
            "template_noise": ["navigation"],
            "evidence_requirements": ["article body selector"],
            "raw_capture_policy": "structured_only",
        },
        "change_plan": {
            "decision": decision,
            "reason": "LLM-authored site AI package change plan.",
            "change_type": "script_fix" if decision == "rewrite" else "initial_site_package",
            "data_policy": {
                "store_record_view": True,
                "store_body": True,
                "store_artifacts": [],
                "use_global_url_table": True,
                "use_global_capture_artifact_path": False,
                "use_custom_tables": False,
                "custom_tables": [],
                "url_storage_strategy": "llm_decides",
            },
            "migration_policy": {"production_data_action": "none", "recrawl_needed": decision == "rewrite"},
            "assert_policy": {"new_asserts": ["route", "record", "render"], "failure_freeze_scope": "apex"},
            "render_impact": "Render record_view through the routed numbered script.",
            "rollback_plan": "Reject candidate or route back to the previous numbered script.",
        },
    }


def _init_git_repo(root: Path) -> None:
    if (root / ".git").exists():
        return
    _git(root, "init")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test User")


def _git(root: Path, *args: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True)


def _template() -> Template:
    return Template(
        page_type="article",
        url_patterns=("*",),
        meta={
            "apex_hostname": "example.com",
            "record_schema": {"record_type": "article", "required_fields": ["source_url", "title", "body"], "key_fields": ["source_url"]},
            "semantic_policy": {"useful_data": ["full body text"]},
            "runtime_asserts": {"body_not_empty": True, "body_min_chars": 5, "title_min_chars": 3, "render_must_include": ["title", "body"]},
        },
        parts=[
            "<main><article><h1 class=\"title\">",
            Hole(field="title"),
            "</h1><div class=\"body\">",
            Hole(field="body", content_kind="rich_html"),
            "</div></article></main>",
        ],
    )


def _template_meta():
    return _template().meta


def _matching_codec_html(url: str) -> str:
    return (
        '<main><article><h1 class="title">Title</h1><div class="body">'
        f"Body text for {url}"
        "</div></article></main>"
    )


def _service_for_package(
    crawler_path: Path,
    *,
    db=None,
    fail: bool = False,
    relative_route: bool = False,
    production_review_runner=None,
) -> ScriptExecutionService:
    payloads: dict[str, bytes] = {}

    def load_module(path: str):
        if path.endswith("router.py"):
            routed = "0.py" if relative_route else str(Path(path).with_name("0.py"))
            return SimpleNamespace(route_url=lambda _url: routed)

        def capture_url(*, script_id: int, url: str):
            body = f"Body text for {url}"
            record = {"source_url": url, "title": "Title", "body": body, "_field_sources": {"title": "h1", "body": "article"}}
            html = _matching_codec_html(url)
            if fail:
                record["body"] = "bad"
                html = "<main><nav><p>bad</p></nav></main>"
            execution_db = current_runtime().db
            apex = execution_db.query(ApexDomain).filter(
                ApexDomain.apex_hostname == "example.com"
            ).one()
            artifact = _add_html_capture_for_apex(
                execution_db,
                apex,
                html,
                url=url,
                content_hash=_content_hash("service", url, len(payloads)),
            )
            payloads[artifact.storage_path] = html.encode("utf-8")
            capture_id = execution_db.query(GetCapture).filter(
                GetCapture.artifact_id == artifact.id
            ).one().id
            runtime = current_runtime()
            recorded = RecordedCapture(
                kind="get",
                id=capture_id,
                persistence_receipt=PLATFORM_STORE_RECEIPT,
            )
            runtime.record_platform_store(recorded)
            runtime.write_capture_record(recorded, record)
            return {"authored_return_is_ignored": True}

        return SimpleNamespace(capture_url=capture_url, __file__=str(crawler_path))

    return ScriptExecutionService(
        load_script_module_fn=load_module,
        production_review_runner=(
            production_review_runner
            if production_review_runner is not None
            else (lambda **_kwargs: {"decision": "continue"})
        ),
        artifact_storage_factory=_artifact_storage_factory(payloads),
    )


def _content_hash(*parts: object) -> str:
    return hashlib.md5("|".join(str(part) for part in parts).encode("utf-8")).hexdigest()


def _site_script_source() -> str:
    return (
        "from __future__ import annotations\n\n"
        "from pathlib import Path as _Path\n\n"
        "from scripts.system.site_script_base import SiteScript\n\n\n"
        "class TestSiteScript(SiteScript):\n"
        "    package_dir = str(_Path(__file__).resolve().parent)\n"
        "    script_provenance_path = str(_Path(__file__).resolve())\n\n\n"
        "_SCRIPT = TestSiteScript()\n"
        "render_url = _SCRIPT.render_url\n"
        "get_record_by_url = _SCRIPT.get_record_by_url\n"
    )
