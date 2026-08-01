from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.application import console_files as file_module
from webarchiver.application import llm_jobs as job_module
from webarchiver.application.console_files import ConsoleFileService, FileConflictError
from webarchiver.application.llm_jobs import LlmJobError, LlmJobService
from webarchiver.db.enums import LlmJobKind, LlmJobStatus
from webarchiver.db.models import Base, LlmJob


VALID_SCRIPT = """\
def simulate_schema(script_id):
    return {"status": "ok", "script_id": script_id}
def apply_schema(script_id):
    return {"status": "pending"}
def capture_url(script_id, url):
    return {}
def analyze_html(script_id, capture_kind, capture_id):
    return {}
def render_capture(capture_kind, capture_id):
    return "<html></html>"
"""


@pytest.fixture
def job_env(tmp_path, monkeypatch):
    scripts = tmp_path / "scripts"
    domain = scripts / "domain"
    generated = scripts / "generated"
    packages = scripts / "site_packages"
    domain.mkdir(parents=True)
    generated.mkdir()
    packages.mkdir()
    target = domain / "example.py"
    target.write_text(VALID_SCRIPT, encoding="utf-8")
    monkeypatch.setattr(file_module, "scripts_root", lambda: scripts)
    monkeypatch.setattr(file_module, "generated_scripts_dir", lambda: generated)
    monkeypatch.setattr(file_module, "site_packages_root", lambda: packages)
    monkeypatch.setattr(job_module, "scripts_root", lambda: scripts)
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as db:
        yield db, scripts, target


def test_llm_job_lifecycle_keeps_draft_isolated_until_one_time_apply(job_env) -> None:
    db, scripts, target = job_env
    candidate = VALID_SCRIPT.replace('"ok"', '"ok"').replace("return {}\ndef analyze", "return {\"changed\": True}\ndef analyze")
    service = LlmJobService(files=ConsoleFileService(), runner=lambda *_args: candidate)

    submitted = service.submit(db, target="domain:example.py", instruction="Improve capture metadata")
    completed = service.run(db, int(submitted["id"]))

    assert completed is not None
    assert completed["status"] == "completed"
    assert completed["result"]["validation"]["script_doctor"]["status"] == "valid"
    assert completed["result"]["trial"] == {
        "required": True,
        "status": "passed",
        "kind": "simulate_schema",
        "script_id": 0,
        "evidence": {"status": "ok", "script_id": 0},
    }
    assert target.read_text(encoding="utf-8") == VALID_SCRIPT
    assert (scripts / str(completed["result"]["draft_file"])).read_text(encoding="utf-8") == candidate
    assert "changed" in service.artifact(db, int(submitted["id"]), "diff")["content"]

    applied = service.apply(db, int(submitted["id"]))

    assert applied["result"]["lifecycle"]["decision"] == "applied"
    assert target.read_text(encoding="utf-8") == candidate
    with pytest.raises(LlmJobError, match="already has a human decision"):
        service.apply(db, int(submitted["id"]))


def test_llm_apply_rejects_a_target_changed_after_submission(job_env) -> None:
    db, _scripts, target = job_env
    service = LlmJobService(files=ConsoleFileService(), runner=lambda *_args: VALID_SCRIPT + "\nVALUE = 2\n")
    submitted = service.submit(db, target="domain:example.py", instruction="Add a value")
    completed = service.run(db, int(submitted["id"]))
    assert completed and completed["status"] == "completed"
    target.write_text(VALID_SCRIPT + "\nVALUE = 3\n", encoding="utf-8")

    with pytest.raises(FileConflictError, match="changed after it was read"):
        service.apply(db, int(submitted["id"]))


def test_invalid_domain_candidate_fails_before_human_apply(job_env) -> None:
    db, _scripts, target = job_env
    service = LlmJobService(files=ConsoleFileService(), runner=lambda *_args: "VALUE = 1\n")
    submitted = service.submit(db, target="domain:example.py", instruction="Remove the crawler")

    failed = service.run(db, int(submitted["id"]))

    assert failed and failed["status"] == "failed"
    assert "domain draft validation failed" in str(failed["error"])
    assert target.read_text(encoding="utf-8") == VALID_SCRIPT


def test_stale_running_job_is_requeued_and_retry_clears_failed_evidence(job_env) -> None:
    db, _scripts, _target = job_env
    stale = LlmJob(
        kind=LlmJobKind.REWRITE,
        status=LlmJobStatus.RUNNING,
        instruction="stale",
        worker_token="dead-worker",
        started_at=datetime.now(timezone.utc) - timedelta(hours=1),
        result_json={"lifecycle": {"started_at": 1}, "target": "domain:example.py"},
    )
    failed = LlmJob(
        kind=LlmJobKind.REWRITE,
        status=LlmJobStatus.FAILED,
        instruction="retry",
        error="failed",
        finished_at=datetime.now(timezone.utc),
        result_json={"lifecycle": {"failed_at": 1, "failure_type": "RuntimeError"}},
    )
    db.add_all([stale, failed])
    db.commit()
    service = LlmJobService(files=ConsoleFileService(), runner=lambda *_args: VALID_SCRIPT)

    assert service.recover_stale(db) == 1
    db.refresh(stale)
    assert stale.status == LlmJobStatus.QUEUED
    assert stale.worker_token is None
    assert stale.result_json["lifecycle"]["recovered_at"] > 0

    retried = service.retry(db, failed.id)
    assert retried["status"] == "queued"
    assert retried["error"] is None
    assert "failed_at" not in retried["result"]["lifecycle"]
