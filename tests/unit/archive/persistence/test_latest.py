from __future__ import annotations

from unittest.mock import MagicMock

from aichiver.archive.persistence import latest_get_capture_ids


class _Db:
    def __init__(self, rows: list[tuple[int, int]]) -> None:
        self.rows = rows
        self.statements: list[str] = []

    def execute(self, statement: object) -> MagicMock:
        self.statements.append(str(statement))
        result = MagicMock()
        result.all.return_value = self.rows
        return result

    def scalar(self, *_args: object) -> object:
        raise AssertionError("the batch lookup fell back to one query per URL")


def test_one_statement_maps_every_requested_url_to_its_greatest_capture() -> None:
    db = _Db([(10, 41), (12, 77)])

    mapping = latest_get_capture_ids(db, [10, 11, 12])  # type: ignore[arg-type]

    assert mapping == {10: 41, 12: 77}
    assert len(db.statements) == 1
    statement = db.statements[0]
    assert "max(get_captures.id)" in statement
    assert "GROUP BY get_captures.url_id" in statement


def test_repeated_url_ids_still_cost_one_statement() -> None:
    db = _Db([(10, 41)])

    assert latest_get_capture_ids(db, [10, 10, 10]) == {10: 41}  # type: ignore[arg-type]
    assert len(db.statements) == 1


def test_an_empty_request_never_touches_the_database() -> None:
    db = _Db([])

    assert latest_get_capture_ids(db, []) == {}  # type: ignore[arg-type]
    assert db.statements == []
