from __future__ import annotations
from tests.helpers.routing import state

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
from threading import Barrier

import pytest
from sqlalchemy import func, select, text

from aichiver.authoring import runtime_failure_batches
from aichiver.authoring.runtime_failure_batches import enqueue_due_package_zero_failures
from aichiver.authoring.runtime_failures import runtime_failure_handler
from aichiver.authoring.state import STATE_SUCCEEDED
from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, AuthoringWorkflow, RuntimeFailureEvent, SiteAiPackage
from aichiver.packages.contracts import Invocation, PackageCallFailed, PackageCellCrashed
from aichiver.packages.source.contracts import RuntimeSnapshot
from site_package_sdk import ProcessUrlRequest


NOW = datetime(2026, 10, 18, 12, tzinfo=UTC)


@pytest.fixture
def failure_store(postgres_session_factory):
    with postgres_session_factory.begin() as db:
        db.add(SiteAiPackage(id=0))
        db.add_all([
            ApexDomain(id=1, apex_hostname="example.com", site_ai_package_id=0),
            ApexDomain(id=2, apex_hostname="example.org", site_ai_package_id=0),
        ])
    return postgres_session_factory


def _event(sessions, *, when=NOW, apex_id=1, revision="deployment", message="source invariant failed"):
    with sessions.begin() as db:
        row = RuntimeFailureEvent(
            revision=revision, apex_domain_id=apex_id, occurred_at=when,
            context={"type": "AssertionError", "message": message, "traceback": "exact source frame",
                     "entry": "router", "function": "process_url", "url": "https://example.com/item"},
        )
        db.add(row)
        db.flush()
        return row.id


def test_batch_deadline_sleeps_until_due_or_current_writer_finishes(failure_store):
    from aichiver.authoring.runtime_failure_batches import package_zero_failure_delay
    from aichiver.authoring.store import AuthoringJobRepository

    assert package_zero_failure_delay(failure_store) is None
    _event(failure_store, when=datetime.now(UTC) - timedelta(minutes=30))
    assert 1798 < package_zero_failure_delay(failure_store) <= 1801
    with failure_store() as db:
        job = AuthoringJobRepository(db).begin_repair(None, 0)
        db.commit()
    assert package_zero_failure_delay(failure_store) is None
    with failure_store() as db:
        AuthoringJobRepository(db).finish(job.job_id, state="cancelled")
        db.commit()
    assert 1798 < package_zero_failure_delay(failure_store) <= 1801


def test_hourly_batch_reserves_one_package_writer_without_creating_packages(failure_store):
    first = _event(failure_store)
    second = _event(failure_store, when=NOW + timedelta(minutes=59), apex_id=2)
    assert enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(seconds=3599)) is None
    job = enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(hours=1))
    assert job.target_package_id == 0
    assert job.operation == "repair"
    assert job.generation_scene == "runtime_diagnosis"
    evidence = json.loads(job.runtime_error)
    assert evidence["event_count"] == 2
    assert evidence["error_types"] == {"AssertionError": 2}
    [group] = evidence["groups"]
    assert (group["type"], group["count"]) == ("AssertionError", 2)
    assert {sample["event_id"] for sample in group["samples"]} == {str(first), str(second)}
    assert group["samples"][0]["traceback"] == "exact source frame"
    with failure_store() as db:
        assert db.scalar(select(func.count()).select_from(SiteAiPackage)) == 1
        package = db.get(SiteAiPackage, 0)
        assert state(package) == "waiting" and not package.runtime_paused
        assert set(db.scalars(select(ApexDomain.status))) == {ApexDomainStatus.ACTIVE}
        assert set(db.scalars(select(RuntimeFailureEvent.diagnosis_job_id))) == {job.job_id}


def test_existing_job_does_not_consume_new_failures_or_rewrite_its_evidence(failure_store):
    _event(failure_store)
    job = enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(hours=1))
    later = _event(failure_store, when=NOW + timedelta(hours=1, minutes=1), apex_id=2)
    assert enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(hours=3)) is None
    with failure_store.begin() as db:
        assert db.get(RuntimeFailureEvent, later).diagnosis_job_id is None
        row = db.get(AuthoringWorkflow, job.job_id)
        assert row.runtime_error == job.runtime_error
        row.state = STATE_SUCCEEDED
    next_job = enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(hours=3))
    assert next_job.job_id != job.job_id
    assert json.loads(next_job.runtime_error)["event_count"] == 1
    with failure_store() as db:
        assert db.get(RuntimeFailureEvent, later).diagnosis_job_id == next_job.job_id


def _failure_in(frame: str, message: str) -> str:
    return f'Traceback (most recent call last):\n  File "/pkg/site.py", line 9, in {frame}\n    step()\nKeyError: {message}\n'


def test_batch_groups_failures_by_signature_with_bounded_samples_and_a_full_query(failure_store):
    # One broken parser yields many identical failures; the prompt needs each distinct cause once.
    identities = []
    for index in range(7):
        identities.append(_event(failure_store, message=f"parse {index}"))
        with failure_store.begin() as db:
            row = db.get(RuntimeFailureEvent, identities[-1])
            frame = "parse" if index < 5 else "render"
            row.context = {**row.context, "type": "KeyError", "traceback": _failure_in(frame, "x" * 9000)}
    job = enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(hours=1))
    evidence = json.loads(job.runtime_error)

    assert evidence["event_count"] == 7 and evidence["omitted_groups"] == 0
    groups = [(group["last_frame"].split(", in ")[-1], group["count"], len(group["samples"]))
              for group in evidence["groups"]]
    assert groups == [("parse", 5, 2), ("render", 2, 2)]
    assert all(len(sample["traceback"]) <= 4000 for group in evidence["groups"] for sample in group["samples"])
    # Every event stays reachable through the stated query.
    with failure_store() as db:
        rows = db.execute(text(evidence["evidence_query"]), {"diagnosis_job_id": job.job_id}).all()
    assert {row.id for row in rows} == set(identities)


def test_event_arriving_after_batch_assignment_remains_pending(failure_store, monkeypatch):
    first = _event(failure_store)
    summarize = runtime_failure_batches._batch_evidence
    arrivals = []

    def evidence(db, job_id):
        arrivals.append(_event(failure_store, when=NOW + timedelta(hours=1)))
        return summarize(db, job_id)

    monkeypatch.setattr(runtime_failure_batches, "_batch_evidence", evidence)
    job = enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(hours=1))
    assert json.loads(job.runtime_error)["event_count"] == 1
    with failure_store() as db:
        assert db.get(RuntimeFailureEvent, first).diagnosis_job_id == job.job_id
        assert db.get(RuntimeFailureEvent, arrivals[0]).diagnosis_job_id is None


def test_batch_summary_counts_events_across_streaming_chunks(failure_store):
    with failure_store.begin() as db:
        events = [
            RuntimeFailureEvent(
                revision="deployment", apex_domain_id=1,
                occurred_at=NOW + timedelta(seconds=index),
                context={"type": "KeyError", "message": str(index), "traceback": _failure_in("parse", str(index))},
            )
            for index in range(130)
        ]
        db.add_all(events)
        db.flush()
        sample_ids = [str(event.id) for event in events[:2]]
    job = enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(hours=1))
    evidence = json.loads(job.runtime_error)
    assert evidence["event_count"] == 130
    assert evidence["first_event_at"] == NOW.isoformat()
    assert evidence["last_event_at"] == (NOW + timedelta(seconds=129)).isoformat()
    assert evidence["error_types"] == {"KeyError": 130}
    [group] = evidence["groups"]
    assert group["count"] == 130
    assert [sample["event_id"] for sample in group["samples"]] == sample_ids


def test_batch_can_diagnose_while_all_apexes_have_independent_discovery(failure_store):
    from tests.helpers.routing import binding
    identity = _event(failure_store)
    with failure_store.begin() as db:
        for apex in db.scalars(select(ApexDomain)):
            binding(db, apex.id)
    job = enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(hours=1))
    assert job.apex_domain_id is None and job.target_package_id == 0
    with failure_store() as db:
        event = db.get(RuntimeFailureEvent, identity)
        assert event.diagnosis_job_id == job.job_id and event.superseded_at is None
        assert db.scalar(select(func.count()).select_from(AuthoringWorkflow)) == 3


def test_old_revision_events_are_settled_without_triggering_new_release_repair(failure_store):
    obsolete = _event(failure_store)
    revision = "a" * 40
    with failure_store.begin() as db:
        db.get(SiteAiPackage, 0).current_commit_oid = revision
    current = _event(failure_store, when=NOW + timedelta(minutes=30), revision=revision)
    assert enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(hours=1)) is None
    with failure_store() as db:
        assert db.get(RuntimeFailureEvent, obsolete).superseded_at == NOW + timedelta(hours=1)
        assert db.get(RuntimeFailureEvent, current).superseded_at is None
        assert db.scalar(select(func.count()).select_from(AuthoringWorkflow)) == 0
    job = enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(minutes=90))
    assert json.loads(job.runtime_error)["event_count"] == 1
    assert json.loads(job.runtime_error)["revision"] == revision


def test_concurrent_flushes_bind_each_event_to_one_job(failure_store):
    _event(failure_store)
    barrier = Barrier(2)

    def flush():
        barrier.wait(timeout=5)
        return enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(hours=1))

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: flush(), range(2)))
    assert sum(result is not None for result in results) == 1
    with failure_store() as db:
        assert db.scalar(select(func.count()).select_from(AuthoringWorkflow)) == 1
        assert db.scalar(select(RuntimeFailureEvent.diagnosis_job_id)) is not None


def test_job_and_event_binding_roll_back_together_when_batch_evidence_fails(failure_store, monkeypatch):
    identity = _event(failure_store)

    def fail(*_args):
        raise RuntimeError("evidence unavailable")

    monkeypatch.setattr(runtime_failure_batches, "_batch_evidence", fail)
    with pytest.raises(RuntimeError, match="evidence unavailable"):
        enqueue_due_package_zero_failures(failure_store, now=NOW + timedelta(hours=1))
    with failure_store() as db:
        assert db.scalar(select(func.count()).select_from(AuthoringWorkflow)) == 0
        assert db.get(RuntimeFailureEvent, identity).diagnosis_job_id is None


@pytest.mark.parametrize("error_kind", ["ConnectError", "ReadTimeout", "ContentDecodingError"])
def test_known_runtime_failures_never_enter_diagnosis_storage(failure_store, tmp_path, error_kind):
    runtime_failure_handler(failure_store)(
        RuntimeSnapshot(0, tmp_path, "deployment"),
        Invocation(0, "periodic", "refresh", {"apex_id": 1}),
        PackageCallFailed(error_kind, "expected external failure", "source frame"),
    )
    with failure_store() as db:
        assert db.scalar(select(func.count()).select_from(RuntimeFailureEvent)) == 0
        assert db.scalar(select(func.count()).select_from(AuthoringWorkflow)) == 0
        assert (state(db.get(SiteAiPackage, 0)) == "ready")


def test_unknown_runtime_failure_keeps_detailed_evidence_without_immediate_job(failure_store, tmp_path):
    request = ProcessUrlRequest(
        url="https://example.com/item", url_id=7, apex_domain_id=1, apex_hostname="example.com",
    )
    runtime_failure_handler(failure_store)(
        RuntimeSnapshot(0, tmp_path, "deployment"),
        Invocation(0, "router", "process_url", {"request": request}, url=request.url),
        PackageCallFailed("AssertionError", "ordering violated", "complete remote traceback"),
    )
    with failure_store() as db:
        event = db.scalars(select(RuntimeFailureEvent)).one()
        assert event.context == {
            "category": "unknown", "exit_diagnostic": None,
            "type": "AssertionError", "message": "ordering violated", "traceback": "complete remote traceback",
            "entry": "router", "function": "process_url", "url": request.url, "url_id": 7,
        }
        assert event.apex_domain_id == 1 and event.revision == "deployment"
        assert event.diagnosis_job_id is None
        assert db.scalar(select(func.count()).select_from(AuthoringWorkflow)) == 0
        assert db.get(ApexDomain, 1).status is ApexDomainStatus.ACTIVE
        assert not db.get(SiteAiPackage, 0).runtime_paused


@pytest.mark.parametrize(("error", "diagnosis_category"), [
    (PackageCallFailed("ReadTimeout", "timeout", "source frame"), None),
    (PackageCallFailed("AssertionError", "ordering violated", "source frame"), "unknown"),
    (PackageCellCrashed("cell exited"), "process_crash"),
])
def test_nonzero_package_immediate_diagnosis(failure_store, tmp_path, error, diagnosis_category):
    revision = "b" * 40
    with failure_store.begin() as db:
        db.add(SiteAiPackage(id=1, current_commit_oid=revision))
        db.get(ApexDomain, 1).site_ai_package_id = 1
    runtime_failure_handler(failure_store)(
        RuntimeSnapshot(1, tmp_path, revision),
        Invocation(1, "periodic", "refresh", {"apex_id": 1}),
        error,
    )
    with failure_store() as db:
        job = db.scalars(select(AuthoringWorkflow)).one_or_none()
        assert db.get(SiteAiPackage, 1).runtime_paused is (diagnosis_category is not None)
        assert db.scalar(select(func.count()).select_from(RuntimeFailureEvent)) == 0
        if diagnosis_category is None:
            assert job is None
        else:
            assert job.target_package_id == 1 and job.generation_scene == "runtime_diagnosis"
            assert json.loads(job.runtime_error)["category"] == diagnosis_category
