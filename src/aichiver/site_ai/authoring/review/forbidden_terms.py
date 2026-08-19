"""Site-local terms used to keep candidate knowledge model-safe."""

from __future__ import annotations

from typing import Any

from aichiver.site_ai.authoring.inputs import AuthoringTopicContext

_GENERIC_HOST_LABELS = frozenset(
    {
        "api",
        "app",
        "blog",
        "co",
        "com",
        "example",
        "forum",
        "forums",
        "io",
        "localhost",
        "net",
        "news",
        "org",
        "search",
        "shop",
        "site",
        "store",
        "test",
        "web",
        "www",
    }
)


def candidate_knowledge_forbidden_terms(context: Any) -> tuple[str, ...]:
    """Return current-site terms for leak checks without exposing them in errors."""

    hostname = (
        str(getattr(context, "apex_hostname", "") or "").strip().casefold().strip(".")
    )
    terms = {hostname} if hostname else set()
    for label in hostname.split("."):
        normalized = label.strip()
        if len(normalized) >= 4 and normalized not in _GENERIC_HOST_LABELS:
            terms.add(normalized)

    topic_context = getattr(context, "authoring_topic_context", None)
    if isinstance(topic_context, AuthoringTopicContext):
        terms.update(
            value.casefold()
            for value in topic_context.forbidden_terms
            if value.strip()
        )
    return tuple(sorted(terms))


__all__ = ["candidate_knowledge_forbidden_terms"]
