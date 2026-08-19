from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.orm import Session

from site_package_sdk import FrontendActionRequest
from aichiver.api.deps import db_session
from aichiver.settings import get_settings
from aichiver.site_ai.runtime.frontend.service import (
    FrontendActionFailed,
    FrontendActionOutcomeIndeterminate,
    FrontendAssetNotFoundError,
    FrontendNotFoundError,
    FrontendReleaseGoneError,
    FrontendRevisionChangedError,
    FrontendRuntime,
    FrontendUnavailableError,
)

router = APIRouter(tags=["site-ai-frontend"])
_ACTION_BODY_MAX_BYTES = 1 * 1024 * 1024
_HASHED_ASSET_RE = re.compile(r"(?:^|[._-])[0-9a-fA-F]{8,}(?:[._-]|$)")


def frontend_runtime(request: Request) -> FrontendRuntime:
    runtime = getattr(request.app.state, "site_ai_frontend", None)
    if not isinstance(runtime, FrontendRuntime):
        raise HTTPException(status_code=503, detail="frontend_unavailable")
    return runtime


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
    try:
        manifest = runtime.resolve_action(db, name, package_revision)
    except FrontendRevisionChangedError as exc:
        raise HTTPException(
            status_code=409,
            detail="frontend_revision_changed",
        ) from exc
    except FrontendReleaseGoneError as exc:
        raise HTTPException(status_code=410, detail="frontend_release_gone") from exc
    except FrontendNotFoundError as exc:
        raise HTTPException(status_code=410, detail="frontend_release_gone") from exc
    except FrontendUnavailableError as exc:
        raise HTTPException(status_code=503, detail="frontend_unavailable") from exc

    try:
        result = runtime.run_action(manifest, action_request)
    except FrontendRevisionChangedError as exc:
        raise HTTPException(
            status_code=409,
            detail="frontend_revision_changed",
        ) from exc
    except FrontendReleaseGoneError as exc:
        raise HTTPException(status_code=410, detail="frontend_release_gone") from exc
    except FrontendUnavailableError as exc:
        raise HTTPException(status_code=503, detail="frontend_unavailable") from exc
    except FrontendActionFailed as exc:
        raise HTTPException(status_code=500, detail="frontend_action_failed") from exc
    except FrontendActionOutcomeIndeterminate as exc:
        raise HTTPException(
            status_code=503,
            detail="action_outcome_indeterminate",
        ) from exc
    response = JSONResponse(content=result.payload, status_code=result.status_code)
    _action_headers(response)
    return response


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
    except FrontendReleaseGoneError as exc:
        raise HTTPException(status_code=410, detail="frontend_release_gone") from exc
    except FrontendUnavailableError as exc:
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
        manifest = runtime.resolve_static(db, name, package_revision)
        asset = runtime.read_asset(manifest, asset_path)
    except FrontendReleaseGoneError as exc:
        raise HTTPException(status_code=410, detail="frontend_release_gone") from exc
    except FrontendUnavailableError as exc:
        raise HTTPException(status_code=503, detail="frontend_unavailable") from exc
    except FrontendAssetNotFoundError as exc:
        raise HTTPException(status_code=404, detail="frontend_asset_not_found") from exc

    etag = f'"{hashlib.sha256(asset.content).hexdigest()}"'
    headers = _static_headers(asset.relative_path, asset.spa_fallback)
    headers["ETag"] = etag
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    headers["Content-Length"] = str(len(asset.content))
    return Response(
        content=b"" if request.method == "HEAD" else asset.content,
        media_type=asset.media_type,
        headers=headers,
    )


@router.get("/frontend/{name}")
@router.head("/frontend/{name}", include_in_schema=False)
def current_frontend_root_without_slash(
    name: str,
    request: Request,
    db: Session = Depends(db_session),
    runtime: FrontendRuntime = Depends(frontend_runtime),
) -> RedirectResponse:
    return _current_redirect(name, "", request, db, runtime)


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
    except FrontendNotFoundError as exc:
        raise HTTPException(status_code=404, detail="frontend_not_found") from exc
    except FrontendUnavailableError as exc:
        raise HTTPException(status_code=503, detail="frontend_unavailable") from exc
    encoded_path = quote(asset_path.strip("/"), safe="/-._~")
    location = (
        f"/frontend/{quote(name, safe='-._~')}/_rev/"
        f"{resolved.manifest.package_revision}/"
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
    body = await _bounded_action_body(request)
    try:
        value = json.loads(
            body,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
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
        return FrontendActionRequest(value["action"], value["payload"])
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail="invalid_frontend_action_shape"
        ) from exc


async def _bounded_action_body(request: Request) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length, 10)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="invalid_content_length",
            ) from exc
        if declared < 0:
            raise HTTPException(status_code=400, detail="invalid_content_length")
        if declared > _ACTION_BODY_MAX_BYTES:
            raise HTTPException(
                status_code=413,
                detail="frontend_action_body_too_large",
            )
    body = bytearray()
    async for chunk in request.stream():
        if len(chunk) > _ACTION_BODY_MAX_BYTES - len(body):
            raise HTTPException(
                status_code=413,
                detail="frontend_action_body_too_large",
            )
        body.extend(chunk)
    return bytes(body)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON value: {value}")


def _require_action_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is None or not _same_origin(origin, get_settings().app_origin):
        raise HTTPException(status_code=403, detail="frontend_action_origin_rejected")


def _same_origin(value: str, expected: str) -> bool:
    try:
        actual = urlsplit(value)
        configured = urlsplit(expected)
        actual_port = actual.port or (
            443 if actual.scheme.casefold() == "https" else 80
        )
        configured_port = configured.port or (
            443 if configured.scheme.casefold() == "https" else 80
        )
    except ValueError:
        return False
    return (
        actual.scheme.casefold(),
        (actual.hostname or "").casefold(),
        actual_port,
        actual.path,
        actual.query,
        actual.fragment,
        actual.username,
        actual.password,
    ) == (
        configured.scheme.casefold(),
        (configured.hostname or "").casefold(),
        configured_port,
        "",
        "",
        "",
        None,
        None,
    )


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
            "img-src 'self' data:; font-src 'self' data:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'"
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cross-Origin-Resource-Policy": "same-origin",
    }


__all__ = ["frontend_runtime", "router"]
