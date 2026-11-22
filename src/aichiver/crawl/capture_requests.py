"""Persist full explicit requests and execute each only after its route is ready."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from site_package_sdk import ProcessUrlRequest
from aichiver.crawl.processing import FETCH_FACTS, process_result, processing_outcome, write_processing_facts
from aichiver.db.models import ApexBlacklistEntry, ApexDomain, CaptureRequest, FullDomain, GetUrlState, SiteAiPackage
from aichiver.db.url_persistence import get_or_create_post_url, get_or_create_url
from aichiver.packages.contracts import (
    CallDeferred, CallObservations, HostProcessingError, PackageCallFailed,
    PackageCallTimedOut, PackageContractError, PackageRuntimeError, PackageSettlementFailed,
)
from aichiver.packages.routing import APEX_NOT_BLACKLISTED, APEX_PROCESSABLE
from aichiver.packages.runtime import PackageRuntime
from aichiver.url_identity import canonical_wire_url


class CaptureRequestRunner:
    def __init__(self, package_runtime: PackageRuntime) -> None:
        self.runtime = package_runtime

    def submit(self, db: Session, *, url: str, method: str = "GET", body: bytes = b"",
               content_type: str | None = None, proxy_url: str | None = None,
               max_seconds: float = 300.0) -> int:
        url = canonical_wire_url(url)
        if method not in {"GET", "POST"} or (method == "GET" and (body or content_type is not None)):
            raise ValueError("GET capture cannot include a request body or Content-Type")
        identity = (get_or_create_url(db, url) if method == "GET" else
                    get_or_create_post_url(db, url, request_content_type=content_type or "application/octet-stream"))
        request = CaptureRequest(url=url, url_id=identity.id, full_domain_id=identity.full_domain_id,
                                 method=method, body=body, content_type=content_type,
                                 proxy_url=proxy_url, max_seconds=max_seconds, state="pending")
        db.add(request)
        db.flush()
        identity = request.id
        db.commit()
        return identity

    def recover(self, db: Session) -> None:
        # A crash may have happened after sending a POST. Never replay it on
        # speculation; only calls proven not to have started return to pending.
        db.execute(update(CaptureRequest).where(CaptureRequest.state == "running").values(
            state="indeterminate", error="Application stopped before recording the execution outcome.",
        ))
        db.commit()

    def run_next_due(self, db: Session) -> dict | None:
        identity = db.scalar(select(CaptureRequest.id)
            .join(FullDomain, FullDomain.id == CaptureRequest.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .join(SiteAiPackage, SiteAiPackage.id == ApexDomain.site_ai_package_id)
            .where(CaptureRequest.state == "pending", or_(~APEX_NOT_BLACKLISTED, and_(
                APEX_PROCESSABLE, or_(CaptureRequest.next_attempt_at.is_(None),
                                     CaptureRequest.next_attempt_at <= datetime.now(UTC)),
            )))
            .order_by(CaptureRequest.id).limit(1))
        db.rollback()
        return None if identity is None else self.execute(db, identity, propagate=False)

    def execute(self, db: Session, identity: int, *, propagate: bool = True,
                deadline_monotonic: float | None = None) -> dict:
        saved = db.scalar(select(CaptureRequest).where(CaptureRequest.id == identity)
                          .with_for_update().execution_options(populate_existing=True))
        if saved.state != "pending":
            result = request_status(saved)
            db.rollback()
            return result
        apex = db.execute(select(ApexDomain.id, ApexDomain.apex_hostname, ApexDomain.site_ai_package_id)
                          .join(FullDomain, FullDomain.apex_domain_id == ApexDomain.id)
                          .where(FullDomain.id == saved.full_domain_id)).one()
        if db.get(ApexBlacklistEntry, apex.id) is not None:
            saved.state, saved.next_attempt_at, saved.error = "completed", None, None
            saved.result = {"status": "skipped", "reason_code": "runtime-blacklist"}
            result = request_status(saved)
            db.commit()
            return result
        if saved.next_attempt_at is not None and saved.next_attempt_at > datetime.now(UTC):
            result = request_status(saved)
            db.rollback()
            return result
        request = ProcessUrlRequest(
            url=saved.url, url_id=saved.url_id, apex_domain_id=apex.id, apex_hostname=apex.apex_hostname,
            method=saved.method, body=saved.body, content_type=saved.content_type, proxy_url=saved.proxy_url,
        )
        baseline = (db.execute(select(*FETCH_FACTS).where(GetUrlState.url_id == request.url_id)).one()
                    if request.method == "GET" else None)
        timeout = saved.max_seconds
        saved.state, saved.result, saved.error, saved.next_attempt_at = "running", None, None, None
        db.commit()
        observations = CallObservations()
        failure = None
        next_attempt = None
        error_kind = None
        settle_status = None
        try:
            result = self.runtime.call(apex.site_ai_package_id, "router", "process_url",
                                       {"request": request},
                                       url=request.url, timeout=timeout, deadline_monotonic=deadline_monotonic,
                                       observations=observations)
            if isinstance(result, CallDeferred):
                state, payload = "pending", {"status": "pending", "route_state": result.state}
            else:
                payload = process_result(result)
                settle_status, error_kind = processing_outcome(result, observations)
                state = "failed" if result.outcome == "failed" else "completed"
                if result.outcome == "deferred":
                    state, payload["status"] = "pending", "pending"
                    # ProjectSecond stores whole seconds; round up, never retry early.
                    next_attempt = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=result.retry_after_seconds + 1)
        except Exception as exc:
            # An unconfirmed network/process failure never automatically replays a POST.
            failure = exc
            settle_status, error_kind = processing_outcome(exc, observations)
            state, payload = "failed", {
                "status": "settlement_failed" if settle_status is None else "failed",
                "failure_kind": (
                    "timeout" if isinstance(exc, PackageCallTimedOut)
                    else "script" if isinstance(exc, (PackageCallFailed, PackageContractError))
                    else "host" if isinstance(exc, (PackageRuntimeError, HostProcessingError))
                    else "unexpected"
                ),
                "error": f"{type(exc).__name__}: {exc}"[:2000],
            }
            if settle_status == "cancelled" and not observations.started:
                state, payload = "pending", {"status": "pending", "reason_code": "not_started"}
                failure = None
        if settle_status is not None:
            try:
                job_id = write_processing_facts(
                    db, request, baseline, status=settle_status, observations=observations,
                    error_kind=error_kind,
                )
                if job_id is not None:
                    payload["automatic_authoring_job_id"] = job_id
            except Exception as exc:
                db.rollback()
                failure = PackageSettlementFailed(f"failed to settle URL processing: {exc}")
                state, next_attempt = "failed", None
                payload = {"status": "settlement_failed", "error": str(failure)[:2000]}
        db.execute(update(CaptureRequest).where(CaptureRequest.id == identity).values(
            state=state, result=payload, error=payload.get("error") or payload.get("error_kind"),
            next_attempt_at=next_attempt,
        ))
        db.commit()
        if failure is not None and propagate:
            raise failure
        return {**payload, "request_id": identity, "url": request.url}


def request_status(request: CaptureRequest) -> dict:
    return {**(request.result or {}), "request_id": request.id, "url": request.url,
            "method": request.method,
            "status": (request.result or {}).get("status", request.state),
            "state": request.state, "error": request.error}
