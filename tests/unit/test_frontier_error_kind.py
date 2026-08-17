from types import SimpleNamespace

import pytest

from webarchiver.api.routes_frontier import _serialize_url
from webarchiver.db.enums import GetUrlErrorKind
from webarchiver.db.models import GetUrlState


def test_get_url_error_kind_codec_round_trips_only_frozen_codes() -> None:
    codec = GetUrlState.__table__.c.last_error_kind.type

    assert codec.process_bind_param("timeout", None) == 16
    assert codec.process_result_value(16, None) is GetUrlErrorKind.TIMEOUT
    with pytest.raises(ValueError, match="invalid GetUrlErrorKind wire value"):
        codec.process_bind_param("new-unreviewed-kind", None)
    with pytest.raises(ValueError, match="unknown stored GetUrlErrorKind code"):
        codec.process_result_value(21, None)


def test_frontier_api_projects_the_coded_kind_as_plain_wire_text() -> None:
    payload = _serialize_url(
        SimpleNamespace(id=7, is_https=True, path="/failed"),
        SimpleNamespace(
            topic_score=10,
            uncertainty=20,
            score=30,
            suppression_reason=None,
            last_attempted_at=None,
            last_success_at=None,
            last_error_kind=GetUrlErrorKind.TIMEOUT,
            consecutive_failures=1,
        ),
        SimpleNamespace(subdomain=None),
        SimpleNamespace(apex_hostname="example.com"),
    )

    assert payload["last_error_kind"] == "timeout"
    assert type(payload["last_error_kind"]) is str
