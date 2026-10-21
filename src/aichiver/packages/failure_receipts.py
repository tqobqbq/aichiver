"""Failed acquisition facts committed independently of package business stages."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import update
from sqlalchemy.orm import Session

from site_package_sdk import CaptureRef, FetchRequest, FetchedResponse
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.writer import CaptureWriter
from aichiver.db.enums import GetUrlErrorKind
from aichiver.db.models import ApexDomain, GetCapture, PostCapture
from aichiver.db.url_persistence import get_or_create_full_domains
from aichiver.url_identity import url_identity


@dataclass(frozen=True, slots=True)
class FailureReceipt:
    request: FetchRequest
    error_kind: GetUrlErrorKind
    error_message: str | None
    response: FetchedResponse | None
    finished_at: datetime
    capture: CaptureRef | None = None


def persist_failure_receipts(
    session_factory: Callable[[], Session], *, storage: LocalArtifactStorage,
    receipts: Sequence[FailureReceipt],
) -> None:
    """One owner, one transaction, no retry: each receipt appends and counts once."""
    ordered = sorted(receipts, key=lambda receipt: url_identity(receipt.request.url).lock_order)
    with session_factory() as db:
        identities = [url_identity(receipt.request.url) for receipt in ordered]
        get_or_create_full_domains(db, identities)
        writer = CaptureWriter(db, storage=storage)
        for receipt, identity in zip(ordered, identities, strict=True):
            # Take apex locks before CaptureWriter takes URL/state locks.
            db.execute(update(ApexDomain).where(ApexDomain.apex_hostname == identity.apex_hostname).values(
                failure_count=ApexDomain.failure_count + 1,
            ))
            # A newly archived response can fail in a later parsing/business stage.
            # Keep that attempt's identity and bytes; never mutate a reused old Capture.
            saved = None if receipt.capture is None else db.get(
                GetCapture if receipt.capture.kind == "get" else PostCapture,
                receipt.capture.id, with_for_update=True,
            )
            if saved is not None:
                saved.error_kind = receipt.error_kind
                saved.error_message = receipt.error_message
            else:
                writer.store_failure(
                    receipt.request, error_kind=receipt.error_kind, error_message=receipt.error_message,
                    response=receipt.response, finished_at=receipt.finished_at,
                )
        db.commit()
