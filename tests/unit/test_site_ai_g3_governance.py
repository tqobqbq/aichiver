from __future__ import annotations

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.script_execution import ScriptExecutionService, TrialBlockedResult, TrialExecutionError
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage, SiteAiRecordView, SiteAiTrialRun
from webarchiver.db.session import Base
from webarchiver.site_ai.policy import ApexGenerationSignal
from webarchiver.site_ai.service import SiteAiCrawlerGenerationService
from webarchiver.site_ai.contracts import (
    RecordAsserts,
    RecordSchemaContract,
    SemanticPolicyContract,
    SiteAiPackageManifest,
)
from webarchiver.site_ai.governance import (
    PRODUCTION_FINALIZE_THRESHOLD,
    approve_candidate_package,
    record_human_instruction,
    record_production_review_decision,
    reject_candidate_package,
)
from webarchiver.site_ai.records import PRODUCTION_STAGE, STAGING_STAGE
from webarchiver.site_ai.production_review import run_due_production_review
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError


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
    """Fake run_agent_generation: the agent authors 0.py + router.py + template.json into its draft."""
    draft = Path(draft_root)
    draft.mkdir(parents=True, exist_ok=True)

    def fn(*args, **kwargs):
        if result.get("status") == "refused":
            return {"status": "refused", "generated_spec": result.get("generated_spec"), "refusal": result.get("refusal")}
        src = Path(str(result["script_path"]))
        zero = draft / "0.py"
        zero.write_text(src.read_text(encoding="utf-8") if src.exists() else "def capture_url(**kwargs):\n    return {'capture_kind':'get','capture_id':1}\n", encoding="utf-8")
        (draft / "router.py").write_text(
            "from pathlib import Path\n\ndef route_url(url):\n    return str(Path(__file__).resolve().parent / '0.py')\n", encoding="utf-8")
        (draft / "template.json").write_text(json.dumps(_template_dict()), encoding="utf-8")
        return {
            "status": "agent_authored",
            "script_id": result["script_id"],
            "script_path": str(zero),
            "authored": {"scripts": [str(zero)], "router": str(draft / "router.py"), "template": str(draft / "template.json")},
            "lease": {"folder_key": "new", "draft_root": str(draft)},
        }

    return fn


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, future=True)
    session = Session()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture(autouse=True)
def isolated_site_package_root(monkeypatch, tmp_path) -> None:
    scripts_root = tmp_path / "scripts_root"
    monkeypatch.setattr("webarchiver.site_ai.site_packages.get_script_root", lambda: scripts_root)
    monkeypatch.setattr("webarchiver.site_ai.review_assets.get_script_root", lambda: scripts_root)


def test_staging_package_runs_naturally_and_stores_record_view(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path)

    result = service.execute_url(db, "https://example.com/a")

    row = db.query(SiteAiRecordView).one()
    assert result.is_trial is True
    assert result.result["site_ai"]["stage"] == STAGING_STAGE
    assert row.stage == STAGING_STAGE
    assert row.record_json["body"] == "Body text for https://example.com/a"
    assert db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one().route_script_id == 0


def test_generation_materializes_staging_package_without_production_route(db, tmp_path, monkeypatch) -> None:
    source = tmp_path / "generated.py"
    source.write_text("def capture_url(**kwargs):\n    return {'capture_kind': 'get', 'capture_id': 1}\n", encoding="utf-8")
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    script = CrawlerScript(script_path=str(source), status=ScriptStatus.TRIAL, is_active=False)
    db.add_all([apex, script])
    db.commit()

    workflow = SimpleNamespace(
        create_and_optionally_trial=lambda *args, **kwargs: {
            "script_id": script.id,
            "script_path": str(source),
            "acceptance": {"status": "accepted"},
            "generated_spec": _generated_spec_payload(),
        }
    )
    monkeypatch.setattr("webarchiver.site_ai.site_packages.get_script_root", lambda: tmp_path / "scripts_root")
    service = SiteAiCrawlerGenerationService(agent_generation_fn=_agent_fn(workflow.create_and_optionally_trial(), tmp_path / "draft"))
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
    assert trial.site_package_id == package.id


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
    monkeypatch.setattr("webarchiver.site_ai.site_packages.get_script_root", lambda: tmp_path / "scripts_root")
    monkeypatch.setattr("webarchiver.site_ai.review_assets.get_script_root", lambda: tmp_path / "scripts_root")
    service = SiteAiCrawlerGenerationService(agent_generation_fn=_agent_fn(workflow.create_and_optionally_trial(), tmp_path / "draft"))
    signal = _generation_signal()

    result = service.generate_for_apex(db, apex, signal)

    package = db.query(SiteAiPackage).one()
    assert result["status"] == "refused"
    assert package.status == "refused"
    assert package.script_id is None
    assert package.change_plan_json["decision"] == "refuse_generation"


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
    service = _service_for_package(crawler_path)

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
    service = _service_for_package(crawler_path)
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


def test_render_dispatcher_routes_approved_apex_to_package_render(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path)
    for index in range(10):
        service.execute_url(db, f"https://example.com/a-{index}")
    approve_candidate_package(db, package_id=package.id)

    via_render = service.render(db, url="https://example.com/a-0")
    via_site_ai = service.render_site_ai_url(db, url="https://example.com/a-0")

    assert via_render.html == via_site_ai.html
    assert "Body text for https://example.com/a-0" in via_render.html


def test_production_execution_marks_finalize_review_at_threshold(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path)
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)

    for index in range(PRODUCTION_FINALIZE_THRESHOLD):
        service.execute_url(db, f"https://example.com/production-{index}")

    db.refresh(package)
    assert package.production_success_count == PRODUCTION_FINALIZE_THRESHOLD
    assert package.review_checkpoint_json["action"] == "llm_review_due"
    assert package.review_checkpoint_json["threshold"] == PRODUCTION_FINALIZE_THRESHOLD


def test_human_finalize_decision_is_terminal(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _service_for_package(crawler_path)
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)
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
    service = _service_for_package(crawler_path)
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)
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
    service = _service_for_package(crawler_path)
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)
    for index in range(PRODUCTION_FINALIZE_THRESHOLD):
        service.execute_url(db, f"https://example.com/production-{index}")

    with pytest.raises(ValueError, match="completed LLM production review"):
        record_production_review_decision(db, package_id=package.id, decision="finalize", reviewer="human")


def test_human_instruction_freezes_package_and_records_review_history(db, tmp_path) -> None:
    package, _script, _router_path, _crawler_path = _create_site_ai_package(db, tmp_path)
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

    db.refresh(package)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    history = Path(package.package_path, "reviews", "review_history.jsonl").read_text(encoding="utf-8")
    assert package.status == "frozen"
    assert apex.status == "paused"
    assert package.failure_summary_json["instruction"] == "Do not save recommendations"
    assert "human_instruction" in history
    assert db.query(SiteAiRecordView).filter(SiteAiRecordView.is_deleted.is_(False)).count() == 0


def test_rewrite_frozen_package_materializes_new_staging_candidate(db, tmp_path, monkeypatch) -> None:
    package, _script, _router_path, _crawler_path = _create_site_ai_package(db, tmp_path)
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
        "generated_spec": _generated_spec_payload(decision="rewrite"),
    }
    monkeypatch.setattr("webarchiver.site_ai.site_packages.get_script_root", lambda: tmp_path / "scripts_root")
    service = SiteAiCrawlerGenerationService(agent_generation_fn=_agent_fn(workflow.create_and_optionally_trial(), tmp_path / "draft"))

    result = service.rewrite_frozen_package(db, package_id=package.id, instruction="skip recommendations")

    db.refresh(package)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    new_package = db.query(SiteAiPackage).filter(SiteAiPackage.id == result["site_package_id"]).one()
    assert result["status"] == "staging"
    assert package.status == "refused"
    assert new_package.status == "staging"
    assert apex.status == "active"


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
    service = _service_for_package(crawler_path, fail=True)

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

    service = ScriptExecutionService(load_script_module_fn=load_module, production_review_runner=lambda _db, _package: None)

    with pytest.raises(TrialExecutionError) as exc:
        service.execute_url(db, "https://example.com/other")

    assert exc.value.error_kind == "unknown_route"


def test_trial_uses_routed_numbered_script_for_render_assert(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    crawler_path.write_text(
        "def render_url(url, *, db=None, stage='production'):\n"
        "    return {'html': '<main>empty package render</main>', 'record_keys': []}\n"
        "def get_record_by_url(url, *, db=None, stage='production'):\n    return []\n",
        encoding="utf-8",
    )
    service = _service_for_package(crawler_path)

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
    service = _service_for_package(crawler_path)
    for index in range(10):
        service.execute_url(db, f"https://example.com/staging-{index}")
    approve_candidate_package(db, package_id=package.id)

    with pytest.raises(SiteAiAssertionError) as exc:
        service.execute_url(db, "https://example.com/production")

    db.refresh(package)
    apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
    assert exc.value.failure_kind == "render_assert_fail"
    assert package.status == "frozen"
    assert apex.status == "paused"


def test_failure_evidence_is_temporary_and_cleared_after_rewrite(db, tmp_path, monkeypatch) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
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
            "generated_spec": _generated_spec_payload(decision="rewrite"),
        }
    )
    monkeypatch.setattr("webarchiver.site_ai.site_packages.get_script_root", lambda: tmp_path / "scripts_root")
    rewrite_service = SiteAiCrawlerGenerationService(agent_generation_fn=_agent_fn(workflow.create_and_optionally_trial(), tmp_path / "draft"))

    rewrite_service.rewrite_frozen_package(db, package_id=package.id, instruction="fix body selector")

    db.refresh(package)
    # 用完即删: once the rewrite has consumed the evidence it is deleted.
    assert package.status == "refused"
    assert package.failure_summary_json is None


def test_failure_evidence_cleared_when_frozen_package_rejected(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    failing_service = _service_for_package(crawler_path, fail=True)

    with pytest.raises(TrialExecutionError):
        failing_service.execute_url(db, "https://example.com/bad")

    db.refresh(package)
    assert package.failure_summary_json is not None

    reject_candidate_package(db, package_id=package.id, review_note="not worth a script")

    db.refresh(package)
    assert package.status == "refused"
    assert package.failure_summary_json is None


def _custom_table_service_for_package(crawler_path: Path) -> ScriptExecutionService:
    def load_module(path: str):
        if path.endswith("router.py"):
            return SimpleNamespace(route_url=lambda _url: str(crawler_path))

        def capture_url(*, script_id: int, url: str):
            return {
                "capture_kind": "get",
                "capture_id": 100,
                "_site_ai_storage_kind": "custom_table",
                "_site_ai_assert_html": "<main><article><h1>Title</h1></article></main>",
            }

        return SimpleNamespace(capture_url=capture_url, __file__=str(crawler_path))

    return ScriptExecutionService(load_script_module_fn=load_module, production_review_runner=lambda _db, _package: None)


def test_custom_table_storage_skips_record_view_and_still_trials(db, tmp_path) -> None:
    package, _script, _router_path, crawler_path = _create_site_ai_package(db, tmp_path)
    service = _custom_table_service_for_package(crawler_path)

    for index in range(10):
        service.execute_url(db, f"https://example.com/c-{index}")

    db.refresh(package)
    assert package.status == "candidate"
    # The script self-stored via its custom table, so no platform record_view rows exist.
    assert db.query(SiteAiRecordView).filter(SiteAiRecordView.is_deleted.is_(False)).count() == 0


def _create_site_ai_package(db, tmp_path: Path) -> tuple[SiteAiPackage, CrawlerScript, Path, Path]:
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
    (package_dir / "contracts" / "template.json").write_text(json.dumps(_template_dict(), sort_keys=True), encoding="utf-8")
    script = CrawlerScript(script_path=str(crawler_path), status=ScriptStatus.TRIAL, is_active=False)
    db.add(script)
    db.flush()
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


def _template_dict(*, page_required_selectors=None):
    return {
        "page_type": "article",
        "url_patterns": ["*"],
        "meta": {
            "apex_hostname": "example.com",
            "page_required_selectors": page_required_selectors if page_required_selectors is not None else ["main", "article"],
            "record_schema": {"record_type": "article", "required_fields": ["source_url", "title", "body"], "key_fields": ["source_url"]},
            "semantic_policy": {"useful_data": ["full body text"]},
            "record_asserts": {"body_not_empty": True, "body_min_chars": 5, "title_min_chars": 3, "render_must_include": ["title", "body"]},
        },
        "parts": [
            "<main><article><h1 class=\"title\">",
            {"hole": {"field": "title", "kind": "var", "content_kind": "atomic", "presence": 1.0,
                      "field_assert": {"required": True, "allowed_tags": ["h1"], "forbidden_ancestors": ["nav", "footer", "aside"]}}},
            "</h1><div class=\"body\">",
            {"hole": {"field": "body", "kind": "var", "content_kind": "rich_html", "presence": 1.0,
                      "field_assert": {"required": True, "allowed_ancestors": ["article"], "forbidden_ancestors": ["nav", "footer", "aside"], "min_text_length": 5}}},
            "</div></article></main>",
        ],
    }


def _template_meta(**kwargs):
    return _template_dict(**kwargs)["meta"]


def _service_for_package(crawler_path: Path, *, fail: bool = False) -> ScriptExecutionService:
    def load_module(path: str):
        if path.endswith("router.py"):
            return SimpleNamespace(route_url=lambda _url: str(Path(path).with_name("0.py")))

        def capture_url(*, script_id: int, url: str):
            body = f"Body text for {url}"
            record = {"source_url": url, "title": "Title", "body": body, "_field_sources": {"title": "h1", "body": "article"}}
            html = f"<main><article><h1>Title</h1><p>{body}</p></article></main>"
            if fail:
                record["body"] = "bad"
                html = "<main><nav><p>bad</p></nav></main>"
            return {"capture_kind": "get", "capture_id": 100, "record_view": record, "_site_ai_assert_html": html}

        return SimpleNamespace(capture_url=capture_url, __file__=str(crawler_path))

    return ScriptExecutionService(load_script_module_fn=load_module, production_review_runner=lambda _db, _package: None)


def _site_script_source() -> str:
    return (
        "from __future__ import annotations\n\n"
        "from pathlib import Path as _Path\n\n"
        "from scripts.system.site_script_base import SiteScript\n\n\n"
        "class TestSiteScript(SiteScript):\n"
        "    package_dir = str(_Path(__file__).resolve().parent)\n"
        "    script_provenance_path = str(_Path(__file__).resolve())\n\n"
        "    def capture_transport(self, url):\n"
        "        raise NotImplementedError\n\n\n"
        "_SCRIPT = TestSiteScript()\n"
        "render_url = _SCRIPT.render_url\n"
        "get_record_by_url = _SCRIPT.get_record_by_url\n"
    )
