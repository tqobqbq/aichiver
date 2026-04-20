from __future__ import annotations

from unittest.mock import MagicMock, patch

from webarchiver.api.routes_readiness import get_readiness


def test_readiness_route_returns_aggregated_payload() -> None:
    db = MagicMock()
    payload = {
        "scheduler": {
            "status": "ready",
            "reasons": [],
            "checks": ["scheduler-enabled"],
        },
        "governance": {
            "status": "not_ready",
            "reasons": ["missing-policy"],
            "checks": [],
        },
        "readiness_summary": {
            "status": "not_ready",
            "reasons": ["missing-policy"],
            "checks": ["scheduler-enabled"],
        },
    }

    with patch("webarchiver.api.routes_readiness.build_readiness_snapshot", return_value=payload) as mock_build:
        result = get_readiness(db=db)

    assert result == payload
    mock_build.assert_called_once_with(db)
