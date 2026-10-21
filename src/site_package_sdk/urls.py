"""Submit discoveries, update URL state and record the selected GET's fetch facts.

``submit``/``submit_many`` take UrlCandidate records and return UrlSubmissionResult
(outcome, canonical_url, url_id); each target URL's package admits it, and a candidate
under validation is not routed yet. ``submit_discovered_html`` runs the complete default
HTML discovery (deduplication, admission, learning and persistence) for
HtmlLinkReference items in one stage. Score updates use ``get_states`` and
``update_scores(expected_score_version=...)``; on UrlScoreConflict use its current
state. Scores or links placed in a return value submit nothing.

``stage_fetch_observation(response)`` is only for an actual GET of the selected
canonical URL; never relabel an API or child response. ``stage_fetch_failure(url,
failure)`` records that GET's transport failure, not parsing, quota or cancellation.
"""

from collections.abc import Iterable

from .rpc import expose
from .state import DiscoverySubmissionResult, HtmlLinkReference

submit = expose("urls.submit")
submit_many = expose("urls.submit_many")
_submit_discovered_html = expose("urls.submit_discovered_html")
get_states = expose("urls.get_states")
update_scores = expose("urls.update_scores")
suppress = expose("urls.suppress")
unsuppress = expose("urls.unsuppress")
stage_page_reward_observation = expose("urls.stage_page_reward_observation")
stage_fetch_observation = expose("urls.stage_fetch_observation")
stage_fetch_failure = expose("urls.stage_fetch_failure")


def submit_discovered_html(links: Iterable[HtmlLinkReference]) -> DiscoverySubmissionResult:
    """Materialize link iterables before sending them to the host discovery pipeline."""
    return _submit_discovered_html(tuple(links))

__all__ = [
    "submit", "submit_many", "submit_discovered_html", "get_states",
    "update_scores", "suppress", "unsuppress", "stage_page_reward_observation",
    "stage_fetch_observation", "stage_fetch_failure",
]
