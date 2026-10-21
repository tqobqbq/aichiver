from __future__ import annotations

import base64
import json
import keyword
import re
from dataclasses import dataclass
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from site_package_sdk.results import FrontendActionResult, JsonValue, RenderResult
from aichiver.api.deps import app_resources, db_session
from aichiver.api.origin import same_origin
from aichiver.api.request_body import read_bounded_request_body
from aichiver.config import get_settings
from aichiver.packages.contracts import (
    CallDeferred,
    PackageCallFailed,
    PackageCallTimedOut,
    PackageCellCrashed,
    PackageContractError,
    PackageDraining,
    PackageRevisionChanged,
    PackageUnavailable,
)
from aichiver.packages.frontend.materialize import FrontendReleaseError
from aichiver.packages.frontend.models import (
    FrontendCurrentUnavailable,
    FrontendNotFound,
    FrontendReleaseGone,
    FrontendRevisionChanged,
)
from aichiver.packages.frontend.service import FrontendRuntime
from aichiver.strict_json import strict_json_loads

router = APIRouter(tags=["site-ai-frontend"])


_ACTION_BODY_MAX_BYTES = 1 * 1024 * 1024
_HASHED_ASSET_RE = re.compile(r"(?:^|[._-])[0-9a-fA-F]{8,}(?:[._-]|$)")


@dataclass(frozen=True)
class FrontendActionRequest:
    action: str
    payload: JsonValue


def frontend_runtime(request: Request) -> FrontendRuntime:
    return app_resources(request).frontend_runtime


@router.post("/frontend/{name}/_rev/{package_revision}/_action")
async def frontend_action(
    name: str,
    package_revision: str,
    request: Request,
    db: Session = Depends(db_session),
    runtime: FrontendRuntime = Depends(frontend_runtime),
) -> JSONResponse:
    _require_action_origin(request)
    action_request = await _action_request(request)
    result = await _call_frontend(
        db, runtime, name, package_revision, action_request.action,
        {"payload": action_request.payload},
    )
    try:
        response = (
            JSONResponse(content=result.payload, status_code=result.status_code)
            if isinstance(result, FrontendActionResult)
            else JSONResponse(content=result)
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise HTTPException(status_code=500, detail="frontend_action_failed") from exc
    _action_headers(response)
    return response


@router.get("/frontend/{name}/_rev/{package_revision}/_read/{path:path}")
@router.head("/frontend/{name}/_rev/{package_revision}/_read/{path:path}", include_in_schema=False)
async def frontend_read(
    name: str,
    package_revision: str,
    path: str,
    request: Request,
    db: Session = Depends(db_session),
    runtime: FrontendRuntime = Depends(frontend_runtime),
) -> Response:
    """Serve local package data through frontend.read(path=..., query=...)."""
    result = await _call_frontend(
        db, runtime, name, package_revision, "read",
        {"path": path, "query": dict(request.query_params)}, read=True,
    )
    if not isinstance(result, RenderResult):
        raise HTTPException(status_code=500, detail="frontend_read_failed")
    response = Response(content=result.body, media_type=result.media_type, status_code=result.status_code)
    _action_headers(response)
    if request.method == "HEAD":
        response.body = b""
    return response


async def _call_frontend(
    db: Session, runtime: FrontendRuntime, name: str, package_revision: str,
    function_name: str, kwargs: dict, *, read: bool = False,
) -> object:
    try:
        release = await run_in_threadpool(
            runtime.resolve_action, db, name, package_revision
        )
    except FrontendRevisionChanged as exc:
        raise HTTPException(
            status_code=409,
            detail="frontend_revision_changed",
        ) from exc
    except FrontendCurrentUnavailable as exc:
        raise HTTPException(status_code=503, detail="frontend_unavailable") from exc

    try:
        result = await run_in_threadpool(
            runtime.package_runtime.call,
            release.package_id,
            "frontend",
            function_name,
            kwargs,
            expected_revision=release.revision,
        )
    except PackageRevisionChanged as exc:
        raise HTTPException(
            status_code=409,
            detail="frontend_revision_changed",
        ) from exc
    except (PackageDraining, PackageUnavailable) as exc:
        raise HTTPException(status_code=503, detail="frontend_unavailable") from exc
    except (PackageCallFailed, PackageContractError) as exc:
        raise HTTPException(status_code=500, detail="frontend_read_failed" if read else "frontend_action_failed") from exc
    except (PackageCellCrashed, PackageCallTimedOut) as exc:
        raise HTTPException(
            status_code=503,
            detail="frontend_unavailable" if read else "action_outcome_indeterminate",
        ) from exc
    if isinstance(result, CallDeferred):
        if read:
            return RenderResult(body=b"Script maintenance in progress.", media_type="text/plain", status_code=503)
        return FrontendActionResult(payload={"status": "maintenance", "route_state": result.state}, status_code=503)
    return result


@router.get("/frontend/{name}/_rev/{package_revision}")
@router.head(
    "/frontend/{name}/_rev/{package_revision}",
    include_in_schema=False,
)
def revision_frontend_root_without_slash(
    name: str,
    package_revision: str,
    request: Request,
    db: Session = Depends(db_session),
    runtime: FrontendRuntime = Depends(frontend_runtime),
) -> RedirectResponse:
    try:
        runtime.resolve_static(db, name, package_revision)
    except FrontendReleaseGone as exc:
        raise HTTPException(status_code=410, detail="frontend_release_gone") from exc
    except FrontendCurrentUnavailable as exc:
        raise HTTPException(status_code=503, detail="frontend_unavailable") from exc
    location = request.url.path + "/"
    query = request.scope.get("query_string", b"")
    if query:
        location += "?" + bytes(query).decode("ascii")
    response = RedirectResponse(location, status_code=307)
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/frontend/{name}/_rev/{package_revision}/{asset_path:path}")
@router.head(
    "/frontend/{name}/_rev/{package_revision}/{asset_path:path}",
    include_in_schema=False,
)
def revision_frontend_asset(
    name: str,
    package_revision: str,
    asset_path: str,
    request: Request,
    db: Session = Depends(db_session),
    runtime: FrontendRuntime = Depends(frontend_runtime),
) -> Response:
    try:
        release = runtime.resolve_static(db, name, package_revision)
        asset = runtime.resolve_asset(release, asset_path)
    except FrontendReleaseGone as exc:
        raise HTTPException(status_code=410, detail="frontend_release_gone") from exc
    except FrontendCurrentUnavailable as exc:
        raise HTTPException(status_code=503, detail="frontend_unavailable") from exc
    except (FileNotFoundError, FrontendReleaseError) as exc:
        raise HTTPException(status_code=404, detail="frontend_asset_not_found") from exc

    etag = _asset_etag(package_revision, asset.relative_path)
    headers = _static_headers(asset.relative_path, asset.spa_fallback)
    if release.package_id == 0 and release.revision == "deployment":
        # A deployment revision is constant across restarts; it cannot validate
        # cached bytes from a previous application deployment.
        headers["Cache-Control"] = "no-store"
    else:
        headers["ETag"] = etag
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
    headers["Content-Length"] = str(asset.size_bytes)
    try:
        content = b"" if request.method == "HEAD" else asset.path.read_bytes()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="frontend_asset_not_found") from exc
    return Response(
        content=content,
        media_type=asset.media_type,
        headers=headers,
    )


@router.get("/frontend/{name}")
@router.head("/frontend/{name}", include_in_schema=False)
@router.get("/frontend/{name}/")
@router.head("/frontend/{name}/", include_in_schema=False)
def current_frontend_root(
    name: str,
    request: Request,
    db: Session = Depends(db_session),
    runtime: FrontendRuntime = Depends(frontend_runtime),
) -> RedirectResponse:
    return _current_redirect(name, "", request, db, runtime)


@router.get("/frontend/{name}/{asset_path:path}")
@router.head(
    "/frontend/{name}/{asset_path:path}",
    include_in_schema=False,
)
def current_frontend_path(
    name: str,
    asset_path: str,
    request: Request,
    db: Session = Depends(db_session),
    runtime: FrontendRuntime = Depends(frontend_runtime),
) -> RedirectResponse:
    first = asset_path.strip("/").split("/", 1)[0]
    if first in {"_rev", "_action"}:
        raise HTTPException(status_code=404, detail="frontend_not_found")
    return _current_redirect(name, asset_path, request, db, runtime)


def _current_redirect(
    name: str,
    asset_path: str,
    request: Request,
    db: Session,
    runtime: FrontendRuntime,
) -> RedirectResponse:
    try:
        resolved = runtime.resolve_current(db, name)
    except FrontendNotFound as exc:
        raise HTTPException(status_code=404, detail="frontend_not_found") from exc
    except FrontendCurrentUnavailable as exc:
        raise HTTPException(status_code=503, detail="frontend_unavailable") from exc
    encoded_path = quote(asset_path.strip("/"), safe="/-._~")
    location = (
        f"/frontend/{quote(name, safe='-._~')}/_rev/" f"{resolved.revision}/"
    )
    if encoded_path:
        location += encoded_path
    query = request.scope.get("query_string", b"")
    if query:
        location += "?" + bytes(query).decode("ascii")
    response = RedirectResponse(location, status_code=307)
    response.headers["Cache-Control"] = "no-store"
    return response


async def _action_request(request: Request) -> FrontendActionRequest:
    content_type = request.headers.get("content-type", "")
    media_type, separator, parameters = content_type.partition(";")
    if media_type.strip().casefold() != "application/json":
        raise HTTPException(status_code=415, detail="application_json_required")
    if separator:
        parameter = parameters.strip().casefold().replace(" ", "")
        if parameter not in {"charset=utf-8", 'charset="utf-8"'}:
            raise HTTPException(status_code=415, detail="application_json_required")
    body = await read_bounded_request_body(
        request,
        maximum=_ACTION_BODY_MAX_BYTES,
        too_large_detail="frontend_action_body_too_large",
        invalid_content_length_detail="invalid_content_length",
    )
    try:
        value = strict_json_loads(body)
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
        RecursionError,
    ) as exc:
        raise HTTPException(
            status_code=400, detail="invalid_frontend_action_json"
        ) from exc
    if not isinstance(value, dict) or set(value) != {"action", "payload"}:
        raise HTTPException(status_code=400, detail="invalid_frontend_action_shape")
    try:
        parsed = FrontendActionRequest(value["action"], value["payload"])
        if (
            not isinstance(parsed.action, str)
            or not parsed.action.isidentifier()
            or parsed.action.startswith("_")
            or keyword.iskeyword(parsed.action)
            # frontend.read serves GET reads; an action of that name would run as a read.
            or parsed.action == "read"
        ):
            raise ValueError("action must name a public Python function")
        return parsed
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail="invalid_frontend_action_shape"
        ) from exc


def _require_action_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is None or not same_origin(origin, get_settings().app_origin):
        raise HTTPException(status_code=403, detail="frontend_action_origin_rejected")


def _asset_etag(package_revision: str, relative_path: str) -> str:
    """Use immutable revision/path identity directly instead of hashing bytes."""

    identity = f"{package_revision}\0{relative_path}".encode("utf-8")
    token = base64.urlsafe_b64encode(identity).decode("ascii").rstrip("=")
    return f'"{token}"'


def _static_headers(relative_path: str, spa_fallback: bool) -> dict[str, str]:
    filename = relative_path.rsplit("/", 1)[-1]
    if relative_path.endswith(".html") or spa_fallback:
        cache_control = "no-cache"
    elif _HASHED_ASSET_RE.search(filename):
        cache_control = "public, max-age=31536000, immutable"
    else:
        cache_control = "public, max-age=3600"
    headers = _security_headers()
    headers["Cache-Control"] = cache_control
    return headers


def _action_headers(response: Response) -> None:
    response.headers.update(_security_headers())
    response.headers["Cache-Control"] = "no-store"


def _security_headers() -> dict[str, str]:
    return {
        "Content-Security-Policy": (
            "default-src 'self'; base-uri 'self'; object-src 'none'; "
            "frame-ancestors 'self'; form-action 'self'; connect-src 'self'; "
            "img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'"
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Resource-Policy": "same-origin",
    }


__all__ = ["frontend_runtime", "router"]
