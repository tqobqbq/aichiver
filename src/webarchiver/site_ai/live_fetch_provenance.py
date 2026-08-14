"""Capability-scoped URL provenance for Site-AI live exploration.

The model may name arbitrary strings, so only host-owned entry URLs and URLs
observed in successful responses can admit a later cross-apex request.  The
state stores canonical, exact HTTP(S) identities and never treats headers,
free-form response text, or URL-shaped model arguments as evidence.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from threading import Lock

from webarchiver.capture.global_politeness import canonical_apex_hostname
from webarchiver.url_identity import canonical_wire_url


LIVE_FETCH_PROVENANCE_MAX_ENTRY_URLS = 64
LIVE_FETCH_PROVENANCE_MAX_URLS = 2048


@dataclass(slots=True)
class LiveFetchProvenance:
    """One isolated authoring capability's exact cross-apex admissions."""

    target_apex: str
    _admitted_urls: set[str] = field(default_factory=set, repr=False)
    _lock: Lock = field(default_factory=Lock, repr=False)

    @classmethod
    def create(
        cls,
        *,
        apex_hostname: str,
        entry_urls: Sequence[str] = (),
    ) -> LiveFetchProvenance:
        if type(apex_hostname) is not str or not apex_hostname.strip():
            raise ValueError("live-fetch provenance requires an apex hostname")
        if isinstance(entry_urls, (str, bytes)) or not isinstance(
            entry_urls, Sequence
        ):
            raise TypeError("live-fetch entry URLs must be a sequence")
        if len(entry_urls) > LIVE_FETCH_PROVENANCE_MAX_ENTRY_URLS:
            raise ValueError("live-fetch entry URL limit exceeded")
        try:
            target_url = canonical_wire_url(f"https://{apex_hostname.strip()}/")
            target_apex = canonical_apex_hostname(target_url)
        except (TypeError, ValueError) as exc:
            raise ValueError("live-fetch provenance apex hostname is invalid") from exc

        admitted: set[str] = set()
        for value in entry_urls:
            if type(value) is not str:
                raise TypeError("live-fetch entry URLs must contain strings")
            try:
                admitted.add(canonical_wire_url(value))
            except ValueError as exc:
                raise ValueError("live-fetch entry URL is invalid") from exc
        return cls(target_apex=target_apex, _admitted_urls=admitted)

    def canonicalize(self, value: str) -> str:
        """Return one safe exact identity without publishing it as evidence."""

        return canonical_wire_url(value)

    def admits(self, canonical_url: str) -> bool:
        """Allow same-apex exploration or an exact previously admitted URL."""

        try:
            apex = canonical_apex_hostname(canonical_url)
        except (TypeError, ValueError):
            return False
        if apex == self.target_apex:
            return True
        with self._lock:
            return canonical_url in self._admitted_urls

    def publish(self, urls: Iterable[str]) -> None:
        """Publish bounded host-observed facts; malformed values are ignored."""

        canonical: list[str] = []
        for value in urls:
            if type(value) is not str:
                continue
            try:
                candidate = canonical_wire_url(value)
            except ValueError:
                continue
            canonical.append(candidate)
            if len(canonical) >= LIVE_FETCH_PROVENANCE_MAX_URLS:
                break
        with self._lock:
            remaining = LIVE_FETCH_PROVENANCE_MAX_URLS - len(self._admitted_urls)
            if remaining <= 0:
                return
            for candidate in canonical:
                if candidate in self._admitted_urls:
                    continue
                self._admitted_urls.add(candidate)
                remaining -= 1
                if remaining <= 0:
                    return


__all__ = [
    "LIVE_FETCH_PROVENANCE_MAX_ENTRY_URLS",
    "LIVE_FETCH_PROVENANCE_MAX_URLS",
    "LiveFetchProvenance",
]
