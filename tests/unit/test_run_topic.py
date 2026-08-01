from unittest.mock import MagicMock, patch

import pytest

from webarchiver.cli.workflow_commands import _extractor_apex_rows


def test_extractor_apex_rows_filters_before_top_apex_limit() -> None:
    db = MagicMock()
    db.execute.return_value.all.return_value = [(7, "example.com", 3, 4)]
    session = MagicMock()
    session.__enter__.return_value = db

    with patch(
        "webarchiver.cli.workflow_commands.SessionLocal",
        return_value=session,
    ):
        rows = _extractor_apex_rows(top=2, min_captures=4)

    assert rows == [(7, "example.com", 3, 4)]
    statement, parameters = db.execute.call_args.args
    sql = str(statement)
    capture_count = "coalesce(ad.success_count, 0) + coalesce(ad.failure_count, 0)"
    assert capture_count in " ".join(sql.split())
    assert ">= :min_captures" in sql
    assert sql.index(":min_captures") < sql.index("LIMIT :top")
    assert parameters == {"top": 2, "min_captures": 4}


@pytest.mark.parametrize(
    ("top", "min_captures", "message"),
    [(0, 1, "extractor_top_apex"), (1, 0, "extractor_min_captures")],
)
def test_extractor_apex_rows_rejects_non_positive_limits(
    top: int,
    min_captures: int,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        _extractor_apex_rows(top=top, min_captures=min_captures)
