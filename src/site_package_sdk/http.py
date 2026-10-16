"""HTTP requests using the host's shared transport and this call's cookies."""

from .rpc import expose

get = expose("http.get")
post = expose("http.post")
get_rate_limit = expose("http.get_rate_limit")
set_rate_limit = expose("http.set_rate_limit")

__all__ = ["get", "post", "get_rate_limit", "set_rate_limit"]
