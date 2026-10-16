"""Match a URL against the host's current blacklist."""

from .rpc import expose

matches = expose("url_blacklist.matches")

__all__ = ["matches"]
