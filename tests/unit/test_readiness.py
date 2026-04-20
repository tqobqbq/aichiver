from __future__ import annotations

from unittest.mock import MagicMock, patch

from webarchiver.api.routes_readiness import get_readiness
from webarchiver.readiness import build_readiness_snapshot


def test_build_readiness_snapshot_returns_task1_stub_contract() -> None:
    snapshot = build_readiness_snapshot(MagicMock())

    assert snapshot == {
        "scheduler": {},
        "governance": {},
        "readiness_summary": {
            "status": "not_ready",
            "reasons": [],
            "checks": {},
        },
    }


def test_readiness_route_returns_aggregated_payload() -> None:
    db = MagicMock()
    payload = {
        "scheduler": {},
        "governance": {},
        "readiness_summary": {
            "status": "not_ready",
            "reasons": [],
            "checks": {},
        },
    }

    with patch("webarchiver.api.routes_readiness.build_readiness_snapshot", return_value=payload) as mock_build:
        result = get_readiness(db=db)

    assert result == payload
    mock_build.assert_called_once_with(db)
