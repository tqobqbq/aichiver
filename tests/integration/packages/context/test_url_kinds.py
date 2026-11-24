import pytest

from aichiver.db.enums import UrlKind
from aichiver.db.models import GetUrlState
from site_package_sdk import DiscoveredLinkReference, FetchedResponse, LearningPrediction
from tests.integration.packages.context.test_urls_behaviors import _Learning, _direct_urls, _seed_default_package

pytestmark = pytest.mark.integration

TARGET = "https://example.com/target"


def reference(kind, percentile, *, dependency=False):
    # A trusted source admits the page link, so only the percentile bars decide.
    source = LearningPrediction.unavailable() if percentile is None else LearningPrediction(0.5, percentile)
    return DiscoveredLinkReference(TARGET, kind=kind, source=source, presentation_dependency=dependency)


def response(kind, content_type="application/octet-stream", body=b""):
    return FetchedResponse(TARGET, "GET", None, None, body, 200, content_type, TARGET, url_kind=kind)


def _discover(db, link) -> int | None:
    urls, _ = _direct_urls(db, learning=_Learning())
    return urls.submit_discovered((link,)).submissions[0].url_id


# Resources need the 80th reference percentile of their parent, attachments the 95th; no random arm.
@pytest.mark.parametrize("kind,percentile,expected", [
    (UrlKind.RESOURCE, 0.85, True), (UrlKind.RESOURCE, 0.75, False),
    (UrlKind.ATTACHMENT, 0.97, True), (UrlKind.ATTACHMENT, 0.9, False),
    (UrlKind.RESOURCE, None, False),
])
def test_non_page_links_meet_their_own_parent_bar(direct_adapter_session, kind, percentile, expected):
    db = direct_adapter_session
    _seed_default_package(db)
    urls, _ = _direct_urls(db, learning=_Learning(), draw=0.0)
    result = urls.submit_discovered((reference(kind, percentile),))
    assert (result.submissions[0].outcome == "inserted") is expected
    if expected:
        state = db.get(GetUrlState, result.submissions[0].url_id)
        assert (state.discovered_kind, state.best_parent_pct) == (kind, round(1000 * percentile))


@pytest.mark.parametrize("kind", [UrlKind.PAGE, UrlKind.ATTACHMENT])
def test_presentation_dependencies_never_open_pages_or_attachments(direct_adapter_session, kind):
    db = direct_adapter_session
    _seed_default_package(db)
    assert _discover(db, reference(kind, 0.99, dependency=True)) is None


@pytest.mark.parametrize("response_kind", [UrlKind.ATTACHMENT, UrlKind.PAGE])
def test_a_resource_dependency_cannot_turn_into_an_attachment_or_page(direct_adapter_session, response_kind):
    db = direct_adapter_session
    _seed_default_package(db)
    url_id = _discover(db, reference(UrlKind.RESOURCE, 0.85, dependency=True))
    assert url_id is not None
    current, _ = _direct_urls(db, learning=_Learning(), current_url_id=url_id)
    assert current.observe_response_type(response(response_kind)) is False
    state = db.get(GetUrlState, url_id)
    assert state.response_kind == response_kind and not state.admitted
    assert state.last_fetch_attempted_at is not None


@pytest.mark.parametrize("percentile,allowed", [(0.97, True), (0.9, False)])
def test_page_reclassification_rechecks_the_attachment_bar(direct_adapter_session, percentile, allowed):
    db = direct_adapter_session
    _seed_default_package(db)
    url_id = _discover(db, reference(UrlKind.PAGE, percentile))
    current, _ = _direct_urls(db, learning=_Learning(), current_url_id=url_id)
    assert current.observe_response_type(response(UrlKind.ATTACHMENT, "application/pdf")) is allowed
    state = db.get(GetUrlState, url_id)
    assert state.response_kind == UrlKind.ATTACHMENT and state.admitted is allowed
    assert state.learning_capture_id is None
    # A later page link to a proven attachment keeps the attachment bar.
    _discover(db, reference(UrlKind.PAGE, 0.9))
    db.refresh(state)
    assert state.admitted is allowed
