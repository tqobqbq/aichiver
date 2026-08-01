from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from scripts.system.baseline_script_base import BaselineCrawlerScript
from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.capture.base import CaptureResult
from webarchiver.capture.persistence import capture_is_persisted
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    GetCapture,
    GetUrl,
    SiteAiPackage,
    SiteAiRecordView,
)
from webarchiver.db.session import Base
from webarchiver.script_runtime.binding import current_runtime
from webarchiver.script_runtime.context import ScriptContext
from webarchiver.site_ai.agent_lease import ControlEnvelope, FinishArtifacts, FolderRequest
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.agent_supervisor import AgentTurnResult, ResolvedTarget, SiteAiAgentSupervisor
from webarchiver.site_ai.package_governance import approve_candidate_package
from webarchiver.site_ai.policy import ApexGenerationSignal
from webarchiver.site_ai.records import PRODUCTION_STAGE, STAGING_STAGE
from webarchiver.site_ai.review_governance import record_human_instruction
from webarchiver.site_ai.script_generation import register_generated_script
from webarchiver.site_ai.service import SiteAiCrawlerGenerationService
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template
from webarchiver.storage.local_backend import LocalArtifactStorage


pytestmark = pytest.mark.integration


def test_site_ai_agent_dry_run_materialize_trial_approve_and_rewrite(tmp_path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    script_root = tmp_path / "scripts"
    run_root = tmp_path / "runs"
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(repo))
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_RUN_ROOT", str(run_root))
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: script_root)
    monkeypatch.setattr("webarchiver.site_ai.review_assets.get_script_root", lambda: script_root)

    db, engine = _db()
    try:
        artifact_storage = LocalArtifactStorage(
            str(tmp_path / "artifacts"),
            packfile_max_bytes=1024 * 1024,
        )
        monkeypatch.setattr(
            "webarchiver.storage.shared.build_artifact_storage",
            lambda: artifact_storage,
        )
        monkeypatch.setattr(
            "webarchiver.storage.factory.build_artifact_storage",
            lambda: artifact_storage,
        )
        apex = ApexDomain(apex_hostname="example.com", status="active", success_count=20, route_script_id=0)
        db.add(apex)
        db.flush()
        sample_html = _matching_codec_html("https://example.com/sample")
        _add_html_capture_for_apex(
            db,
            apex,
            sample_html,
            url="https://example.com/sample",
        )
        generation_service = SiteAiCrawlerGenerationService(
            now_fn=lambda: datetime(2026, 1, 1, tzinfo=UTC),
            agent_generation_fn=_agent_fn(db, repo=repo),
            storage_factory=lambda: artifact_storage,
        )

        generated = generation_service.generate_for_apex(db, apex, _manual_signal(apex))
        assert generated["status"] == "staging", generated
        package = db.query(SiteAiPackage).filter(SiteAiPackage.id == generated["site_package_id"]).one()
        execution = _execution_service(
            Path(generated["script_path"]),
            artifact_storage=artifact_storage,
        )

        for index in range(10):
            url = f"https://example.com/trial-{index}"
            execution.execute_url(db, url)
            _assert_complete_capture_bundle(db, url=url, storage=artifact_storage)
        db.refresh(package)
        assert package.status == "candidate"
        assert db.query(SiteAiRecordView).filter(SiteAiRecordView.stage == STAGING_STAGE).count() == 10

        approve_candidate_package(db, package_id=package.id, review_note="dry-run approved", require_git_commit=False)
        db.refresh(package)
        db.refresh(apex)
        assert package.status == "approved"
        assert apex.route_script_id == package.script_id
        assert db.query(SiteAiRecordView).filter(SiteAiRecordView.stage == PRODUCTION_STAGE).count() == 10

        record_human_instruction(db, package_id=package.id, instruction="rewrite body selector", reviewer="smoke")
        db.refresh(package)
        assert package.status == "frozen"
        assert package.failure_summary_json["raw_html_included"] is False

        rewrite_html = _matching_codec_html("https://example.com/rewrite-sample")
        _add_html_capture_for_apex(
            db,
            apex,
            rewrite_html,
            url="https://example.com/rewrite-sample",
        )
        rewritten = generation_service.rewrite_frozen_package(db, package_id=package.id, instruction="fix body selector")
        new_package = db.query(SiteAiPackage).filter(SiteAiPackage.id == rewritten["site_package_id"]).one()
        db.refresh(package)
        db.refresh(apex)

        assert rewritten["status"] == "staging"
        assert package.status == "refused"
        assert package.failure_summary_json is None
        assert new_package.status == "staging"
        assert apex.status == "active"
    finally:
        db.close()
        engine.dispose()


def _agent_fn(db, *, repo: Path):
    counter = {"value": 0}

    def run_agent(*_args, **kwargs):
        counter["value"] += 1
        is_rewrite = counter["value"] > 1
        target_script_id = (
            int(kwargs["apex"].route_script_id) if is_rewrite else None
        )
        draft = _finished_agent_draft(
            db,
            repo=repo,
            run_root=kwargs["run_root"],
            run_id=kwargs["run_id"],
            script_number=counter["value"] - 1,
            target_script_id=target_script_id,
        )
        return {
            "status": "agent_authored",
            "script_id": draft.script_id,
            **(
                {"target_script_id": target_script_id}
                if target_script_id is not None
                else {}
            ),
            "script_path": str(draft.script_path),
            "authored": {
                "scripts": [str(draft.script_path)],
                "codecs": [str(draft.codec_path)],
                "router": str(draft.router_path),
                "supersedes": {},
                "active_crawl": {
                    "worthwhile": False,
                    "reason": "no evidence-backed periodic discovery value",
                },
            },
            "lease": {"folder_key": "new", "draft_root": str(draft.draft_root)},
            "generated_spec": {
                "change_plan": {
                    "decision": "rewrite" if is_rewrite else "generate"
                }
            },
        }

    return run_agent


def _finished_agent_draft(
    db,
    *,
    repo: Path,
    run_root: str | Path,
    run_id: str,
    script_number: int,
    target_script_id: int | None,
):
    script_name = f"{script_number}.py"
    codec_name = f"{script_number}.codec.html"
    agent = _FakeAgent(script_name=script_name, codec_name=codec_name)
    supervisor = SiteAiAgentSupervisor(
        run=AgentRun(run_root, run_id, repo_root=repo),
        repo_root=repo,
        apex_domain_id=1,
        apex_hostname="example.com",
        agent_turn=agent,
        validate_target=lambda _request: ResolvedTarget(
            folder_key="new",
            source_dir=None,
            target_script_id=target_script_id,
        ),
    )
    lease = supervisor.grant(
        FolderRequest(choice="new", new_folder_name="example_com")
    )
    draft = Path(lease.draft_root)
    script_path = draft / script_name
    codec_path = draft / codec_name
    router_path = draft / "router.py"
    _write_package_files(script_path=script_path, codec_path=codec_path, router_path=router_path)
    envelope = supervisor.build(prompt="build")
    assert envelope.action == "finish"
    supervisor.finish()
    supervisor.approve()
    registered = register_generated_script(db, str(script_path))
    return SimpleNamespace(
        draft_root=draft,
        script_id=registered.id,
        script_path=script_path,
        codec_path=codec_path,
        router_path=router_path,
    )


class _FakeAgent:
    def __init__(self, *, script_name: str, codec_name: str) -> None:
        self._script_name = script_name
        self._codec_name = codec_name

    def __call__(self, **_kwargs) -> AgentTurnResult:
        envelope = ControlEnvelope(
            action="finish",
            reason="authored",
            artifacts=FinishArtifacts(
                scripts=[self._script_name],
                codecs=[self._codec_name],
                router="router.py",
                active_crawl={
                    "worthwhile": False,
                    "reason": "no evidence-backed periodic discovery value",
                },
                live_checks=[{
                    "url": "https://example.com/",
                    "page_type": "page",
                    "crawler": self._script_name,
                    "source_capture_ids": [1],
                    "record_types": ["page"],
                    "required_fields": ["source_url", "title"],
                    "min_records": 1,
                }],
                knowledge={"no_candidate_reason": "test fixture produced no reusable cross-site lesson"},
            ),
        )
        return AgentTurnResult(envelope=envelope, session_id="dry-run")


def _write_package_files(*, script_path: Path, codec_path: Path, router_path: Path) -> None:
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        (
            "def capture_url(*, script_id, url):\n"
            "    return {'capture_kind': 'get', 'capture_id': 1, 'record_view': {\n"
            "        'source_url': url, 'title': 'Title', 'body': 'Body text for ' + url,\n"
            "        '_field_sources': {'title': 'h1', 'body': 'article'},\n"
            "    }, '_site_ai_assert_html': '<main><article><h1 class=\"title\">Title</h1><div class=\"body\">Body text for ' + url + '</div></article></main>'}\n"
            "\n"
            "def render_url(url, record_view=None, **kwargs):\n"
            "    record = record_view or {'title': 'Title', 'body': 'Body text for ' + url}\n"
            "    html = '<main><article><h1 class=\"title\">' + record['title'] + '</h1><div class=\"body\">' + record['body'] + '</div></article></main>'\n"
            "    return {'html': html, 'record_keys': [url], 'record_type': 'article'}\n"
        ),
        encoding="utf-8",
    )
    router_path.write_text(
        f"def route_url(url):\n    return {script_path.name!r}\n",
        encoding="utf-8",
    )
    codec_path.write_text(to_codec_html(_template()), encoding="utf-8")


def _execution_service(
    crawler_path: Path,
    *,
    artifact_storage: LocalArtifactStorage,
) -> ScriptExecutionService:
    capture_pipeline = BaselineCrawlerScript()
    capture_pipeline.codec_records = True

    def load_module(path: str):
        if path.endswith("router.py"):
            return SimpleNamespace(route_url=lambda _url: "0.py")

        def capture_url(*, script_id: int, url: str):
            html = _matching_codec_html(url)
            capture_pipeline.store_capture(
                ScriptContext(db=current_runtime().db, script_id=script_id),
                url,
                CaptureResult(
                    request_url=url,
                    final_url=url,
                    status_code=200,
                    content_type="text/html; charset=utf-8",
                    html=html,
                    raw_bytes=html.encode("utf-8"),
                ),
            )
            return {"authored_return_is_ignored": True}

        return SimpleNamespace(capture_url=capture_url, __file__=str(crawler_path))

    return ScriptExecutionService(
        load_script_module_fn=load_module,
        artifact_storage_factory=lambda: artifact_storage,
    )


def _db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)(), engine


def _add_html_capture_for_apex(
    db,
    apex: ApexDomain,
    html: str,
    *,
    url: str,
) -> Artifact:
    assert apex.apex_hostname == "example.com"
    recorded = BaselineCrawlerScript().store_capture(
        ScriptContext(db=db, script_id=0),
        url,
        CaptureResult(
            request_url=url,
            final_url=url,
            status_code=200,
            content_type="text/html; charset=utf-8",
            html=html,
            raw_bytes=html.encode("utf-8"),
        ),
    )
    capture = db.get(GetCapture, recorded.id)
    assert capture is not None and capture.artifact_id is not None
    artifact = db.get(Artifact, capture.artifact_id)
    assert artifact is not None
    return artifact


def _assert_complete_capture_bundle(
    db,
    *,
    url: str,
    storage: LocalArtifactStorage,
) -> None:
    url_row = db.query(GetUrl).filter(GetUrl.original_url == url).one()
    assert url_row.last_capture_id is not None
    assert url_row.last_attempted_at is not None
    assert url_row.last_success_at is not None
    assert url_row.last_http_status == 200
    assert url_row.last_error_kind is None
    assert url_row.consecutive_failures == 0

    capture = db.get(GetCapture, url_row.last_capture_id)
    assert capture is not None
    assert capture.url_id == url_row.id
    assert capture.final_url == url
    assert capture.http_status == 200
    assert capture.artifact_id is not None

    artifact = db.get(Artifact, capture.artifact_id)
    assert artifact is not None
    assert storage.get_bytes(artifact.storage_path) == _matching_codec_html(url).encode("utf-8")
    assert capture_is_persisted(
        db,
        capture_kind="get",
        capture_id=int(capture.id),
        expected_url_id=int(url_row.id),
    )


def _manual_signal(apex: ApexDomain) -> ApexGenerationSignal:
    return ApexGenerationSignal(True, "manual_request", "manual_request", apex.success_count, 0, 200, 0, 100, 0)


def _template() -> Template:
    return Template(
        page_type="article",
        url_patterns=("*",),
        meta={
            "apex_hostname": "example.com",
            "record_schema": {"record_type": "article", "required_fields": ["source_url", "title", "body"], "key_fields": ["source_url"]},
            "semantic_policy": {"useful_data": ["full body text"]},
            "change_plan": {"decision": "generate", "reason": "dry-run"},
            "runtime_asserts": {"body_not_empty": True, "body_min_chars": 5, "title_min_chars": 3, "render_must_include": ["title", "body"]},
        },
        parts=[
            '<main><article><h1 class="title">',
            Hole(field="title"),
            '</h1><div class="body">',
            Hole(field="body", content_kind="rich_html"),
            "</div></article></main>",
        ],
    )


def _matching_codec_html(url: str) -> str:
    return f'<main><article><h1 class="title">Title</h1><div class="body">Body text for {url}</div></article></main>'


def _init_git_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(root), "init"], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.com"], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Test User"], check=True, capture_output=True, text=True)
