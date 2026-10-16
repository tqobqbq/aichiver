"""Ask the selected package's router whether a URL can be admitted."""

from .rpc import expose

can_admit_url = expose("packages.can_admit_url")

__all__ = ["can_admit_url"]
