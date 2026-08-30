from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import tldextract

from aichiver.settings import get_settings

_PSL_EXTRACTOR = None


def _configured_psl_snapshot_path() -> str:
    return str(get_settings().public_suffix_list_path or "").strip()


def _public_suffix_extractor():
    global _PSL_EXTRACTOR
    if _PSL_EXTRACTOR is not None:
        return _PSL_EXTRACTOR

    settings = get_settings()
    snapshot_path = _configured_psl_snapshot_path()
    snapshot_available = (
        bool(snapshot_path) and Path(snapshot_path).expanduser().is_file()
    )
    if snapshot_available:
        suffix_urls = (Path(snapshot_path).expanduser().resolve().as_uri(),)
    elif snapshot_path or settings.tldextract_offline:
        suffix_urls = ()
    else:
        suffix_urls = ("https://publicsuffix.org/list/public_suffix_list.dat",)
    _PSL_EXTRACTOR = tldextract.TLDExtract(
        include_psl_private_domains=True,
        suffix_list_urls=suffix_urls,
        fallback_to_snapshot=not snapshot_available,
    )
    return _PSL_EXTRACTOR


def extract_apex_domain(url: str) -> str:
    """Return the registered (public-suffix-aware) apex domain for ``url``.

    For HTTP(S) URLs with a hostname covered by the Mozilla Public Suffix List,
    this returns the eTLD+1 (e.g. ``forum.example.co.uk`` -> ``example.co.uk``,
    ``bar.github.io`` -> ``bar.github.io``). For IP addresses, ``localhost``,
    or hostnames not in the PSL, it falls back to the bare hostname so that
    frontier grouping still groups requests sensibly.
    """

    apex, _subdomain = _psl_components(url)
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
    apex, subdomain = _psl_components(url)
    if not apex:
        return host, None
    return apex, subdomain or None


def _psl_components(url: str) -> tuple[str, str | None]:
    result = _public_suffix_extractor()(_normalize_for_psl(url))
    return (
        (result.top_domain_under_public_suffix or "").lower(),
        (result.subdomain or "").lower() or None,
    )


def _normalize_for_psl(url: str) -> str:
    candidate = (url or "").strip()
    if not candidate or "://" in candidate:
        return candidate
    return "//" + candidate


def _bare_hostname(url: str) -> str:
    if not url:
        return ""
    candidate = url.strip()
    if not candidate:
        return ""
    # Only treat inputs with an explicit scheme or protocol-relative prefix as
    # URLs; arbitrary strings should not be coerced into hostnames.
    if "://" in candidate or candidate.startswith("//"):
        host = urlsplit(candidate).hostname
        return (host or "").strip().lower()
    return ""
