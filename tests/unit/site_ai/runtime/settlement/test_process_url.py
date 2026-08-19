from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy.orm import Session

from site_package_sdk import FetchedResponse

from aichiver.site_ai.extensions.frontier import (
    FrontierSelection,
    ProcessingSettlementKind,
    build_failure_processing_settlement,
    build_terminal_processing_settlement,
)

from aichiver.site_ai.runtime.settlement.process_url import (
    apply_processing_settlement,
    apply_standard_fetch_observation,
)


class _Result:
    def __init__(self, rowcount: int) -> None:
        self.rowcount = rowcount


class _RecordingSession(Session):
    def __init__(self, *, rowcount: int | tuple[int, ...] = 1) -> None:
        super().__init__()
        self.rowcounts = list(rowcount) if isinstance(rowcount, tuple) else [rowcount]
        self.flushed = False
        self.statements: list[tuple[str, dict[str, object]]] = []

    def flush(self, objects=None) -> None:
        del objects
        self.flushed = True

    def execute(self, statement, params=None, **kwargs):
        del kwargs
        self.statements.append((str(statement), dict(params or {})))
        rowcount = (
            self.rowcounts.pop(0) if len(self.rowcounts) > 1 else self.rowcounts[0]
        )
        return _Result(rowcount)

    def get_bind(self, mapper=None, *, clause=None, bind=None, **kwargs):
        del mapper, clause, bind, kwargs
        return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))


def test_processing_settlement_uses_both_nullable_baselines() -> None:
    selection = FrontierSelection(7, 100, None, None)
    settlement = build_terminal_processing_settlement(
        selection,
        outcome=ProcessingSettlementKind.COMPLETED,
        database_now=99,
    )
    session = _RecordingSession()
    apply_processing_settlement(session, settlement)
    sql, parameters = session.statements[0]
    assert session.flushed
    assert sql.count("IS NOT DISTINCT FROM") == 2
    assert "last_processing_success_at = :settlement_second" in sql
    assert parameters["settlement_second"] == 100


def test_processing_failure_maps_stable_error_and_saturates_counter() -> None:
    settlement = build_failure_processing_settlement(
        FrontierSelection(8, 100, 20, None),
        database_now=101,
        error_kind="runtime_error",
    )
    session = _RecordingSession()
    apply_processing_settlement(session, settlement)
    sql, parameters = session.statements[0]
    assert "LEAST(processing_consecutive_failures + 1, 32767)" in sql
    assert parameters["error_kind"] == 11


def _response(url: str, *, status_code: int | None = 200) -> FetchedResponse:
    return FetchedResponse(
        requested_url=url,
        request_method="GET",
        request_body=None,
        request_content_type=None,
        body=b"body",
        status_code=status_code,
        content_type="text/plain",
        final_url=url,
    )


def test_standard_fetch_observation_has_its_own_fact_fields() -> None:
    session = _RecordingSession()
    apply_standard_fetch_observation(
        session,
        url_id=7,
        observed_at=100,
        response=_response("https://example.com/page", status_code=204),
    )
    sql, parameters = session.statements[0]
    assert "last_fetch_attempted_at = :observed_at" in sql
    assert "last_fetch_success_at = :observed_at" in sql
    assert "last_fetch_error_kind = NULL" in sql
    assert "last_processing" not in sql
    assert parameters["http_status"] == 204
