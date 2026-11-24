"""Submit discoveries, update URL state and record the selected GET's fetch facts.

``submit``/``submit_many`` take UrlCandidate records and return UrlSubmissionResult
(outcome, canonical_url, url_id); each target URL's package admits it, and a candidate
under validation is not routed yet. ``submit_discovered`` runs the complete default
page/resource/attachment discovery (deduplication, admission, learning and persistence) for
DiscoveredLinkReference items in one stage. Score updates use ``get_states`` and
``update_scores(expected_score_version=...)``; on UrlScoreConflict use its current
state. Scores or links placed in a return value submit nothing.

Automatic discoveries use ``submit_discovered`` with the source page's estimate
(``learning.predict_page``), the link's anchor text and the target's
page/resource/attachment hint. A source page passes its page links when it is
trusted (high value), ranks at the admission percentile, or was itself linked
from a trusted page; otherwise only a keyword hit or a small random draw admits
a link. Resources and attachments need their own source percentile,
presentation dependencies follow their page. ``submit``/``submit_many`` are
explicit business submissions, not a way to bypass discovery admission or
restore rejected links.

``stage_page_prediction(prediction)`` records the selected page's own model
estimate (value, percentile) on its URL state.

``stage_fetch_observation(response)`` is only for an actual GET of the selected
canonical URL; never relabel an API or child response. ``stage_fetch_failure(url,
failure)`` records that GET's transport failure, not parsing, quota or cancellation.

``resolve_apex(url)`` returns the integer apex identity without admitting a URL.
Use it for account storage when request.apex_domain_id is unavailable. New domain
identities are committed independently and survive validation/business rollback.
"""

from collections.abc import Iterable

from .rpc import expose
from .state import DiscoverySubmissionResult, DiscoveredLinkReference

resolve_apex = expose("urls.resolve_apex")
submit = expose("urls.submit")
submit_many = expose("urls.submit_many")
_submit_discovered = expose("urls.submit_discovered")
get_states = expose("urls.get_states")
update_scores = expose("urls.update_scores")
suppress = expose("urls.suppress")
unsuppress = expose("urls.unsuppress")
stage_page_prediction = expose("urls.stage_page_prediction")
stage_fetch_observation = expose("urls.stage_fetch_observation")
stage_fetch_failure = expose("urls.stage_fetch_failure")


def submit_discovered(links: Iterable[DiscoveredLinkReference]) -> DiscoverySubmissionResult:
    """Materialize link iterables before sending them to the host discovery pipeline."""
    return _submit_discovered(tuple(links))


async def _submit_discovered_async(links: Iterable[DiscoveredLinkReference]) -> DiscoverySubmissionResult:
    return await _submit_discovered.aio(tuple(links))

__all__ = [
    "resolve_apex", "submit", "submit_many", "submit_discovered", "get_states",
    "update_scores", "suppress", "unsuppress", "stage_page_prediction",
    "stage_fetch_observation", "stage_fetch_failure",
]
