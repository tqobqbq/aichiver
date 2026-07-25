from __future__ import annotations

from datetime import UTC, datetime
import json

from sqlalchemy.orm import Session

from webarchiver.capture.base import CaptureResult, is_html_content_type
from webarchiver.db.enums import CaptureStatus, TopicTermStatus, TriggerType
from webarchiver.db.codebooks import content_type_codes
from webarchiver.db.models import GetCapture, GetUrl, PostCapture, TopicTermCandidate
from webarchiver.db.session import (
    SavepointSettlementError,
    SessionLocal,
    ensure_savepoint_parent_transaction,
    release_savepoint,
    rollback_savepoint,
)
from webarchiver.candidate_discovery.pipeline import (
    DiscoveredUrlIngestor,
    evaluate_html_url_candidate,
    extract_html_url_candidates,
)
from webarchiver.candidate_discovery.types import HtmlDiscoveryContext, UrlCandidate
from webarchiver.extract.readable_text import (
    page_quality_evidence,
    readable_text_preview,
    readability_signal,
)
from webarchiver.parsing.html import parse_html
from webarchiver.parsing.links import extract_links
from webarchiver.replay.render_context import RenderContext, render_context_message
from webarchiver.replay.render_interpretation import build_render_context
from webarchiver.scoring.link_features import compute_features
from webarchiver.scoring.topic_link_scorer import score_topic_link
from webarchiver.scoring.topic_page_scorer import score_topic_page
from webarchiver.script_runtime.binding import PLATFORM_STORE_RECEIPT, RecordedCapture
from webarchiver.script_runtime.context import ScriptContext
from webarchiver.settings import get_settings
from webarchiver.scoring.topic_profile import TopicProfile, load_topic_profile, with_approved_terms


def is_html_capture(capture_result: object) -> bool:
    """Processing route is decided by the response content type, not the URL."""
    content_type = getattr(capture_result, "content_type", None)
    if content_type:
        return is_html_content_type(str(content_type))
    return bool(getattr(capture_result, "html", None))


def _release_redundant_html_raw_bytes(capture_result: CaptureResult) -> None:
    """Drop stored HTML bytes when an equivalent text representation remains."""

    if is_html_capture(capture_result) and (
        capture_result.html is not None or capture_result.text_content is not None
    ):
        capture_result.raw_bytes = None


class CapturePipeline:
    """Platform capture primitives, composed by scripts.

    ``standard_capture`` is the convenience that reproduces the common
    fetch → store → discover flow in one call; a script that wants finer
    control calls ``fetch`` and ``store_capture`` directly, or skips storage
    entirely (a listing page that only follows links to content-page scripts).
    Every store records a ``RecordedCapture`` on the bound runtime, which is
    the platform's own channel for the capture outcome — the script's return
    value is free for script-to-script communication.
    """

    script_tables = ["baseline_records"]
    codec_records = False
    # ``None`` delegates to the operations default in Settings. Any explicit
    # tuple replaces that policy for this routed script, including ``()`` to
    # disable fixed-window limiting. A subclass may also override
    # ``reserve_rate_limit`` for URL-specific or fully custom admission.
    rate_limit_windows: tuple[tuple[float, int], ...] | None = None

    def _discovered_url_ingestor(self) -> DiscoveredUrlIngestor:
        return DiscoveredUrlIngestor()

    def simulate_schema(self, script_id: int) -> dict:
        _ = script_id
        return {"mode": "simulate", "tables": self.script_tables, "status": "ok"}

    def apply_schema(self, script_id: int) -> dict:
        db = SessionLocal()
        try:
            ctx = ScriptContext(db=db, script_id=script_id)
            script = ctx.get_script()
            if script is None:
                return {"mode": "apply", "status": "script-not-found"}
            return {
                "mode": "apply",
                "status": "allowed" if ctx.can_enable_real_ddl() else "pending-trials-or-review",
                "tables": self.script_tables,
            }
        finally:
            db.close()

    def extract_url_candidates(
        self,
        context: HtmlDiscoveryContext,
    ) -> list[UrlCandidate]:
        """Extract candidates and their local HTML evidence without admitting them.

        Site scripts can call ``super()`` and add, remove, or enrich candidates.
        The context exposes both raw HTML and one lazily parsed DOM document.
        """

        return extract_html_url_candidates(context)

    def evaluate_url_candidate(
        self,
        candidate: UrlCandidate,
        context: HtmlDiscoveryContext,
    ) -> UrlCandidate:
        """Evaluate one candidate before page-level dedup and admission.

        The default combines URL safety filters, link/DOM evidence, topic
        relevance, and the online model. A subclass should normally call
        ``super()`` first, then reject or adjust the returned candidate.
        """

        return evaluate_html_url_candidate(candidate, context)

    def artifact_payload(
        self,
        *,
        script_id: int,
        url: str,
        capture_result: CaptureResult,
    ) -> tuple[bytes, str, int]:
        response_bytes = (
            capture_result.raw_bytes
            if capture_result.raw_bytes is not None
            else (capture_result.html or capture_result.text_content or "").encode("utf-8")
        )
        fallback = "text/html" if is_html_capture(capture_result) else "application/octet-stream"
        return response_bytes, capture_result.content_type or fallback, 0

    def record_artifact_payload(
        self,
        *,
        url: str,
        capture_result: CaptureResult,
    ) -> tuple[bytes, str] | None:
        """Return the script-owned derived payload, separate from raw capture bytes."""

        if not self.codec_records or not is_html_capture(capture_result):
            return None
        source_text = (
            capture_result.html
            or capture_result.text_content
            or (capture_result.raw_bytes or b"").decode("utf-8", errors="ignore")
        )
        useful_text = readable_text_preview(source_text)
        payload = {
            "profile": "site-ai-useful-artifact-v1",
            "source_url": capture_result.final_url or url,
            "source_content_type": capture_result.content_type,
            "useful_text": useful_text,
            "readability_signal": readability_signal(source_text),
            "extraction_schema": getattr(self, "extraction_schema", None),
            "save_policy": getattr(self, "generated_spec_save_policy", None),
        }
        return (
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"),
            "application/json; profile=webarchiver.site-ai-useful-artifact-v1",
        )

    def fetch(self, url: str, *, db=None) -> CaptureResult:
        """Fetch a typed GET through the platform provider pipeline.

        Routed scripts use :class:`ScriptBase`, whose typed ``request_transport``
        is the only transport extension point. This direct baseline helper has
        no URL-only subclass hook.
        """

        from scripts.system.script_base import ScriptRequestSpec
        from webarchiver.capture.escalation import CaptureOrchestrator
        from webarchiver.script_runtime.request_transport import (
            execute_browser_get,
            execute_http_request,
        )

        if db is None:
            try:
                from webarchiver.script_runtime.binding import current_runtime

                db = current_runtime().db
            except RuntimeError:
                pass

        return CaptureOrchestrator(
            browser_transport=execute_browser_get,
            rate_limit_reserve=self.reserve_rate_limit,
        ).capture(
            ScriptRequestSpec(method="get", url=url),
            requests_transport=execute_http_request,
            db=db,
        )

    def reserve_rate_limit(
        self,
        apex_id: int,
        *,
        cost: int = 1,
        url: str | None = None,
    ):
        """Reserve under this routed script's freely replaceable policy.

        ``url`` is supplied so subclasses can make route-local decisions. The
        default implementation needs only the durable apex id and atomic cost.
        """

        from webarchiver.capture.politeness import apex_throttle

        try:
            from webarchiver.script_runtime.binding import current_runtime

            limiter = current_runtime().rate_limiter
        except RuntimeError:
            limiter = apex_throttle()
        reserve = getattr(limiter, "reserve", None)
        if not callable(reserve):
            raise RuntimeError("script runtime rate limiter does not support reserve()")
        return reserve(apex_id, self.rate_limit_windows, cost=cost)

    def store_capture(
        self,
        ctx: ScriptContext,
        url: str,
        capture_result: CaptureResult,
        *,
        request_spec=None,
    ) -> RecordedCapture:
        """Persist one capture (url row + artifact + capture row) and record it.

        Returns a RecordedCapture carrying the platform's bounded view of the
        store. Record-producing scripts send their full record directly to the
        runtime writer; it is never attached to the returned capture evidence.
        """

        if not isinstance(ctx.db, Session):
            return self._persist_capture(ctx, url, capture_result, request_spec=request_spec)

        runtime = _current_runtime_or_none(ctx.script_id)
        persistence_checkpoint = (
            runtime.persistence_uow.checkpoint() if runtime is not None else None
        )
        artifact_checkpoint = (
            runtime.stored_artifact_checkpoint() if runtime is not None else None
        )
        custom_table_checkpoint = (
            runtime.custom_table_uow.checkpoint() if runtime is not None else None
        )
        record_checkpoint = (
            runtime.record_uow.checkpoint() if runtime is not None else None
        )
        previous_capture = runtime.recorded_capture if runtime is not None else None
        ensure_savepoint_parent_transaction(ctx.db)
        savepoint = ctx.db.begin_nested()
        try:
            recorded = self._persist_capture(
                ctx,
                url,
                capture_result,
                request_spec=request_spec,
            )
            release_savepoint(ctx.db, savepoint)
            return recorded
        except SavepointSettlementError:
            if runtime is not None:
                runtime.settle_root_transaction()
                runtime.recorded_capture = None
                runtime.url_pool.clear()
            raise
        except BaseException:
            rollback_savepoint(ctx.db, savepoint)
            if runtime is not None:
                runtime.persistence_uow.restore(persistence_checkpoint)
                runtime.restore_stored_artifacts(artifact_checkpoint)
                runtime.custom_table_uow.restore(custom_table_checkpoint)
                runtime.record_uow.restore(record_checkpoint)
                runtime.recorded_capture = previous_capture
            raise

    def _persist_capture(
        self,
        ctx: ScriptContext,
        url: str,
        capture_result: CaptureResult,
        *,
        request_spec=None,
    ) -> RecordedCapture:
        """Write one relationally complete Capture inside the caller's guard."""

        capture_kind = str(getattr(request_spec, "method", "get")).lower()
        request_body_id = None
        if capture_kind == "post":
            request_content_type = (
                getattr(request_spec, "request_content_type", None)
                or "application/x-www-form-urlencoded"
            )
            request_body = ctx.get_or_create_request_body(
                getattr(request_spec, "request_body", b""),
                request_content_type,
            )
            request_body_id = request_body.id
            url_row = ctx.get_or_create_post_url(url, request_content_type=request_content_type)
        elif capture_kind == "get":
            url_row = ctx.get_or_create_url(url)
        else:
            raise ValueError(f"unsupported capture kind: {capture_kind}")

        response_bytes, artifact_content_type, artifact_processor_script_id = self.artifact_payload(
            script_id=ctx.script_id,
            url=url,
            capture_result=capture_result,
        )
        artifact = ctx.store_artifact(response_bytes, artifact_content_type)
        record_artifact_id = artifact.id
        derived_payload = self.record_artifact_payload(
            url=url,
            capture_result=capture_result,
        )
        if derived_payload is not None:
            derived_bytes, derived_content_type = derived_payload
            record_artifact_id = ctx.store_artifact(
                derived_bytes,
                derived_content_type,
            ).id
        record_view = self.site_ai_record_view(
            script_id=ctx.script_id,
            url=url,
            capture_result=capture_result,
            artifact_id=record_artifact_id,
        )
        captured_at = datetime.now(UTC)
        final_url = capture_result.final_url or capture_result.request_url or url
        capture_kwargs = {
            "url_id": url_row.id,
            "script_id": ctx.script_id,
            "artifact_processor_script_id": artifact_processor_script_id,
            "trigger_type": TriggerType.SEED,
            "status": _escalation_capture_status(capture_result),
            "http_status": capture_result.status_code,
            "content_type_code": _capture_content_type_code(ctx.db, artifact_content_type),
            "proxy_endpoint_id": _capture_proxy_endpoint_id(capture_result),
            "final_url": final_url,
            "started_at": captured_at,
            "finished_at": captured_at,
        }
        if capture_kind == "post":
            capture = PostCapture(
                request_body_id=request_body_id,
                response_artifact_id=artifact.id,
                **capture_kwargs,
            )
        else:
            capture = GetCapture(artifact_id=artifact.id, **capture_kwargs)
        ctx.db.add(capture)
        ctx.db.flush()

        result: dict[str, object] = {
            "capture_kind": capture_kind,
            "capture_id": capture.id,
            "artifact_id": artifact.id,
            "content_type": capture_result.content_type,
            "is_html_capture": is_html_capture(capture_result),
            "url_id": url_row.id,
            "_self_validation_passed": bool(response_bytes),
            "_status_code": capture_result.status_code,
            "_artifact_content_type": artifact_content_type,
            "_source_content_type": capture_result.content_type,
            "_artifact_processor_script_id": artifact_processor_script_id,
        }
        if capture_kind == "post":
            result["request_body_id"] = request_body_id
            result["response_artifact_id"] = artifact.id
        from webarchiver.replay.urlkey_index import upsert_replay_urlkey_capture_index

        if isinstance(ctx.db, Session):
            upsert_replay_urlkey_capture_index(
                ctx.db,
                capture_kind=capture_kind,
                capture_id=int(capture.id),
            )
        self._record_url_capture_state(
            ctx.db,
            url_id=url_row.id,
            capture_kind=capture_kind,
            capture_id=capture.id,
            capture_result=capture_result,
            attempted_at=captured_at,
        )
        recorded = RecordedCapture(
            kind=capture_kind,
            id=capture.id,
            persistence_receipt=PLATFORM_STORE_RECEIPT,
            result=result,
        )
        runtime = _current_runtime_or_none(ctx.script_id)
        if runtime is not None:
            runtime.record_platform_store(recorded)
            recorded = runtime.write_capture_record(recorded, record_view)
        elif record_view is not None:
            raise RuntimeError(
                "record-producing capture requires a bound platform runtime"
            )
        return recorded

    def discover_urls(
        self,
        ctx: ScriptContext,
        url: str,
        capture_result: CaptureResult,
        *,
        page_topic_score: int = 0,
        document=None,
    ) -> list[dict[str, object]]:
        runtime = _current_runtime_or_none(ctx.script_id)
        if runtime is not None and not bool(getattr(runtime, "discovery_enabled", True)):
            return []
        discovered = self._record_discovered_urls(
            ctx,
            source_url=capture_result.final_url or url,
            html=capture_result.html or "",
            source_page_score=page_topic_score,
            document=document,
        )
        discovered.extend(
            self._record_network_discovered_urls(
                ctx,
                capture_result,
                source_page_score=page_topic_score,
            )
        )
        return discovered

    def capture_url(
        self,
        script_id: int,
        url: str,
        *,
        discover: bool | None = None,
        **kwargs,
    ) -> object:
        _ = kwargs
        return self.standard_capture(
            url,
            script_id=script_id,
            discover=discover,
        )

    def standard_capture(
        self,
        url: str,
        *,
        script_id: int,
        request_spec=None,
        discover: bool | None = None,
    ) -> RecordedCapture:
        """Fetch, store, and discover in one call — the common capture flow.

        ``discover=False`` keeps the same fetch/store behavior while skipping
        both HTML/network candidate ingestion and fast-feedback publication.
        Records the capture on the runtime and returns it, so a caller (e.g. a
        listing-page script) can read the extracted record. Nested captures
        (script routed from script) open a savepoint so a child failure cannot
        roll back the parent.
        """

        capture_kind = str(getattr(request_spec, "method", "get")).lower()
        self._last_codec_assert = None
        runtime = _current_runtime_or_none(script_id)
        discovery_enabled = bool(getattr(runtime, "discovery_enabled", True)) and (
            True if discover is None else bool(discover)
        )
        owns_session = runtime is None
        db = SessionLocal() if owns_session else runtime.db
        nested = runtime is not None and (runtime.transaction_depth > 0 or runtime.defer_commit)
        pool_checkpoint = runtime.url_pool.checkpoint() if nested else None
        persistence_checkpoint = runtime.persistence_uow.checkpoint() if nested else None
        artifact_checkpoint = runtime.stored_artifact_checkpoint() if nested else None
        custom_table_checkpoint = runtime.custom_table_uow.checkpoint() if nested else None
        record_checkpoint = runtime.record_uow.checkpoint() if nested else None
        if nested:
            ensure_savepoint_parent_transaction(db)
        savepoint = db.begin_nested() if nested else None
        try:
            ctx = ScriptContext(db=db, script_id=script_id)
            if request_spec is None:
                capture_result = self.fetch(url, db=db)
                recorded = self.store_capture(ctx, url, capture_result)
            else:
                capture_result = self.fetch_request(request_spec, db=db)
                recorded = self.store_capture(ctx, url, capture_result, request_spec=request_spec)
            _release_redundant_html_raw_bytes(capture_result)
            result = recorded.result
            is_html = is_html_capture(capture_result)
            page_topic_score = None
            page_quality = None
            relevant_child_count = 0
            document = None
            if is_html:
                source_html = capture_result.html or capture_result.text_content or ""
                topic_profile = self._load_topic_profile_or_none(db)
                if topic_profile is not None or discovery_enabled:
                    document = parse_html(source_html)
                page_topic_score = score_topic_page(source_html, topic_profile)
                relevant_child_count = _visible_relevant_child_count(
                    capture_result.final_url or url,
                    source_html,
                    topic_profile,
                    page_topic_score,
                    document=document,
                )
                readability = readability_signal(source_html)
                page_quality = page_quality_evidence(readability)
            discovered = (
                self.discover_urls(
                    ctx,
                    url,
                    capture_result,
                    page_topic_score=page_topic_score or 0,
                    document=document,
                )
                if is_html and discovery_enabled
                else []
            )
            capture_succeeded = _capture_succeeded(capture_result)
            ctx.record_trial(
                capture_kind=capture_kind,
                capture_id=recorded.id,
                success=capture_succeeded,
                self_validation_passed=bool(result.get("_self_validation_passed")),
                validation_report_json={
                    "raw_present": bool(result.get("_self_validation_passed")),
                    "status_code": result.get("_status_code"),
                    "content_type": result.get("_artifact_content_type"),
                    "source_content_type": result.get("_source_content_type"),
                    "artifact_processor_script_id": result.get("_artifact_processor_script_id"),
                    "request_body_id": result.get("request_body_id"),
                    "discovered_count": len(discovered),
                },
                commit=False,
            )
            full_domain = ctx.get_or_create_full_domain(capture_result.final_url or url)
            if full_domain is not None:
                apex_domain = ctx.get_or_create_apex_domain(capture_result.final_url or url)
                if apex_domain is not None:
                    apex_domain.crawl_count = (apex_domain.crawl_count or 0) + 1
                    if capture_succeeded:
                        apex_domain.success_count = (apex_domain.success_count or 0) + 1
                    else:
                        apex_domain.failure_count = (apex_domain.failure_count or 0) + 1
            if runtime is not None:
                runtime.url_pool.flush(db)
            if runtime is not None:
                runtime.url_pool.invalidate(url)
            if savepoint is not None:
                release_savepoint(db, savepoint)
            elif owns_session:
                db.commit()
            result["discovered_count"] = len(discovered)
            if page_topic_score is not None:
                result["page_topic_score"] = page_topic_score
            if page_quality is not None:
                result["page_quality"] = page_quality
            if is_html:
                result["relevant_child_count"] = relevant_child_count
            escalation = capture_result.metadata.get("escalation") if isinstance(capture_result.metadata, dict) else None
            if escalation:
                result["escalation"] = escalation
            return recorded
        except SavepointSettlementError:
            if runtime is not None:
                runtime.settle_root_transaction()
                runtime.url_pool.clear()
            raise
        except BaseException:
            if savepoint is not None:
                rollback_savepoint(db, savepoint)
                runtime.url_pool.restore(pool_checkpoint)
                runtime.persistence_uow.restore(persistence_checkpoint)
                runtime.restore_stored_artifacts(artifact_checkpoint)
                runtime.custom_table_uow.restore(custom_table_checkpoint)
                runtime.record_uow.restore(record_checkpoint)
            else:
                db.rollback()
                if runtime is not None:
                    runtime.settle_root_transaction()
            if runtime is not None and savepoint is None:
                runtime.url_pool.clear()
            raise
        finally:
            if owns_session:
                db.close()

    def _record_url_capture_state(
        self,
        db,
        *,
        url_id: int | None,
        capture_kind: str,
        capture_id: int | None,
        capture_result: CaptureResult,
        attempted_at: datetime,
    ) -> None:
        if capture_kind != "get" or url_id is None or not hasattr(db, "get"):
            return
        row = db.get(GetUrl, url_id)
        if row is None:
            return
        row.last_attempted_at = attempted_at
        row.last_http_status = capture_result.status_code
        escalation = (
            capture_result.metadata.get("escalation")
            if isinstance(capture_result.metadata, dict)
            else None
        )
        outcome = escalation.get("outcome") if isinstance(escalation, dict) else None
        successful = _capture_succeeded(capture_result)
        if successful:
            row.last_capture_id = capture_id
            row.last_success_at = attempted_at
            row.last_error_kind = None
            row.consecutive_failures = 0
        else:
            row.last_error_kind = str(outcome or f"http_{capture_result.status_code or 0}")
            row.consecutive_failures = int(row.consecutive_failures or 0) + 1

    def analyze_html(self, script_id: int, capture_kind: str, capture_id: int) -> dict:
        _ = script_id
        return {"capture_kind": capture_kind, "capture_id": capture_id, "status": "stored"}

    def render_view(self, capture_id: int) -> str:
        db = SessionLocal()
        try:
            context = build_render_context(db, capture_id)
            message = render_context_message(context)
            if message is not None:
                return self._wrap_shell(self._render_pre(message))

            return self._render_view_from_context(context)
        finally:
            db.close()

    def render_capture(self, capture_kind: str, capture_id: int) -> str:
        normalized_kind = capture_kind.strip().lower()
        if normalized_kind == "get":
            return self.render_view(capture_id)

        db = SessionLocal()
        try:
            context = build_render_context(
                db,
                capture_id,
                capture_kind=normalized_kind,
            )
            message = render_context_message(context)
            if message is not None:
                return self._wrap_shell(self._render_pre(message))
            return self._render_view_from_context(context)
        finally:
            db.close()

    def render(self, url: str, *, db=None, stage: str = "production") -> "RenderResult":
        """Per-URL render (primary interface). No-script default: resolve the
        latest capture for this URL and render its artifact via the same
        build_render_context path that render_view (replay) uses. Scripted
        subclasses override this to read their own store + template.
        """
        from webarchiver.site_ai.contracts import RenderResult

        own_session = db is None
        session = db if db is not None else SessionLocal()
        try:
            capture = None
            url_id = self._url_id_for_original_url(session, url)
            if url_id is not None:
                capture = (
                    session.query(GetCapture)
                    .filter(GetCapture.url_id == url_id, GetCapture.is_deleted.is_(False))
                    .order_by(GetCapture.id.desc())
                    .first()
                )
            if capture is None:
                return RenderResult(
                    html="<html><body><p>No capture is available for this URL yet.</p></body></html>",
                    record_keys=[],
                    warnings=["no_capture_for_url"],
                )
            context = build_render_context(session, capture.id)
            message = render_context_message(context)
            if message is not None:
                html = self._wrap_shell(self._render_pre(message))
            else:
                html = self._render_view_from_context(context)
            return RenderResult(
                html=html or self._wrap_shell(self._render_pre("Unable to render capture.")),
                record_keys=[url],
                warnings=[],
            )
        finally:
            if own_session:
                session.close()

    def _render_view_from_context(self, context: RenderContext) -> str:
        if context.decode_ok and context.decoded_html_or_text is not None:
            if context.is_html_like:
                return context.decoded_html_or_text
            banner = self._render_banner(context)
            return self._wrap_shell(banner + self._render_pre(context.decoded_html_or_text[:4096]))
        banner = self._render_banner(context)
        return self._wrap_shell(banner + self._render_pre(context.decode_error_summary or "Unable to render capture."))

    def _render_banner(self, context: RenderContext) -> str:
        return (
            "<div style='position:sticky;top:0;background:#111;color:#fff;padding:12px;font-family:sans-serif;z-index:9999'>"
            f"{context.provenance_label} — {context.final_url or ''} — {context.finished_at_iso or ''}"
            + (" — Source: session reuse" if context.session_reuse_flag else "")
            + "</div>"
        )

    def _inject_banner_into_document(self, document_html: str, banner_html: str) -> str:
        body_open_end = document_html.lower().find("<body")
        if body_open_end == -1:
            return self._wrap_shell(banner_html + document_html)

        body_tag_end = document_html.find(">", body_open_end)
        if body_tag_end == -1:
            return self._wrap_shell(banner_html + document_html)

        insertion_point = body_tag_end + 1
        return document_html[:insertion_point] + banner_html + document_html[insertion_point:]

    def _render_pre(self, text: str) -> str:
        return f"<pre>{text}</pre>"

    def _wrap_shell(self, inner_html: str) -> str:
        return f"<html><body>{inner_html}</body></html>"

    def _record_discovered_urls(
        self,
        ctx: ScriptContext,
        *,
        source_url: str,
        html: str,
        source_page_score: int = 0,
        document=None,
    ) -> list[dict[str, object]]:
        if not html:
            return []
        topic_profile = self._load_topic_profile_or_none(getattr(ctx, "db", None))
        result = self._discovered_url_ingestor().ingest_html_links(
            ctx,
            source_url=source_url,
            html=html,
            topic_profile=topic_profile,
            source_page_score=source_page_score,
            document=document,
            extract_candidates=self.extract_url_candidates,
            evaluate_candidate=self.evaluate_url_candidate,
        )
        return result.discovered

    def _load_topic_profile_or_none(self, db=None) -> TopicProfile | None:
        try:
            profile = load_topic_profile(get_settings())
        except Exception:
            return None
        return self._merge_database_approved_terms(profile, db)

    def _merge_database_approved_terms(self, profile: TopicProfile, db=None) -> TopicProfile:
        if db is None or not hasattr(db, "query"):
            return profile
        try:
            candidates = (
                db.query(TopicTermCandidate)
                .filter(TopicTermCandidate.status == TopicTermStatus.APPROVED)
                .all()
            )
        except Exception:
            return profile

        return with_approved_terms(
            profile,
            (
                str(getattr(candidate, "term", "") or "")
                for candidate in candidates
                if getattr(candidate, "status", None) == TopicTermStatus.APPROVED
            ),
        )

    def _source_page_topic_score(self, db, source_url: str) -> int:
        if db is None or not hasattr(db, "query"):
            return 0
        try:
            url_row = (
                db.query(GetUrl)
                .filter(
                    GetUrl.original_url == source_url,
                    GetUrl.is_deleted.is_(False),
                )
                .one_or_none()
            )
        except Exception:
            return 0
        if url_row is None:
            return 0
        try:
            return max(0, int(getattr(url_row, "topic_score", 0) or 0))
        except (TypeError, ValueError):
            return 0

    def _url_id_for_original_url(self, db, url: str) -> int | None:
        if db is None or not hasattr(db, "query"):
            return None

        from webarchiver.storage.shared import find_get_url_by_identity

        try:
            url_row = find_get_url_by_identity(db, url)
        except ValueError:
            raise
        except Exception:
            return None
        if url_row is None:
            return None
        try:
            return int(getattr(url_row, "id"))
        except (TypeError, ValueError):
            return None

    def _record_network_discovered_urls(
        self,
        ctx: ScriptContext,
        capture_result,
        *,
        source_page_score: int = 0,
    ) -> list[dict[str, object]]:
        metadata = getattr(capture_result, "metadata", None)
        raw_urls = metadata.get("route_discovered_urls", []) if isinstance(metadata, dict) else []
        result = self._discovered_url_ingestor().ingest_network_urls(
            ctx,
            raw_urls=raw_urls,
            source_page_score=source_page_score,
        )
        return result.discovered

    def site_ai_record_view(
        self,
        *,
        script_id: int,
        url: str,
        capture_result: CaptureResult,
        artifact_id: int,
    ) -> dict[str, object] | None:
        if not self.codec_records:
            return None
        source_url = capture_result.final_url or url
        source_text = capture_result.html or capture_result.text_content or (capture_result.raw_bytes or b"").decode("utf-8", errors="ignore")
        body = readable_text_preview(source_text)
        title, title_selector = _extract_title(source_text)
        body_selector = _body_selector(source_text)
        record: dict[str, object] = {
            "source_url": source_url,
            "readability_signal": readability_signal(source_text),
            "artifact_refs": {
                "useful_payload": {
                    "artifact_id": artifact_id,
                    "script_id": script_id,
                    "kind": "site_ai_useful_artifact",
                }
            },
        }
        if title:
            record["title"] = title
        if body:
            record["body"] = body
        schema = getattr(self, "extraction_schema", None)
        if isinstance(schema, dict):
            fields = schema.get("fields")
            if isinstance(fields, list):
                for field in fields:
                    if not isinstance(field, dict):
                        continue
                    name = str(field.get("name") or "").strip()
                    if name in {"content", "text"} and body:
                        record.setdefault(name, body)
                    elif name == "url":
                        record.setdefault(name, source_url)
        field_sources: dict[str, str] = {}
        if title_selector and title:
            field_sources["title"] = title_selector
        if body_selector and body:
            field_sources["body"] = body_selector
            if "content" in record:
                field_sources["content"] = body_selector
            if "text" in record:
                field_sources["text"] = body_selector
        if field_sources:
            record["_field_sources"] = field_sources
        return record


def _capture_content_type_code(db, content_type: str | None) -> int | None:
    if hasattr(db, "query"):
        return content_type_codes.get_or_create(db, content_type or "application/octet-stream")
    return None


def _capture_proxy_endpoint_id(capture_result) -> int | None:
    metadata = getattr(capture_result, "metadata", None)
    proxy_endpoint_id = metadata.get("proxy_endpoint_id") if isinstance(metadata, dict) else None
    return proxy_endpoint_id if isinstance(proxy_endpoint_id, int) else None


_ESCALATION_CAPTURE_STATUS = {
    "blocked": CaptureStatus.BLOCKED,
    "challenge": CaptureStatus.CHALLENGED,
}


def _escalation_capture_status(capture_result) -> CaptureStatus:
    metadata = getattr(capture_result, "metadata", None)
    escalation = metadata.get("escalation") if isinstance(metadata, dict) else None
    if isinstance(escalation, dict):
        classified = _ESCALATION_CAPTURE_STATUS.get(str(escalation.get("outcome")))
        if classified is not None:
            return classified
    return CaptureStatus.COMPLETED if _capture_succeeded(capture_result) else CaptureStatus.FAILED


def _extract_title(html_or_text: str) -> tuple[str | None, str | None]:
    if not html_or_text.strip():
        return None, None
    try:
        tree = parse_html(html_or_text)
    except Exception:
        return None, None
    for selector in ("h1", "title", "h2"):
        node = tree.css_first(selector)
        if node is not None:
            title = " ".join(node.text(separator=" ", strip=True).split())
            if title:
                return title[:500], selector
    return None, None


def _body_selector(html_or_text: str) -> str | None:
    if not html_or_text.strip():
        return None
    try:
        tree = parse_html(html_or_text)
    except Exception:
        return None
    for selector in ("article", "main", ".content", "body"):
        node = tree.css_first(selector)
        if node is not None and node.text(separator=" ", strip=True):
            return selector
    return None


def _current_runtime_or_none(script_id: int):
    try:
        from webarchiver.script_runtime.binding import current_runtime

        runtime = current_runtime()
    except RuntimeError:
        return None
    return runtime if runtime.script_id == script_id else None


def _capture_succeeded(capture_result: CaptureResult) -> bool:
    escalation = (
        capture_result.metadata.get("escalation")
        if isinstance(capture_result.metadata, dict)
        else None
    )
    outcome = escalation.get("outcome") if isinstance(escalation, dict) else None
    status = capture_result.status_code
    return (
        outcome not in {"challenge", "blocked"}
        and isinstance(status, int)
        and not isinstance(status, bool)
        and 200 <= status < 300
    )


_HUB_RELEVANT_CHILD_TOPIC_SCORE = 40


def _visible_relevant_child_count(
    source_url: str,
    html: str,
    topic_profile: TopicProfile | None,
    source_page_score: int,
    *,
    document=None,
) -> int:
    """Count visible link evidence without consulting admission or URL gates.

    The count is bounded reward evidence for an off-topic hub page. It is
    intentionally computed from every ``a[href]`` DOM node before canonical
    deduplication, safety filtering, domain gating, and probabilistic
    admission. Target addresses are used only to parse the link identity;
    ``score_topic_link`` receives no URL field.
    """
    if topic_profile is None or not html:
        return 0
    return sum(
        score_topic_link(
            topic_profile,
            compute_features(
                anchor_text=link.anchor_text,
                surrounding_text=link.surrounding_text,
                dom=link.dom,
                source_page_score=source_page_score,
            ),
        ).hit_score
        >= _HUB_RELEVANT_CHILD_TOPIC_SCORE
        for link in extract_links(source_url, html, document=document)
    )


BaselineCrawlerScript = CapturePipeline


__all__ = ["BaselineCrawlerScript", "CapturePipeline", "is_html_capture"]
