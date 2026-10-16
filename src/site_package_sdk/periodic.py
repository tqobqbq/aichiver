"""Create and control the current package's periodic tasks."""

from .rpc import expose

register = expose("periodic.register")
unregister = expose("periodic.unregister")
enable = expose("periodic.enable")
disable = expose("periodic.disable")

__all__ = ["register", "unregister", "enable", "disable"]
