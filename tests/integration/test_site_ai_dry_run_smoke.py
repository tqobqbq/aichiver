from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    CrawlerScript,
    FullDomain,
    GetCapture,
    SiteAiPackage,
    SiteAiRecordView,
    GetUrl,
)
from webarchiver.db.session import Base
from webarchiver.site_ai.agent_lease import ControlEnvelope, FinishArtifacts, FolderRequest
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.agent_supervisor import AgentTurnResult, ResolvedTarget, SiteAiAgentSupervisor
from webarchiver.site_ai.package_governance import approve_candidate_package
from webarchiver.site_ai.policy import ApexGenerationSignal
from webarchiver.site_ai.records import PRODUCTION_STAGE, STAGING_STAGE
from webarchiver.site_ai.review_governance import record_human_instruction
from webarchiver.site_ai.service import SiteAiCrawlerGenerationService
from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.model import Hole, Template


pytestmark = pytest.mark.integration


def test_site_ai_agent_dry_run_materialize_trial_approve_and_rewrite(tmp_path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    script_root = tmp_path / "scripts"
    run_root = tmp_path / "runs"
    review_root = tmp_path / "review-packages"
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_ROOT", str(repo))
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_RUN_ROOT", str(run_root))
    monkeypatch.setattr("webarchiver.site_ai.package_paths.get_script_root", lambda: script_root)
    monkeypatch.setattr("webarchiver.site_ai.review_assets.get_script_root", lambda: script_root)

    db, engine = _db()
    try:
        apex = ApexDomain(apex_hostname="example.com", status="active", success_count=20, route_script_id=0)
        db.add(apex)
        db.flush()
        sample_html = _matching_codec_html("https://example.com/sample")
        artifact = _add_html_capture_for_apex(db, apex, sample_html, url="https://example.com/sample", content_hash="sample")
        payloads = {artifact.storage_path: sample_html.encode("utf-8")}
        generation_service = SiteAiCrawlerGenerationService(
            now_fn=lambda: datetime(2026, 1, 1, tzinfo=UTC),
            agent_generation_fn=_agent_fn(db, repo=repo, script_root=script_root, review_root=review_root),
            storage_factory=_artifact_storage_factory(payloads),
        )

        generated = generation_service.generate_for_apex(db, apex, _manual_signal(apex))
        assert generated["status"] == "staging", generated
        package = db.query(SiteAiPackage).filter(SiteAiPackage.id == generated["site_package_id"]).one()
        execution = _execution_service(Path(generated["script_path"]), db=db, payloads=payloads)

        for index in range(10):
            execution.execute_url(db, f"https://example.com/trial-{index}")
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
        rewrite_artifact = _add_html_capture_for_apex(db, apex, rewrite_html, url="https://example.com/rewrite-sample", content_hash="rewrite")
        payloads[rewrite_artifact.storage_path] = rewrite_html.encode("utf-8")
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


def _agent_fn(db, *, repo: Path, script_root: Path, review_root: Path):
    counter = {"value": 0}

    def run_agent(*_args, **kwargs):
        counter["value"] += 1
        draft = _finished_agent_draft(
            db,
            repo=repo,
            script_root=script_root,
            run_root=kwargs["run_root"],
            run_id=kwargs["run_id"],
            generation_index=counter["value"],
        )
        return {
            "status": "agent_authored",
            "script_id": draft.script_id,
            "script_path": str(draft.script_path),
            "authored": {
                "scripts": [str(draft.script_path)],
                "codecs": [str(draft.codec_path)],
                "router": str(draft.router_path),
                "supersedes": {},
            },
            "lease": {"folder_key": "new", "draft_root": str(draft.draft_root)},
            "generated_spec": {"change_plan": {"decision": "rewrite" if counter["value"] > 1 else "generate"}},
        }

    return run_agent


def _finished_agent_draft(
    db,
    *,
    repo: Path,
    script_root: Path,
    run_root: str | Path,
    run_id: str,
    generation_index: int,
):
    agent = _FakeAgent()
    supervisor = SiteAiAgentSupervisor(
        run=AgentRun(run_root, run_id, repo_root=repo),
        repo_root=repo,
        apex_domain_id=1,
        apex_hostname="example.com",
        agent_turn=agent,
        validate_target=lambda _request: ResolvedTarget(folder_key="new", source_dir=None),
    )
    envelope = supervisor.select(prompt="select")
    lease = supervisor.grant(envelope)
    draft = Path(lease.draft_root)
    script_path = draft / "0.py"
    codec_path = draft / "0.codec.html"
    router_path = draft / "router.py"
    _write_package_files(script_path=script_path, codec_path=codec_path, router_path=router_path)
    supervisor.write(prompt="write")
    supervisor.finish()
    supervisor.approve()
    registered = _register_script(db, script_root=script_root, source=script_path, generation_index=generation_index)
    return SimpleNamespace(
        draft_root=draft,
        script_id=registered.id,
        script_path=script_path,
        codec_path=codec_path,
        router_path=router_path,
    )


class _FakeAgent:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, **_kwargs) -> AgentTurnResult:
        self.calls += 1
        if self.calls == 1:
            envelope = ControlEnvelope(
                phase="select",
                action="request_folder",
                reason="new package",
                folder=FolderRequest(choice="new", new_folder_name="example_com"),
            )
        else:
            envelope = ControlEnvelope(
                phase="write",
                action="finish",
                reason="authored",
                artifacts=FinishArtifacts(
                    scripts=["0.py"],
                    codecs=["0.codec.html"],
                    router="router.py",
                    live_checks=[{
                        "url": "https://example.com/",
                        "page_type": "page",
                        "crawler": "0.py",
                        "source_capture_ids": [1],
                        "record_types": ["page"],
                        "required_fields": ["source_url", "title"],
                        "min_records": 1,
                    }],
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
    router_path.write_text("def route_url(url):\n    return '0.py'\n", encoding="utf-8")
    codec_path.write_text(to_codec_html(_template()), encoding="utf-8")


def _execution_service(crawler_path: Path, *, db, payloads: dict[str, bytes]) -> ScriptExecutionService:
    def load_module(path: str):
        if path.endswith("router.py"):
            return SimpleNamespace(route_url=lambda _url: "0.py")

        def capture_url(*, script_id: int, url: str):
            html = _matching_codec_html(url)
            artifact = _add_html_capture_for_apex(db, _apex(db), html, url=url, content_hash=_hash(url))
            payloads[artifact.storage_path] = html.encode("utf-8")
            capture_id = db.query(GetCapture).filter(GetCapture.artifact_id == artifact.id).one().id
            return {
                "capture_kind": "get",
                "capture_id": capture_id,
                "record_view": {
                    "source_url": url,
                    "title": "Title",
                    "body": f"Body text for {url}",
                    "_field_sources": {"title": "h1", "body": "article"},
                },
                "_site_ai_assert_html": html,
            }

        return SimpleNamespace(capture_url=capture_url, __file__=str(crawler_path))

    return ScriptExecutionService(load_script_module_fn=load_module, artifact_storage_factory=_artifact_storage_factory(payloads))


def _register_script(db, *, script_root: Path, source: Path, generation_index: int) -> CrawlerScript:
    dest = script_root / "generated" / f"site_ai_smoke_{generation_index}.py"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    script = CrawlerScript(script_path=str(dest), status=ScriptStatus.TRIAL, is_active=False)
    db.add(script)
    db.flush()
    return script


def _db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)(), engine


def _artifact_storage_factory(payloads: dict[str, bytes]):
    class Storage:
        def get_bytes(self, key):
            return payloads[key]

    return lambda: Storage()


def _add_html_capture_for_apex(db, apex: ApexDomain, html: str, *, url: str, content_hash: str) -> Artifact:
    data = html.encode("utf-8")
    artifact_file = ArtifactFile(written_bytes=len(data))
    db.add(artifact_file)
    db.flush()
    artifact = Artifact(file_id=artifact_file.id, offset=0, size_bytes=len(data), content_hash=content_hash)
    db.add(artifact)
    db.flush()
    full_domain = db.query(FullDomain).filter(FullDomain.apex_domain_id == apex.id, FullDomain.subdomain.is_(None)).one_or_none()
    if full_domain is None:
        full_domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
        db.add(full_domain)
        db.flush()
    path = "/" + url.split("://", 1)[-1].split("/", 1)[1]
    url_row = GetUrl(full_domain_id=full_domain.id, scheme_code=2, path=path, original_url=url)
    db.add(url_row)
    db.flush()
    db.add(GetCapture(url_id=url_row.id, script_id=0, artifact_id=artifact.id, http_status=200, final_url=url))
    db.flush()
    return artifact


def _manual_signal(apex: ApexDomain) -> ApexGenerationSignal:
    return ApexGenerationSignal(True, "manual_request", "manual_request", apex.success_count, 0, 200, 0, 100, 0)


def _apex(db) -> ApexDomain:
    return db.query(ApexDomain).filter(ApexDomain.apex_hostname == "example.com").one()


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


def _hash(value: str) -> str:
    return hashlib.md5(value.encode("utf-8")).hexdigest()


def _init_git_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(root), "init"], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.com"], check=True, capture_output=True, text=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Test User"], check=True, capture_output=True, text=True)
