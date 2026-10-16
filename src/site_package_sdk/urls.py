"""Submit discoveries, update URL state and record the selected GET's fetch facts."""

from .rpc import expose

submit = expose("urls.submit")
submit_many = expose("urls.submit_many")
submit_discovered_html = expose("urls.submit_discovered_html")
get_states = expose("urls.get_states")
update_scores = expose("urls.update_scores")
suppress = expose("urls.suppress")
unsuppress = expose("urls.unsuppress")
stage_page_reward_observation = expose("urls.stage_page_reward_observation")
stage_fetch_observation = expose("urls.stage_fetch_observation")
stage_fetch_failure = expose("urls.stage_fetch_failure")

__all__ = [
    "submit", "submit_many", "submit_discovered_html", "get_states",
    "update_scores", "suppress", "unsuppress", "stage_page_reward_observation",
    "stage_fetch_observation", "stage_fetch_failure",
]
