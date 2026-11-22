"""Capture fetched responses and read archived bytes through the current host call.

``store(response, if_changed=False)`` keeps the original FetchedResponse body
unchanged (encoding metadata lives in the internal Content-Type identity) and returns
ArchiveStoreResult(capture, created); ``if_changed=True`` reuses the latest Capture of
the same request when its normalized bytes, Content-Type, status and final URL match.
HTTP fetching and parsing do not require Capture storage. When retaining a source
response, archive before decoding or analysis: each archive call commits before
returning, so a later failure keeps it. Whole-response equality does not deduplicate
unchanged fields inside changed bodies. Call archive APIs outside SQL-only
db.transaction(); validation and lifecycle use their documented enclosing transaction.
``read(url=..., capture=CaptureRef)`` returns the original bytes
and metadata (``decoded_body()`` for parsing); a failed Capture can have no body and is
never a successful empty response.

``stage_failure(request, error_kind=..., error_message=..., response=...)`` durably
records one failed attempt with the actual FetchRequest, a canonical error_kind and the
actual response (FetchError.partial_response) when one arrived; None means no response,
unlike an observed empty body. Report each attempt once: the host annotates the Capture
this call created for it, otherwise creates a failed Capture, never alters a reused
historical success, and counts the attempt once against its apex. Rollback-only
validation and lifecycle calls keep no failure receipts.

``store_artifact(data)`` keeps deduplicated bytes and returns their Artifact ID;
``read_artifact(artifact_id)`` returns them without network access or a Capture. Keep
identity, media type and acquisition facts in package tables. Retained Captures and
Artifacts also serve as trial fixtures. HTTP and browser responses carry their
acquisition time, which ``with_content`` preserves; a synthetic response defaults to its
construction time and zero duration.
"""

from __future__ import annotations

from .rpc import expose

store = expose("archive.store")
read = expose("archive.read")
store_artifact = expose("archive.store_artifact")
read_artifact = expose("archive.read_artifact")
stage_failure = expose("archive.stage_failure")


__all__ = ["store", "read", "store_artifact", "read_artifact", "stage_failure"]
