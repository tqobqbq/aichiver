"""Submit discoveries, update URL state and record the selected GET's fetch facts."""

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
