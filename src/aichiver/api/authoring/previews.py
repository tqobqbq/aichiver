"""Review-only frontend sessions, proxied through the existing console address."""
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from aichiver.api.deps import app_resources, db_session
from aichiver.api.packages.dependencies import console_errors, console_service
from aichiver.api.packages.schemas import CandidateRevision, JobId
from aichiver.api.request_body import read_bounded_request_body
from aichiver.authoring.review_preview import preview_base
from aichiver.authoring.state import STATE_AWAITING_REVIEW, WorkflowConflict
from aichiver.db.apex_identity import apex_hostnames
from aichiver.packages.contract import read_frontend_registration
from aichiver.packages.console.service import SiteAiConsoleService
from aichiver.packages.layout import is_canonical_relative_path

router = APIRouter()


class PreviewRequest(BaseModel):
    candidate_commit_oid: str = Field(pattern=r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
    expected_review_epoch: int = Field(strict=True, gt=0)
    revalidate: bool = False


def _candidate(service, db, job_id, commit, epoch=None):
    row = service._require_candidate(db, job_id, commit)
    if row.state != STATE_AWAITING_REVIEW or (epoch is not None and row.claim_epoch != epoch):
        raise WorkflowConflict("candidate review changed; reload before opening its preview")
    return row


@router.get("/jobs/{job_id}/candidate/preview")
def preview_status(job_id: JobId, candidate_commit_oid: CandidateRevision, request: Request,
                   db: Session = Depends(db_session), service=Depends(console_service)) -> dict:
    with console_errors():
        row = _candidate(service, db, job_id, candidate_commit_oid)
        source = service._candidate_source(db, job_id, candidate_commit_oid)
        registration = read_frontend_registration(source)
        status = app_resources(request).candidate_previews.status(job_id, candidate_commit_oid, epoch=row.claim_epoch)
        return {**status, "frontend_name": None if registration is None else registration.name}


@router.post("/jobs/{job_id}/candidate/preview", status_code=202)
def start_preview(job_id: JobId, payload: PreviewRequest, request: Request,
                  db: Session = Depends(db_session), service=Depends(console_service)) -> dict:
    with console_errors():
        row = _candidate(service, db, job_id, payload.candidate_commit_oid, payload.expected_review_epoch)
        source = service._candidate_source(db, job_id, payload.candidate_commit_oid)
        registration = read_frontend_registration(source)
        if registration is None:
            raise WorkflowConflict("candidate has no registered frontend")
        identities = ([row.apex_domain_id] if row.apex_domain_id is not None else []) + [
            item["apex_domain_id"] for item in row.apex_bindings or ()]
        apexes = apex_hostnames(db, identities)
        package_id = row.target_package_id
        db.rollback()
        status = app_resources(request).candidate_previews.start(
            job_id=job_id, commit=payload.candidate_commit_oid, epoch=payload.expected_review_epoch,
            package_id=package_id, apexes=apexes,
            revalidate=payload.revalidate,
        )
        return {**status, "frontend_name": registration.name}


@router.delete("/jobs/{job_id}/candidate/preview")
def stop_preview(job_id: JobId, candidate_commit_oid: CandidateRevision, request: Request,
                 db: Session = Depends(db_session), service=Depends(console_service)) -> dict:
    with console_errors():
        _candidate(service, db, job_id, candidate_commit_oid)
        return app_resources(request).candidate_previews.stop(job_id, candidate_commit_oid)


def preview_headers(request: Request, base: str) -> dict[str, str]:
    origin = str(request.base_url).rstrip("/")
    assets = origin + base
    return {
        "Content-Security-Policy": (
            "sandbox allow-scripts allow-forms allow-downloads allow-popups; default-src 'none'; "
            f"script-src {assets}; style-src 'unsafe-inline' {assets}; "
            f"img-src data: blob: {assets}; media-src blob: {assets}; font-src data: {assets}; "
            f"connect-src {assets}; frame-src {assets}; form-action {assets}; "
            f"base-uri {assets}; object-src 'none'"
        ),
        "Access-Control-Allow-Origin": "*", "Cross-Origin-Resource-Policy": "cross-origin",
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
    }


@router.api_route("/jobs/{job_id}/candidate/preview/{commit}/{path:path}", methods=["GET", "HEAD", "POST"])
async def preview_frontend(job_id: JobId, commit: str, path: str, request: Request,
                           db: Session = Depends(db_session),
                           service: SiteAiConsoleService = Depends(console_service)) -> Response:
    if path and not is_canonical_relative_path(path):
        raise HTTPException(404, "preview asset not found")

    def resolve():
        with console_errors():
            try:
                row = _candidate(service, db, job_id, commit)
                return app_resources(request).candidate_previews.upstream(job_id, commit, epoch=row.claim_epoch)
            finally:
                db.rollback()

    upstream = await run_in_threadpool(resolve)
    body = await read_bounded_request_body(request, maximum=1024 * 1024,
                                           too_large_detail="frontend_action_body_too_large")
    headers = {"Origin": str(httpx.URL(upstream).copy_with(path="/", query=None)).rstrip("/")}
    if request.headers.get("content-type"):
        headers["Content-Type"] = request.headers["content-type"]
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(1205, connect=5)) as client:
            response = await client.request(request.method, upstream + quote(path, safe="/"),
                                            params=request.query_params, content=body, headers=headers)
    except httpx.HTTPError as exc:
        raise HTTPException(503, "preview_action_outcome_indeterminate" if request.method == "POST"
                            else "preview worker is unavailable") from exc
    forwarded = {key: response.headers[key] for key in ("content-type", "content-disposition") if key in response.headers}
    return Response(content=response.content, status_code=response.status_code,
                    headers={**forwarded, **preview_headers(request, preview_base(job_id, commit))})
