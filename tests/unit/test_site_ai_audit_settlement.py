from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from webarchiver.site_ai import audit_settlement
from webarchiver.site_ai.audit_settlement import (
    MAX_PENDING_REVIEW_BYTES,
    MAX_PENDING_REVIEW_EVENTS,
    ReviewAuditBudgetExceeded,
    ReviewGitSnapshot,
    schedule_review_event,
)


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite://", future=True)

    @event.listens_for(engine, "connect")
    def _disable_driver_transactions(dbapi_connection, _record) -> None:
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin(conn) -> None:
        conn.exec_driver_sql("BEGIN")

    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE audit_probe (id INTEGER PRIMARY KEY)")
    with Session(engine, expire_on_commit=False) as session:
        yield session
    engine.dispose()


def _package(tmp_path: Path) -> Path:
    package = tmp_path / "package"
    package.mkdir()
    return package


def _history_path(package: Path) -> Path:
    return package / "reviews" / "review_history.jsonl"


def _history(package: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in _history_path(package).read_text(encoding="utf-8").splitlines()]


def _insert(db: Session, row_id: int) -> None:
    db.execute(text("INSERT INTO audit_probe (id) VALUES (:id)"), {"id": row_id})


def test_root_commit_publishes_once(db: Session, tmp_path: Path) -> None:
    package = _package(tmp_path)
    _insert(db, 1)
    schedule_review_event(db, str(package), event_name="committed", payload={"value": 1})

    assert not _history_path(package).exists()
    db.commit()
    db.commit()

    assert [row["event"] for row in _history(package)] == ["committed"]


def test_root_rollback_publishes_nothing(db: Session, tmp_path: Path) -> None:
    package = _package(tmp_path)
    _insert(db, 1)
    schedule_review_event(db, str(package), event_name="rolled_back", payload={})

    db.rollback()

    assert not _history_path(package).exists()


def test_commit_failure_then_rollback_publishes_nothing(db: Session, tmp_path: Path) -> None:
    package = _package(tmp_path)
    _insert(db, 1)
    schedule_review_event(db, str(package), event_name="commit_failed", payload={})

    def fail_commit(_connection) -> None:
        raise RuntimeError("injected commit failure")

    event.listen(db.get_bind(), "commit", fail_commit, once=True)
    with pytest.raises(RuntimeError, match="injected commit failure"):
        db.commit()
    db.rollback()

    assert not _history_path(package).exists()
    assert db.execute(text("SELECT count(*) FROM audit_probe")).scalar_one() == 0
    _insert(db, 2)
    schedule_review_event(db, str(package), event_name="recovered", payload={})
    db.commit()
    assert [row["event"] for row in _history(package)] == ["recovered"]


def test_savepoint_commit_waits_for_root_commit(db: Session, tmp_path: Path) -> None:
    package = _package(tmp_path)
    _insert(db, 1)
    nested = db.begin_nested()
    schedule_review_event(db, str(package), event_name="nested", payload={})

    nested.commit()

    assert not _history_path(package).exists()
    db.commit()
    assert [row["event"] for row in _history(package)] == ["nested"]


def test_savepoint_rollback_discards_pending_root_batch(db: Session, tmp_path: Path) -> None:
    package = _package(tmp_path)
    _insert(db, 1)
    schedule_review_event(db, str(package), event_name="before_nested", payload={})
    nested = db.begin_nested()
    schedule_review_event(db, str(package), event_name="inside_nested", payload={})

    nested.rollback()
    db.commit()

    assert not _history_path(package).exists()


def test_events_are_copied_and_published_in_schedule_order(db: Session, tmp_path: Path) -> None:
    package = _package(tmp_path)
    _insert(db, 1)
    payload: dict[str, object] = {"position": 1, "nested": ["original"]}
    schedule_review_event(db, str(package), event_name="first", payload=payload)
    payload["position"] = 999
    payload["nested"] = ["mutated"]
    schedule_review_event(db, str(package), event_name="second", payload={"position": 2})
    schedule_review_event(db, str(package), event_name="third", payload={"position": 3})

    db.commit()

    rows = _history(package)
    assert [row["event"] for row in rows] == ["first", "second", "third"]
    assert rows[0]["position"] == 1
    assert rows[0]["nested"] == ["original"]


def test_transaction_event_and_byte_budgets_are_hard_limits(db: Session, tmp_path: Path) -> None:
    package = _package(tmp_path)
    _insert(db, 1)
    for index in range(MAX_PENDING_REVIEW_EVENTS):
        schedule_review_event(db, str(package), event_name="bounded", payload={"index": index})
    with pytest.raises(ReviewAuditBudgetExceeded, match="events per transaction"):
        schedule_review_event(db, str(package), event_name="overflow", payload={})
    db.rollback()

    _insert(db, 2)
    with pytest.raises(ReviewAuditBudgetExceeded, match="bytes per transaction"):
        schedule_review_event(
            db,
            str(package),
            event_name="oversized",
            payload={"value": "x" * MAX_PENDING_REVIEW_BYTES},
        )
    db.rollback()
    assert not _history_path(package).exists()


def test_file_failure_does_not_mask_commit_or_replay_batch(
    db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    package = _package(tmp_path)
    calls = 0

    def fail_publication(_package_path: str, _rows: list[str]) -> None:
        nonlocal calls
        calls += 1
        raise OSError("disk unavailable")

    monkeypatch.setattr(audit_settlement, "append_review_event_rows", fail_publication)
    caplog.set_level(logging.ERROR, logger=audit_settlement.__name__)
    _insert(db, 1)
    schedule_review_event(db, str(package), event_name="durable_db", payload={})

    db.commit()

    assert db.execute(text("SELECT count(*) FROM audit_probe")).scalar_one() == 1
    db.commit()
    assert calls == 1
    assert "review audit publication failed after database commit" in caplog.text
    assert not _history_path(package).exists()


def test_review_git_snapshot_runs_once_after_all_package_rows_are_appended(
    db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = _package(tmp_path)
    snapshots: list[dict[str, object]] = []

    def snapshot(**kwargs: object) -> dict[str, object]:
        snapshots.append({**kwargs, "events": [row["event"] for row in _history(package)]})
        return {"managed": True, "committed": True, "commit": "abc"}

    monkeypatch.setattr(audit_settlement, "snapshot_review_package", snapshot)
    git = ReviewGitSnapshot(apex_hostname="example.com", package_id=7, message="review")
    _insert(db, 1)
    schedule_review_event(db, str(package), event_name="first", payload={}, git_snapshot=git)
    nested = db.begin_nested()
    schedule_review_event(db, str(package), event_name="second", payload={}, git_snapshot=git)
    nested.commit()

    assert snapshots == []
    db.commit()

    assert len(snapshots) == 1
    assert snapshots[0]["events"] == ["first", "second"]


def test_git_failure_after_commit_is_logged_and_not_raised(
    db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    package = _package(tmp_path)

    def fail_snapshot(**_kwargs: object) -> dict[str, object]:
        raise OSError("git unavailable")

    monkeypatch.setattr(audit_settlement, "snapshot_review_package", fail_snapshot)
    caplog.set_level(logging.ERROR, logger=audit_settlement.__name__)
    _insert(db, 1)
    schedule_review_event(
        db,
        str(package),
        event_name="reviewed",
        payload={},
        git_snapshot=ReviewGitSnapshot(
            apex_hostname="example.com",
            package_id=7,
            message="review",
        ),
    )

    db.commit()

    assert db.execute(text("SELECT count(*) FROM audit_probe")).scalar_one() == 1
    assert [row["event"] for row in _history(package)] == ["reviewed"]
    assert "review Git snapshot failed after database commit" in caplog.text


def test_production_review_keeps_approval_commit_and_snapshots_audit_only_after_commit(
    db: Session,
    tmp_path: Path,
) -> None:
    from webarchiver.db.enums import ScriptStatus
    from webarchiver.db.models import ApexDomain, Base, CrawlerScript, SiteAiPackage
    from webarchiver.site_ai.review_governance import record_production_review_decision

    Base.metadata.create_all(db.get_bind())
    repo = tmp_path / "repo"
    package = repo / "site_packages" / "7"
    (package / "reviews").mkdir(parents=True)
    (package / "reviews" / "review_history.jsonl").write_text("", encoding="utf-8")
    (package / "0.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "Approve package bytes")
    approval_commit = _git(repo, "rev-parse", "HEAD").stdout.strip()

    script = CrawlerScript(
        script_path=str(package / "0.py"),
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    db.add_all([script, apex])
    db.flush()
    apex.route_script_id = int(script.id)
    row = SiteAiPackage(
        apex_domain_id=int(apex.id),
        script_id=int(script.id),
        apex_hostname="example.com",
        package_path=str(package),
        package_version="v1",
        status="approved",
        approved_git_commit=approval_commit,
        review_checkpoint_json={"action": "human_finalize_due"},
    )
    db.add(row)
    db.commit()

    record_production_review_decision(
        db,
        package_id=int(row.id),
        decision="continue",
        reviewer="human",
    )
    assert _history(package) == []
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == approval_commit
    assert row.approved_git_commit == approval_commit
    assert "git_review_snapshot" not in (row.review_checkpoint_json or {})

    db.rollback()
    db.refresh(row)
    assert row.review_checkpoint_json == {"action": "human_finalize_due"}
    assert _history(package) == []
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == approval_commit

    record_production_review_decision(
        db,
        package_id=int(row.id),
        decision="continue",
        reviewer="human",
    )
    db.commit()

    review_commit = _git(
        repo,
        "rev-parse",
        f"refs/webarchiver/site-ai/reviews/{row.id}",
    ).stdout.strip()
    committed_history = _git(
        repo,
        "show",
        f"{review_commit}:site_packages/7/reviews/review_history.jsonl",
    ).stdout
    assert review_commit != approval_commit
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == approval_commit
    assert [item["event"] for item in _history(package)] == ["production_review"]
    assert "production_review" in committed_history
    assert row.approved_git_commit == approval_commit


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
