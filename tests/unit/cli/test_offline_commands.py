from __future__ import annotations

from contextlib import contextmanager
import json
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aichiver.main import main


@pytest.mark.parametrize("schema_present", [False, True])
def test_bootstrap_holds_leadership_and_creates_only_a_missing_schema(
    monkeypatch: pytest.MonkeyPatch, capsys, schema_present: bool,
) -> None:
    events = []
    db = object()

    @contextmanager
    def sessions():
        events.append("session")
        yield db

    @contextmanager
    def leader():
        events.append("leadership acquired")
        try:
            yield
        finally:
            events.append("leadership released")

    connection = SimpleNamespace(commit=lambda: events.append("schema committed"))

    @contextmanager
    def connect():
        yield connection

    def bootstrap(session, *, storage):
        assert (session, storage) == (db, "storage")
        events.append("bootstrap")
        return {"default_package_id": 0}

    monkeypatch.setattr(sys, "argv", ["aichiver", "bootstrap"])
    monkeypatch.setattr("aichiver.db.session.SessionLocal", sessions)
    monkeypatch.setattr("aichiver.db.session.get_default_engine", lambda: SimpleNamespace(connect=connect))
    monkeypatch.setattr("aichiver.infra.postgres_locks.CoordinatorLeadership.acquire", lambda factory: leader())
    monkeypatch.setattr("sqlalchemy.inspect", lambda value: SimpleNamespace(
        has_table=lambda name: schema_present if (value, name) == (connection, "site_ai_packages") else None,
    ))
    monkeypatch.setattr(
        "aichiver.db.schema.create_schema",
        lambda value: events.append("schema created") if value is connection else None,
    )
    monkeypatch.setattr("aichiver.db.bootstrap.bootstrap_database", bootstrap)
    monkeypatch.setattr("aichiver.archive.artifacts.factory.build_artifact_storage", lambda: "storage")

    main()

    assert events == [
        "leadership acquired", *(() if schema_present else ("schema created",)), "schema committed",
        "session", "bootstrap", "leadership released",
    ]
    assert json.loads(capsys.readouterr().out) == {"default_package_id": 0}


def test_schema_reset_refuses_to_run_when_serve_owns_leadership(
    monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable

    def server_is_running(_factory):
        raise CoordinatorLeadershipUnavailable("serve owns the database")

    reset = MagicMock()
    monkeypatch.setattr(sys, "argv", ["aichiver", "reset-local-schema", "--i-understand-data-loss"])
    monkeypatch.setattr("aichiver.infra.postgres_locks.CoordinatorLeadership.acquire", server_is_running)
    monkeypatch.setattr("aichiver.cli.offline_commands.run_reset_local_schema", reset)

    with pytest.raises(SystemExit) as raised:
        main()

    assert raised.value.code == 1
    reset.assert_not_called()
    assert json.loads(capsys.readouterr().out)["error_kind"] == "maintenance_unavailable"


@pytest.mark.parametrize("payload", [b"<html>archived</html>", b"\x82\xa0\x82\xa2", b"\x00\xff\x80"])
def test_replay_capture_remains_an_offline_read(monkeypatch: pytest.MonkeyPatch, capsysbinary, payload) -> None:
    db = object()
    from types import SimpleNamespace
    selection = SimpleNamespace(capture=SimpleNamespace(error_kind=None))

    @contextmanager
    def sessions():
        yield db

    lookups = []
    monkeypatch.setattr(sys, "argv", ["aichiver", "replay-capture", "--kind", "get", "--id", "7"])
    monkeypatch.setattr("aichiver.db.session.SessionLocal", sessions)
    monkeypatch.setattr("aichiver.archive.artifacts.factory.build_artifact_storage", lambda: "storage")
    monkeypatch.setattr(
        "aichiver.archive.replay.capture_lookup.capture_selection",
        lambda session, **identity: lookups.append((session, identity)) or selection,
    )
    monkeypatch.setattr(
        "aichiver.archive.replay.capture_lookup.read_decoded_selection_bytes",
        lambda chosen, *, storage: payload if (chosen, storage) == (selection, "storage") else b"",
    )

    main()

    assert lookups == [(db, {"capture_kind": "get", "capture_id": 7})]
    assert capsysbinary.readouterr().out == payload


@pytest.mark.parametrize("payload", [b"\x82\xa0\x82\xa2", b"\x00\xff\x80"])
def test_replay_capture_writes_original_bytes_and_reports_their_size(monkeypatch, tmp_path, capsys, payload):
    selection = SimpleNamespace(capture=SimpleNamespace(error_kind=None))
    output = tmp_path / "nested" / "capture.bin"

    @contextmanager
    def sessions():
        yield object()

    monkeypatch.setattr(sys, "argv", [
        "aichiver", "replay-capture", "--id", "7", "--output", str(output),
    ])
    monkeypatch.setattr("aichiver.db.session.SessionLocal", sessions)
    monkeypatch.setattr("aichiver.archive.artifacts.factory.build_artifact_storage", lambda: "storage")
    monkeypatch.setattr("aichiver.archive.replay.capture_lookup.capture_selection", lambda *_args, **_kwargs: selection)
    monkeypatch.setattr("aichiver.archive.replay.capture_lookup.read_decoded_selection_bytes", lambda *_args, **_kwargs: payload)

    main()

    assert output.read_bytes() == payload
    assert capsys.readouterr().out == f"# capture -> {output} ({len(payload)} bytes)\n"


@pytest.mark.parametrize("variable", ["WEB_CONCURRENCY", "UVICORN_WORKERS"])
def test_serve_rejects_multiple_workers_before_building_resources(
    monkeypatch: pytest.MonkeyPatch, variable: str,
) -> None:
    monkeypatch.setattr(sys, "argv", ["aichiver", "serve"])
    monkeypatch.setenv(variable, "2")
    with pytest.raises(SystemExit) as raised:
        main()
    assert raised.value.code == 2


def test_maintain_refuses_to_run_while_serve_owns_leadership(
    monkeypatch: pytest.MonkeyPatch, capsys,
) -> None:
    from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable

    def server_is_running(_factory):
        raise CoordinatorLeadershipUnavailable("serve owns the database")

    build = MagicMock()
    monkeypatch.setattr(sys, "argv", ["aichiver", "maintain"])
    monkeypatch.setattr("aichiver.infra.postgres_locks.CoordinatorLeadership.acquire", server_is_running)
    monkeypatch.setattr("aichiver.application.platform.maintenance.build_package_store_maintenance", build)

    with pytest.raises(SystemExit) as raised:
        main()

    assert raised.value.code == 1
    build.assert_not_called()
    assert json.loads(capsys.readouterr().out)["error_kind"] == "maintenance_unavailable"


@pytest.mark.parametrize("failed", [[], [{"resource": "source_export"}]])
def test_maintain_runs_one_pass_under_leadership(
    monkeypatch: pytest.MonkeyPatch, capsys, failed: list[dict[str, object]],
) -> None:
    events = []

    def sessions():
        raise AssertionError("maintenance owns its own sessions")

    @contextmanager
    def leader():
        events.append("leadership acquired")
        try:
            yield
        finally:
            events.append("leadership released")

    report = {
        "status": "completed" if not failed else "incomplete",
        "cleaned": [{"resource": "source_export"}],
        "skipped": [{"resource": "frontend_cache", "reason": "still reachable"}],
        "failed": failed,
    }

    def build(session_factory):
        assert session_factory is sessions
        events.append("maintenance")
        return SimpleNamespace(run=lambda: report)

    monkeypatch.setattr(sys, "argv", ["aichiver", "maintain"])
    monkeypatch.setattr("aichiver.db.session.SessionLocal", sessions)
    monkeypatch.setattr("aichiver.infra.postgres_locks.CoordinatorLeadership.acquire", lambda factory: leader())
    monkeypatch.setattr("aichiver.application.platform.maintenance.build_package_store_maintenance", build)

    if failed:
        with pytest.raises(SystemExit) as raised:
            main()
        assert raised.value.code == 1
    else:
        main()

    assert events == ["leadership acquired", "maintenance", "leadership released"]
    assert json.loads(capsys.readouterr().out) == report
