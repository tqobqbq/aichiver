"""Create and control the current package's periodic tasks."""

from .rpc import expose

register = expose("periodic.register")
get = expose("periodic.get")
list = expose("periodic.list")
unregister = expose("periodic.unregister")
enable = expose("periodic.enable")
disable = expose("periodic.disable")

__all__ = ["get", "list", "register", "unregister", "enable", "disable"]
