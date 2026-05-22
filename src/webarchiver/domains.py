from __future__ import annotations

from urllib.parse import urlparse, urlsplit

from webarchiver.scheduler.url_identity import (
    apex_components,
    canonical_frontier_key,
    registered_domain,
)


def extract_apex_domain(url: str) -> str:
    """Return the registered (public-suffix-aware) apex domain for ``url``.

    For HTTP(S) URLs with a hostname covered by the Mozilla Public Suffix List,
    this returns the eTLD+1 (e.g. ``forum.example.co.uk`` -> ``example.co.uk``,
    ``bar.github.io`` -> ``bar.github.io``). For IP addresses, ``localhost``,
    or hostnames not in the PSL, it falls back to the bare hostname so that
    host budget aggregation still groups requests sensibly.
    """

    apex = registered_domain(url)
    if apex:
        return apex
    return _bare_hostname(url)


def extract_domain_parts(url: str) -> tuple[str | None, str | None]:
    """Return ``(apex_domain, subdomain_or_none)`` for ``url``.

    The apex uses public-suffix-aware extraction; the subdomain is the prefix
    of the FQDN that lies above the apex (for example ``forum.example.co.uk``
    yields ``("example.co.uk", "forum")``).
    """

    host = _bare_hostname(url)
    if not host:
        return None, None
    apex, subdomain = apex_components(url)
    if not apex:
        return host, None
    return apex, subdomain or None


def _bare_hostname(url: str) -> str:
    if not url:
        return ""
    candidate = url.strip()
    if not candidate:
        return ""
    # Only treat inputs with an explicit scheme or protocol-relative prefix as
    # URLs; arbitrary strings should not be coerced into hostnames.
    if "://" in candidate or candidate.startswith("//"):
        host = urlparse(candidate).hostname or urlsplit(candidate).hostname
        return (host or "").strip().lower()
    return ""
