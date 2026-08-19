from __future__ import annotations


HIGH_THROUGHPUT_SEQUENCE_CACHE = 1024
DEFAULT_SEQUENCE_CACHE = 1

# PostgreSQL sequences are deliberately limited to ordinary surrogate IDs.
# The two high-throughput identities have enough capacity for a per-session
# cache; every narrower or low-rate sequence stays at PostgreSQL's cache of 1
# so process churn cannot waste a material share of its finite ID space.
SEQUENCE_CACHE_BY_COLUMN = {
    "apex_domains.id": DEFAULT_SEQUENCE_CACHE,
    "artifact_files.id": DEFAULT_SEQUENCE_CACHE,
    "content_type_codes.id": DEFAULT_SEQUENCE_CACHE,
    "crawl_plans.id": DEFAULT_SEQUENCE_CACHE,
    "full_domains.id": DEFAULT_SEQUENCE_CACHE,
    "get_urls.id": HIGH_THROUGHPUT_SEQUENCE_CACHE,
    "human_labels.id": DEFAULT_SEQUENCE_CACHE,
    "llm_jobs.id": DEFAULT_SEQUENCE_CACHE,
    "post_urls.id": HIGH_THROUGHPUT_SEQUENCE_CACHE,
    "proxy_endpoints.id": DEFAULT_SEQUENCE_CACHE,
    "site_ai_packages.id": DEFAULT_SEQUENCE_CACHE,
    "topic_page_labels.id": DEFAULT_SEQUENCE_CACHE,
    "topic_term_candidates.id": DEFAULT_SEQUENCE_CACHE,
    "url_blacklist_rules.id": DEFAULT_SEQUENCE_CACHE,
}

CACHED_IDENTITY_COLUMNS = frozenset(
    column
    for column, cache in SEQUENCE_CACHE_BY_COLUMN.items()
    if cache == HIGH_THROUGHPUT_SEQUENCE_CACHE
)

EXPLICIT_ID_COLUMNS_WITHOUT_SEQUENCE = frozenset(
    {
        "artifacts.id",
        "get_captures.id",
        "get_url_states.url_id",
        "post_captures.id",
        "sweep_state.id",
    }
)


__all__ = [
    "CACHED_IDENTITY_COLUMNS",
    "DEFAULT_SEQUENCE_CACHE",
    "EXPLICIT_ID_COLUMNS_WITHOUT_SEQUENCE",
    "HIGH_THROUGHPUT_SEQUENCE_CACHE",
    "SEQUENCE_CACHE_BY_COLUMN",
]
