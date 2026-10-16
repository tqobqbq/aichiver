"""Read and store captures and artifact bytes through the host's archive resources."""

from .rpc import expose

store_response = expose("archive.store_response")
store_response_if_changed = expose("archive.store_response_if_changed")
capture = expose("archive.capture")
read = expose("archive.read")
store_artifact = expose("archive.store_artifact")
read_artifact = expose("archive.read_artifact")

__all__ = ["store_response", "store_response_if_changed", "capture", "read", "store_artifact", "read_artifact"]
