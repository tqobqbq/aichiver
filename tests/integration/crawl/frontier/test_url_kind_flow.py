"""Real resident package, HTTP stream, PostgreSQL and learning cancellation."""
import httpx
import pytest
from sqlalchemy import func, select

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.db.enums import UrlKind
from aichiver.db.models import ApexDomain, GetCapture, GetUrlState
from aichiver.db.url_persistence import find_get_url_by_identity
from tests.integration.crawl.frontier.test_learning_postgres_composition import _deployment, _seed_urls

pytestmark = pytest.mark.integration

ROUTER = '''
from site_package_sdk import DefaultSiteScript, DiscoveredLinkReference, LearningPrediction, ProcessUrlResult, urls
class Site(DefaultSiteScript):
    def can_admit_url(self, url):
        return True
    def process_url(self, request):
        if request.url.endswith('/source'):
            urls.submit_discovered((DiscoveredLinkReference(
                request.url[:-6] + 'download', source=LearningPrediction(0.5, SOURCE_PERCENTILE),
            ),))
            return ProcessUrlResult.completed()
        return super().process_url(request)
SITE = Site()
def select(url, function_name, kwargs):
    return getattr(SITE, function_name)(**kwargs)
'''


# A page link from a trusted page must still meet the attachment bar (0.95) once
# the response turns out to be an attachment.
@pytest.mark.parametrize("percentile,allowed", [(0.99, True), (0.85, False)])
def test_response_correction_gates_the_same_stream_by_the_non_page_bar(
    postgres_database_engine, postgres_session_factory, tmp_path, percentile, allowed,
):
    class Stream(httpx.SyncByteStream):
        reads = 0
        closed = False

        def __iter__(self):
            for body in (b"%PDF-1.7\n", b"attachment body"):
                self.reads += 1
                yield body

        def close(self):
            self.closed = True

    stream = Stream()
    requests = []

    def transport(request):
        requests.append(request)
        return httpx.Response(200, headers={"Content-Type": "application/pdf"}, stream=stream)

    source_id, = _seed_urls(postgres_session_factory, "https://flow.example/source")
    storage = LocalArtifactStorage(tmp_path / "artifacts", packfile_max_bytes=1 << 20)
    with _deployment(
        postgres_database_engine, postgres_session_factory, tmp_path,
        router=ROUTER.replace("SOURCE_PERCENTILE", str(percentile)), transport=transport, storage=storage,
    ) as (runner, learning, _runtime):
        observations = []
        learning.bind_page_observer(lambda *args: observations.append(args), status=dict)
        with postgres_session_factory() as db:
            source = runner.reserve_next(db)
            assert source.url_id == source_id
            assert runner.execute(db, source)["status"] == "completed"
        with postgres_session_factory() as db:
            target = find_get_url_by_identity(db, "https://flow.example/download")
            target_id = target.id
            selection = runner.reserve_next(db)
            assert selection.url_id == target_id
            result = runner.execute(db, selection)
            assert result["status"] == ("completed" if allowed else "skipped"), result
        with postgres_session_factory() as db:
            state = db.get(GetUrlState, target_id)
            assert state.response_kind == UrlKind.ATTACHMENT and state.admitted is allowed
            assert state.learning_capture_id is None
            assert state.best_parent_pct == round(1000 * percentile)
            assert state.processing_consecutive_failures == 0 and state.last_processing_error_kind is None
            assert db.scalar(select(ApexDomain.failure_count)) == 0
            assert db.scalar(select(func.count()).select_from(GetCapture)) == int(allowed)
            if allowed:
                capture = db.scalar(select(GetCapture))
                assert capture.url_kind == UrlKind.ATTACHMENT and capture.error_kind is None
        assert len(requests) == 1 and stream.reads == (2 if allowed else 0) and stream.closed
        assert not observations
