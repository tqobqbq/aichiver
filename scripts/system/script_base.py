from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from scripts.system.baseline_script_base import CapturePipeline
from webarchiver.http_content_type import normalize_request_content_type_header
from webarchiver.script_runtime.contracts import (
    CaptureDecision,
    ResourceResponse,
    UrlDecision,
    UrlState,
)


@dataclass(frozen=True, slots=True)
class ScriptRequestSpec:
    """One normalized capture request. POST is fire-once: the platform never
    replays it, so the spec carries no retry/idempotency machinery."""

    method: str
    url: str
    request_body: bytes = b""
    request_content_type: str | None = None
    extra: dict[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        from webarchiver.storage.shared import persisted_url_identity

        persisted_url_identity(self.url)
        method = str(self.method).strip().lower()
        if method not in {"get", "post"}:
            raise ValueError(f"unsupported request method: {method}")
        object.__setattr__(self, "method", method)
        if not isinstance(self.request_body, bytes):
            raise TypeError("request_body must be bytes")

        headers = self.extra.get("headers")
        if method == "get":
            if self.request_body:
                raise ValueError("GET request cannot include a request body")
            if self.request_content_type not in (None, ""):
                raise ValueError(
                    "GET request cannot include a request content type"
                )
            if isinstance(headers, Mapping) and any(
                str(name).casefold() == "content-type" for name in headers
            ):
                raise ValueError("GET request cannot include a request content type")
        else:
            object.__setattr__(
                self,
                "request_content_type",
                _effective_post_content_type(
                    {
                        "request_content_type": self.request_content_type,
                        "headers": headers,
                    }
                ),
            )


class ScriptBase(CapturePipeline):
    """Single public base for routed scripts.

    Capture still flows through BaselineCrawlerScript (fetch -> save_data ->
    discover_urls); a subclass selects where useful data lands via the
    SaveResult.storage_kind returned from save_data. Render is overridden to be
    record-backed: it reads the platform-stored record_view rows for this apex
    and renders them through the single records.render_records path, so the
    package render and the review/query render emit identical HTML.

    The platform routes receive, capture and render through package router.py, then
    loads the routed numbered module and calls its module-level capture_url,
    render_url, or get_record_by_url entrypoint. The generated module binds
    those names to a ScriptBase instance whose package_dir points at the apex
    package root so the manifest (apex_domain_id, package_version) is reachable.
    """

    package_dir: str | None = None

    # Storage strategy a subclass opts into:
    #   "capture_artifact" (default) -> capture + response Artifact + platform record_view
    #   "artifact_only"              -> capture + response Artifact, no record_view row
    #   "custom_table"               -> capture anchor + codec-derived rows in a script-owned table
    storage_kind: str = "capture_artifact"
    custom_table_name: str | None = None
    custom_table_columns: dict = {}
    _last_codec_assert: dict | None = None
    save_useful_information_only = True
    html_capture_ttl_seconds = 300
    asset_capture_ttl_seconds = 3600
    failure_backoff_base_seconds = 60
    failure_backoff_cap_seconds = 3600

    def run(self, action: str, url: str, **kwargs: object):
        entrypoint = {
            "receive": self.receive_url,
            "capture": self.capture_url,
            "render": self.render_url,
        }.get(action)
        if entrypoint is None:
            raise ValueError(f"unsupported script action: {action}")
        return entrypoint(url=url, **kwargs)

    # --- capture provider / request extension points ----------------------

    def request_spec(self, url: str, **kwargs: object) -> ScriptRequestSpec:
        """Normalize GET/POST capture inputs into one request spec.

        GET needs only a URL. POST identity includes the request body bytes and
        content type; persistence normalizes both through one RequestBody row
        referenced by the URL and PostCapture.
        """
        request_method = _optional_request_method(kwargs.get("request_method"))
        method_alias = _optional_request_method(kwargs.get("method"))
        if (
            request_method is not None
            and method_alias is not None
            and request_method != method_alias
        ):
            raise ValueError("request_method conflicts with method")
        method = request_method or method_alias or (
            "post" if "request_body" in kwargs else "get"
        )

        if method == "get":
            if "request_body" in kwargs and kwargs.get("request_body") is not None:
                raise ValueError("GET request cannot include a request body")
            if (
                "request_content_type" in kwargs
                and kwargs.get("request_content_type") not in (None, "")
            ):
                raise ValueError("GET request cannot include a request content type")
            body = b""
            request_content_type = None
        else:
            body = _coerce_request_body(kwargs.get("request_body"))
            request_content_type = _effective_post_content_type(kwargs)

        return ScriptRequestSpec(
            method=method,
            url=url,
            request_body=body,
            request_content_type=request_content_type,
            extra={
                key: value
                for key, value in kwargs.items()
                if key
                not in {
                    "request_method",
                    "method",
                    "request_body",
                    "request_content_type",
                    "force",
                }
            },
        )

    def capture_settings(self):
        from webarchiver.settings import get_settings

        return get_settings()

    def capture_orchestrator(self):
        """Default provider: the platform-managed capture ladder.

        Cloudflare/captcha/login/proxy/cookie handling belongs behind provider
        interfaces inside the ladder or externally supplied providers;
        ScriptBase only exposes the provider seam.
        """
        from webarchiver.capture.escalation.orchestrator import CaptureOrchestrator

        return CaptureOrchestrator(settings=self.capture_settings())

    def capture_providers(self) -> tuple[object, ...]:
        """Providers that may perform capture for this request.

        A provider may expose ``capture(request_spec, requests_transport=..., db=...)`` or
        be a callable with the same keyword shape. The first non-None result wins.
        """
        return (self.capture_orchestrator(),)

    def capture_postprocessors(self) -> tuple[object, ...]:
        """Optional result postprocessors supplied by a site or deployment.

        Providers here should expose ``postprocess(request_spec=..., capture_result=..., db=...)``
        or be a callable with that keyword shape.
        """
        return ()

    def fetch(self, url: str, *, db=None, **kwargs: object):
        return self.fetch_request(self.request_spec(url, **kwargs), db=db)

    def fetch_request(self, request_spec: ScriptRequestSpec, *, db=None):
        capture_result = self._capture_with_providers(request_spec, db=db)
        return self.postprocess_capture(request_spec=request_spec, capture_result=capture_result, db=db)

    def _capture_with_providers(self, request_spec: ScriptRequestSpec, *, db=None):
        for provider in self.capture_providers():
            result = self._call_capture_provider(provider, request_spec, db=db)
            if result is not None:
                return result
        return self.request_transport(request_spec)

    def _call_capture_provider(self, provider: object, request_spec: ScriptRequestSpec, *, db=None):
        capture = getattr(provider, "capture", None)
        if callable(capture):
            return capture(request_spec, requests_transport=self.request_transport, db=db)
        if callable(provider):
            return provider(request_spec, requests_transport=self.request_transport, db=db)
        return None

    def request_transport(self, request_spec: ScriptRequestSpec):
        """Execute a normalized spec while retaining legacy GET transport hooks."""

        if (
            request_spec.method == "get"
            and type(self).capture_transport is not CapturePipeline.capture_transport
        ):
            return self.capture_transport(
                request_spec.url,
                **request_spec.extra,
            )

        from webarchiver.capture.requests_capture import request_url

        return request_url(
            request_spec.url,
            method=request_spec.method,
            request_body=request_spec.request_body if request_spec.method == "post" else None,
            request_content_type=request_spec.request_content_type,
            **request_spec.extra,
        )

    def postprocess_capture(self, *, request_spec: ScriptRequestSpec, capture_result, db=None):
        result = capture_result
        for provider in self.capture_postprocessors():
            postprocess = getattr(provider, "postprocess", None)
            if callable(postprocess):
                updated = postprocess(request_spec=request_spec, capture_result=result, db=db)
            elif callable(provider):
                updated = provider(request_spec=request_spec, capture_result=result, db=db)
            else:
                updated = None
            if updated is not None:
                result = updated
        return result

    def capture_url(self, script_id: int, url: str, **kwargs) -> dict:
        request_spec = self.request_spec(url, **kwargs)
        if request_spec.method == "get":
            decision = self.decide_capture(
                url,
                self.url_state(url),
                force=bool(kwargs.get("force")),
            )
            if decision.action not in {"fetch", "revalidate"}:
                if decision.capture_id is None:
                    raise RuntimeError(
                        f"capture decision {decision.action} requires an existing capture"
                    )
                return {
                    "capture_kind": "get",
                    "capture_id": decision.capture_id,
                    "capture_action": decision.action,
                    "capture_reason": decision.reason,
                    "reused": decision.action == "reuse",
                }
        return self._capture_request(
            script_id=script_id,
            url=url,
            request_spec=request_spec,
        )

    def url_state(self, url: str) -> UrlState | None:
        try:
            from webarchiver.script_api import lookup_url

            return lookup_url(url)
        except RuntimeError:
            return None

    def decide_capture(
        self,
        url: str,
        state: UrlState | None,
        *,
        force: bool = False,
        now: datetime | None = None,
    ) -> CaptureDecision:
        if force or state is None or state.last_capture_id is None:
            return CaptureDecision.fetch("forced" if force else "no_previous_capture")
        current = now or datetime.now(UTC)
        if state.last_success_at is not None:
            ttl = self.capture_ttl_seconds(url, state)
            if current - _as_utc(state.last_success_at) < timedelta(seconds=ttl):
                return CaptureDecision.reuse(state.last_capture_id)
        if state.last_attempted_at is not None and state.consecutive_failures > 0:
            delay = self.failure_backoff_seconds(url, state)
            if current - _as_utc(state.last_attempted_at) < timedelta(seconds=delay):
                return CaptureDecision.reuse(
                    state.last_capture_id,
                    reason="recent_failure_backoff",
                )
        return CaptureDecision.fetch()

    def capture_ttl_seconds(self, url: str, state: UrlState) -> int:
        _ = state
        return (
            self.html_capture_ttl_seconds
            if _resource_kind(url) == "html"
            else self.asset_capture_ttl_seconds
        )

    def failure_backoff_seconds(self, url: str, state: UrlState) -> int:
        _ = url
        return min(
            self.failure_backoff_cap_seconds,
            self.failure_backoff_base_seconds * (2 ** max(0, state.consecutive_failures - 1)),
        )

    def site_ai_record_view(self, *, script_id, url, capture_result, artifact_id):
        """D1: package record extraction is the routed crawler's same-number codec."""
        return self._codec_record_view(
            script_id=script_id, url=url, capture_result=capture_result, artifact_id=artifact_id,
        )

    def _codec_record_view(self, *, script_id, url, capture_result, artifact_id):
        if not self.save_useful_information_only:
            return None
        self._last_codec_assert = None
        from webarchiver.site_ai.template_tree import assert_extract
        from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError

        plan = self._routed_codec_plan()
        if plan is None:
            raise SiteAiAssertionError(
                "site AI package is missing a routed codec",
                failure_kind="structure_assert_fail",
                evidence={"url": url, "status": "codec_missing"},
            )
        html = capture_result.html or capture_result.text_content or (capture_result.raw_bytes or b"").decode("utf-8", errors="surrogateescape")
        result = assert_extract(plan, html)
        self._last_codec_assert = result.to_json()
        if result.status in ("route_mismatch", "drift"):
            raise SiteAiAssertionError(
                f"codec structural assert failed: {result.status}",
                failure_kind="structure_assert_fail",
                evidence=self._codec_assert_evidence(url, result.to_json()),
            )
        if result.status == "extract_incomplete":
            raise SiteAiAssertionError(
                "codec extraction incomplete: a required value is missing",
                failure_kind="record_assert_fail",
                evidence=self._codec_assert_evidence(url, result.to_json()),
            )
        extracted = result.extracted
        record: dict[str, object] = {
            "source_url": capture_result.final_url or url,
            "artifact_refs": {
                "useful_payload": {"artifact_id": artifact_id, "script_id": script_id, "kind": "site_ai_useful_artifact"}
            },
            "_codec_quality": _codec_quality(result.to_json()),
        }
        for key, value in extracted.items():
            if value is not None and value != "":
                record[key] = value
        return record

    def _codec_assert_evidence(self, url: str, payload: dict) -> dict:
        return {
            "url": url,
            "status": payload.get("status"),
            "drift": (payload.get("drift") or [])[:5],
            "residual_breakdown": payload.get("residual_breakdown") or {},
            "quality": payload.get("quality") or {},
        }

    def artifact_payload(self, *, script_id: int, url: str, capture_result):
        payload, content_type, processor_id = super().artifact_payload(
            script_id=script_id,
            url=url,
            capture_result=capture_result,
        )
        if self.save_useful_information_only:
            processor_id = script_id
        return payload, content_type, processor_id

    def save_data(self, ctx, url, capture_result, *, request_spec=None):
        self._last_codec_assert = None
        result = super().save_data(
            ctx,
            url,
            capture_result,
            request_spec=request_spec,
        )
        if self._last_codec_assert is not None:
            result.extra = {**result.extra, "codec_assert": self._last_codec_assert}
        if self.storage_kind == "custom_table" and self.custom_table_name:
            ensure = ctx.ensure_custom_table(self.custom_table_name, self.custom_table_columns)
            rows = list(self.custom_table_rows(url, capture_result, result.record_view or {}))
            write = ctx.write_custom_rows(self.custom_table_name, rows)
            result.storage_kind = "custom_table"
            result.saved_records = rows
            result.record_view = None
            result.extra = {
                **result.extra,
                "custom_table": {
                    "name": self.custom_table_name,
                    "ensure": ensure.get("status"),
                    "write": write.get("status"),
                },
            }
        elif self.storage_kind == "artifact_only":
            result.storage_kind = "artifact_only"
            result.record_view = None
        return result

    def custom_table_rows(self, url, capture_result, codec_record: dict) -> list[dict]:
        """Rows to write to a script-owned table, derived from the routed codec record."""
        _ = url, capture_result
        columns = _custom_table_column_names(self.custom_table_columns)
        row = {field: codec_record[field] for field in columns if field in codec_record}
        return [row] if row else []

    def render(self, url: str, *, db=None, stage: str = "production") -> "object":
        from webarchiver.site_ai.contracts import RenderResult

        if not self.save_useful_information_only:
            return super().render(url, db=db, stage=stage)
        return RenderResult.model_validate(self.render_url(url, db=db, stage=stage))

    def render_url(self, url: str, *, db=None, stage: str = "production") -> dict:
        if not self.save_useful_information_only:
            return self.render_resource(url, db=db).to_dict()
        if self.storage_kind == "custom_table" and self.custom_table_name:
            return self._with_db(db, lambda session: self._render_custom_table(session))
        return self._with_db(db, lambda session: self._render_rows(self._query_url(session, url, stage=stage)))

    def render_resource(self, url: str, *, db=None) -> ResourceResponse:
        from webarchiver.db.codebooks import content_type_codes
        from webarchiver.db.models import Artifact, GetCapture
        from webarchiver.storage.factory import build_artifact_storage
        from webarchiver.storage.shared import find_get_url_by_identity

        session, owns_session = _render_session(db)
        try:
            url_row = find_get_url_by_identity(session, url)
            capture = None
            if url_row is not None:
                capture = (
                    session.query(GetCapture)
                    .filter(
                        GetCapture.url_id == url_row.id,
                        GetCapture.is_deleted.is_(False),
                    )
                    .order_by(GetCapture.id.desc())
                    .first()
                )
            if capture is None or capture.artifact_id is None:
                return ResourceResponse.html(
                    "<html><body><p>No capture is available for this URL yet.</p></body></html>",
                    status_code=404,
                )
            artifact = session.get(Artifact, capture.artifact_id)
            if artifact is None:
                return ResourceResponse.html(
                    "<html><body><p>Capture artifact is unavailable.</p></body></html>",
                    status_code=404,
                    source_capture_id=capture.id,
                )
            body = build_artifact_storage().get_bytes(artifact.storage_path)
            content_type = (
                content_type_codes.name_for(session, capture.content_type_code)
                if capture.content_type_code is not None
                else None
            ) or "application/octet-stream"
            if "html" in content_type.lower():
                if type(self).render_html is ScriptBase.render_html:
                    return ResourceResponse(
                        body=body,
                        content_type=content_type,
                        source_capture_id=capture.id,
                        mode="html",
                    )
                html = _decode_html(body, content_type)
                rendered = self.render_html(url, html, capture=capture)
                return ResourceResponse.html(
                    rendered,
                    source_capture_id=capture.id,
                )
            return ResourceResponse(
                body=self.render_raw(url, body, content_type=content_type, capture=capture),
                content_type=content_type,
                source_capture_id=capture.id,
            )
        finally:
            if owns_session:
                session.close()

    def render_html(self, url: str, html: str, *, capture) -> str:
        _ = url, capture
        return html

    def render_raw(self, url: str, body: bytes, *, content_type: str, capture) -> bytes:
        _ = url, content_type, capture
        return body

    def _render_custom_table(self, session) -> dict:
        from webarchiver.site_ai.records import render_records

        rows = self._read_custom_table_rows(session)
        manifest = self._manifest()
        return render_records(
            rows,
            record_type=str(self.custom_table_name),
            script_version=getattr(manifest, "package_version", None),
        )

    def _read_custom_table_rows(self, session) -> list[dict]:
        from sqlalchemy import text

        from webarchiver.db.identifiers import safe_sql_identifier

        bind = session.get_bind()
        if bind is None or bind.dialect.name != "postgresql" or not self.custom_table_name:
            return []
        try:
            table = safe_sql_identifier(self.custom_table_name)
            result = session.execute(text(f'SELECT * FROM "{table}" ORDER BY id ASC LIMIT 100'))
            return [dict(row) for row in result.mappings().all()]
        except Exception:
            return []

    def get_record_by_url(self, url: str, *, db=None, stage: str = "production") -> list[dict]:
        return self._with_db(db, lambda session: [self._record_summary(row) for row in self._query_url(session, url, stage=stage)])

    def discover_urls(self, *args, **kwargs):
        """Discover URLs in both runtime and package-helper call shapes.

        Baseline capture calls this as ``discover_urls(ctx, url, capture_result, ...)``;
        package tooling calls it as ``discover_urls(html, base_url)``.
        """
        if args and not isinstance(args[0], str):
            return super().discover_urls(*args, **kwargs)
        html = str(args[0]) if args else str(kwargs.get("html") or "")
        base_url = str(args[1]) if len(args) > 1 else str(kwargs.get("base_url") or "")
        from webarchiver.site_ai.discovery import discover_urls as _discover

        return _discover(html, base_url)

    def receive_url(
        self,
        url: str,
        *,
        apex: str | None = None,
        source_url: str | None = None,
        relation: str | None = None,
    ) -> UrlDecision:
        from webarchiver.storage.shared import persisted_url_identity

        persisted_url_identity(url)
        _ = apex, source_url, relation
        return UrlDecision.accept(url, resource_kind=_resource_kind(url))

    # --- internals -------------------------------------------------------

    def _manifest(self):
        if not self.package_dir:
            return None
        from pathlib import Path

        from webarchiver.site_ai.package_lineage import load_package_manifest

        return load_package_manifest(Path(self.package_dir))

    def _apex_domain_id(self) -> int | None:
        manifest = self._manifest()
        return getattr(manifest, "apex_domain_id", None) if manifest is not None else None

    def _query_url(self, session, url: str, *, stage: str) -> list:
        from webarchiver.site_ai.records import records_for_url
        from webarchiver.storage.shared import find_get_url_by_identity

        url_row = find_get_url_by_identity(session, url)
        apex_domain_id = self._apex_domain_id()
        if apex_domain_id is None:
            return []

        candidate_urls = [url]
        canonical_original_url = (
            str(url_row.original_url)
            if url_row is not None and url_row.original_url
            else None
        )
        if (
            canonical_original_url is not None
            and canonical_original_url not in candidate_urls
        ):
            candidate_urls.append(canonical_original_url)

        for candidate_url in candidate_urls:
            rows = records_for_url(
                session,
                apex_domain_id=apex_domain_id,
                url=candidate_url,
                stage=stage,
            )
            if rows:
                return rows
        return []

    def _render_rows(self, rows: list) -> dict:
        from webarchiver.site_ai.records import render_records

        manifest = self._manifest()
        records = [dict(row.record_json or {}) for row in rows]
        record_type = rows[0].record_type if rows else None
        plan = self._routed_codec_plan()
        if plan is not None and records:
            from webarchiver.site_ai.template_tree.render import render
            from webarchiver.site_ai.template_tree.safety import sanitize

            html = sanitize("".join(render(plan, rec) for rec in records))
            return {
                "html": html,
                "record_keys": [str(r.get("record_key") or r.get("source_url") or "") for r in records],
                "record_type": record_type,
                "script_version": getattr(manifest, "package_version", None),
                "template_version": "codec.html",
                "warnings": [],
            }
        return render_records(
            records,
            record_type=record_type,
            script_version=getattr(manifest, "package_version", None),
        )

    def _routed_codec_plan(self):
        """Load this routed crawler's compiled codec plan.

        Real generated scripts set ``script_provenance_path`` to their package-root
        ``N.py``; that selects the same-number ``N.codec.html``. The returned object
        is content-hash cached by the codec bytes.
        """
        if not self.package_dir:
            return None
        from pathlib import Path

        from webarchiver.site_ai.codec_loader import load_codec
        from webarchiver.site_ai.errors import SitePackageError

        package_dir = Path(self.package_dir)
        script_path = getattr(self, "script_provenance_path", None)
        if not script_path:
            return None
        try:
            return load_codec(package_dir, script_path=script_path)
        except SitePackageError as exc:
            if "crawler codec not found" not in str(exc):
                raise
            return None

    def _record_summary(self, row) -> dict:
        record = dict(row.record_json or {})
        return {
            "record_key": row.record_key,
            "record_type": row.record_type,
            "source_url": row.source_url,
            "title": record.get("title"),
            "fields": record,
            "warnings": [],
        }

    def _with_db(self, db, fn):
        if db is not None:
            return fn(db)
        from webarchiver.db.session import SessionLocal

        session = SessionLocal()
        try:
            return fn(session)
        finally:
            session.close()


def _codec_quality(payload: dict) -> dict[str, object]:
    quality = payload.get("quality") if isinstance(payload.get("quality"), dict) else {}
    residual_breakdown = payload.get("residual_breakdown") if isinstance(payload.get("residual_breakdown"), dict) else {}
    return {**quality, **residual_breakdown}


def _custom_table_column_names(columns: object) -> list[str]:
    if isinstance(columns, dict):
        return [str(name) for name in columns]
    if isinstance(columns, (list, tuple)):
        return [str(item[0]) for item in columns if isinstance(item, (list, tuple)) and item]
    return []


def _optional_request_method(value: object) -> str | None:
    if value in (None, ""):
        return None
    method = str(value).strip().lower()
    if method not in {"get", "post"}:
        raise ValueError(f"unsupported request method: {method}")
    return method


def _effective_post_content_type(kwargs: Mapping[str, object]) -> str:
    raw_explicit = kwargs.get("request_content_type")
    explicit = normalize_request_content_type_header(raw_explicit)
    if raw_explicit not in (None, "") and explicit is None:
        raise ValueError("invalid Content-Type for POST request")

    header_values: list[str] = []
    headers = kwargs.get("headers")
    if isinstance(headers, Mapping):
        header_values = [
            str(value)
            for name, value in headers.items()
            if str(name).casefold() == "content-type"
        ]

    normalized_headers = [
        normalize_request_content_type_header(value)
        for value in header_values
    ]
    if any(value is None for value in normalized_headers):
        raise ValueError("invalid Content-Type header for POST request")
    distinct_headers = {value for value in normalized_headers if value is not None}
    if len(distinct_headers) > 1:
        raise ValueError("conflicting Content-Type headers for POST request")

    header_content_type = next(iter(distinct_headers), None)
    if (
        explicit is not None
        and header_content_type is not None
        and explicit != header_content_type
    ):
        raise ValueError(
            "request_content_type conflicts with Content-Type header"
        )
    return (
        header_content_type
        or explicit
        or "application/x-www-form-urlencoded"
    )


def _coerce_request_body(value: object) -> bytes:
    if value in (None, ""):
        return b""
    if isinstance(value, bytes):
        return value
    if isinstance(value, bytearray):
        return bytes(value)
    if isinstance(value, str):
        return value.encode("utf-8")
    raise TypeError("request_body must be bytes or string")


def _resource_kind(url: str):
    from webarchiver.site_ai.discovery import classify

    kind = classify(url)
    return kind if kind in {"html", "css", "asset"} else "unknown"


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _render_session(db):
    if db is not None:
        return db, False
    try:
        from webarchiver.script_runtime.binding import current_runtime

        return current_runtime().db, False
    except RuntimeError:
        from webarchiver.db.session import SessionLocal

        return SessionLocal(), True


def _decode_html(body: bytes, content_type: str) -> str:
    charset = "utf-8"
    for parameter in content_type.split(";")[1:]:
        name, separator, value = parameter.partition("=")
        if separator and name.strip().casefold() == "charset":
            charset = value.strip().strip('"') or charset
            break
    try:
        return body.decode(charset)
    except (LookupError, UnicodeDecodeError):
        return body.decode("utf-8", errors="replace")


__all__ = ["ScriptBase", "ScriptRequestSpec"]
