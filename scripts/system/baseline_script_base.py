from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import json

from webarchiver.capture.base import CaptureResult, is_html_content_type
from webarchiver.db.enums import CaptureStatus, TopicTermStatus, TriggerType
from webarchiver.db.codebooks import content_type_codes
from webarchiver.db.models import GetCapture, PostCapture, TopicScorerVersion, TopicTermCandidate, Url
from webarchiver.db.session import SessionLocal
from webarchiver.candidate_discovery.pipeline import DiscoveredUrlIngestor
from webarchiver.extract.readable_text import readability_signal, readable_text_preview
from webarchiver.parsing.html import parse_html
from webarchiver.replay.render_context import RenderContext, render_context_message
from webarchiver.replay.render_interpretation import build_render_context
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION, TopicScorerParameters
from webarchiver.scoring.topic_page_scorer import score_topic_page
from webarchiver.scoring.topic_scorer_versions import DEFAULT_TOPIC_SCORER_PARAMETERS, scorer_parameters_from_json
from webarchiver.script_runtime.context import ScriptContext
from webarchiver.settings import get_settings
from webarchiver.scoring.topic_profile import TopicProfile, load_topic_profile


@dataclass(slots=True)
class SaveResult:
    """Outcome of a script's save_data step.

    storage_kind records where the useful data landed so the platform and the
    script's render() agree on how to read it back:
      - "capture_artifact": GET/POST capture + response Artifact (raw or useful JSON)
      - "artifact_only": Artifact stored without a record_view row
      - "custom_table": rows written to a script-owned table
      - "none": nothing persisted (e.g. URL-dedupe-only scripts)
    """

    capture_id: int | None
    artifact_id: int | None
    storage_kind: str
    request_body_id: int | None = None
    record_view: dict | None = None
    saved_records: list[dict] | None = None
    assert_html: str | None = None
    extra: dict = field(default_factory=dict)


def is_html_capture(capture_result: object) -> bool:
    """Processing route is decided by the response content type, not the URL."""
    content_type = getattr(capture_result, "content_type", None)
    if content_type:
        return is_html_content_type(str(content_type))
    return bool(getattr(capture_result, "html", None))


class BaselineCrawlerScript:
    script_tables = ["baseline_records"]
    save_useful_information_only = False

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

    def capture_transport(self, url: str):  # pragma: no cover - interface hook
        raise NotImplementedError

    def discovered_priority(self, attr: str, absolute_url: str) -> int:
        if attr == "href":
            return 50
        if attr == "src":
            return 25
        return 20

    def artifact_payload(
        self,
        *,
        script_id: int,
        url: str,
        capture_result: CaptureResult,
    ) -> tuple[bytes, str, int]:
        response_bytes = capture_result.raw_bytes or (capture_result.html or capture_result.text_content or "").encode("utf-8")
        if not self.save_useful_information_only or not is_html_capture(capture_result):
            fallback = "text/html" if is_html_capture(capture_result) else "application/octet-stream"
            return response_bytes, capture_result.content_type or fallback, 0

        source_text = capture_result.html or capture_result.text_content or response_bytes.decode("utf-8", errors="ignore")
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
            script_id,
        )

    def fetch(self, url: str, *, db=None) -> CaptureResult:
        from webarchiver.capture.escalation import CaptureOrchestrator

        return CaptureOrchestrator().capture(url, requests_transport=self.capture_transport, db=db)

    def save_data(
        self,
        ctx: ScriptContext,
        url: str,
        capture_result: CaptureResult,
        *,
        request_spec=None,
    ) -> SaveResult:
        capture_kind = str(getattr(request_spec, "method", "get")).lower()
        request_body_id = None
        if capture_kind == "post":
            request_body = ctx.get_or_create_request_body(
                getattr(request_spec, "request_body", b""),
                getattr(request_spec, "request_content_type", None)
                or "application/x-www-form-urlencoded",
            )
            request_body_id = request_body.id
            url_row = ctx.get_or_create_url(
                url,
                method_name="post",
                request_body_id=request_body_id,
                request_retry_safe=bool(
                    getattr(request_spec, "retry_safe", False)
                ),
                idempotency_key=getattr(
                    request_spec,
                    "idempotency_key",
                    None,
                ),
            )
        elif capture_kind == "get":
            url_row = ctx.get_or_create_url(url, method_name="get")
        else:
            raise ValueError(f"unsupported capture kind: {capture_kind}")

        response_bytes, artifact_content_type, artifact_processor_script_id = self.artifact_payload(
            script_id=ctx.script_id,
            url=url,
            capture_result=capture_result,
        )
        artifact = ctx.store_artifact(response_bytes, artifact_content_type)
        site_ai_record = self.site_ai_record_view(
            script_id=ctx.script_id,
            url=url,
            capture_result=capture_result,
            artifact_id=artifact.id,
        )
        captured_at = datetime.now(UTC)
        capture_kwargs = {
            "url_id": url_row.id,
            "script_id": ctx.script_id,
            "artifact_processor_script_id": artifact_processor_script_id,
            "trigger_type": TriggerType.SEED,
            "status": _escalation_capture_status(capture_result),
            "http_status": capture_result.status_code,
            "content_type_code": _capture_content_type_code(ctx.db, artifact_content_type),
            "proxy_endpoint_id": _capture_proxy_endpoint_id(capture_result),
            "final_url": capture_result.final_url,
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
        return SaveResult(
            capture_id=capture.id,
            artifact_id=artifact.id,
            storage_kind="capture_artifact",
            request_body_id=request_body_id,
            record_view=site_ai_record,
            assert_html=capture_result.html or "",
            extra={
                "self_validation_passed": bool(response_bytes),
                "status_code": capture_result.status_code,
                "artifact_content_type": artifact_content_type,
                "source_content_type": capture_result.content_type,
                "artifact_processor_script_id": artifact_processor_script_id,
            },
        )

    def discover_urls(
        self,
        ctx: ScriptContext,
        url: str,
        capture_result: CaptureResult,
        *,
        page_topic_score: int = 0,
    ) -> list[dict[str, object]]:
        discovered = self._record_discovered_urls(
            ctx,
            source_url=capture_result.final_url or url,
            html=capture_result.html or "",
            source_page_score=page_topic_score,
        )
        discovered.extend(
            self._record_network_discovered_urls(
                ctx,
                capture_result,
                source_page_score=page_topic_score,
            )
        )
        return discovered

    def capture_url(self, script_id: int, url: str, **kwargs) -> dict:
        _ = kwargs
        return self._capture_request(script_id=script_id, url=url)

    def _capture_request(self, *, script_id: int, url: str, request_spec=None) -> dict:
        capture_kind = str(getattr(request_spec, "method", "get")).lower()
        db = SessionLocal()
        try:
            ctx = ScriptContext(db=db, script_id=script_id)
            if request_spec is None:
                capture_result = self.fetch(url, db=db)
                save = self.save_data(ctx, url, capture_result)
            else:
                capture_result = self.fetch_request(request_spec, db=db)
                save = self.save_data(
                    ctx,
                    url,
                    capture_result,
                    request_spec=request_spec,
                )
            is_html = is_html_capture(capture_result)
            page_topic_score = None
            if is_html:
                page_topic_score = score_topic_page(
                    capture_result.html or capture_result.text_content or "",
                    self._load_topic_profile_or_none(db),
                )
            discovered = (
                self.discover_urls(ctx, url, capture_result, page_topic_score=page_topic_score or 0)
                if is_html
                else []
            )
            ctx.record_trial(
                capture_kind=capture_kind,
                capture_id=save.capture_id,
                success=True,
                self_validation_passed=bool(save.extra.get("self_validation_passed")),
                validation_report_json={
                    "raw_present": bool(save.extra.get("self_validation_passed")),
                    "status_code": save.extra.get("status_code"),
                    "content_type": save.extra.get("artifact_content_type"),
                    "source_content_type": save.extra.get("source_content_type"),
                    "artifact_processor_script_id": save.extra.get("artifact_processor_script_id"),
                    "request_body_id": save.request_body_id,
                    "discovered_count": len(discovered),
                },
            )
            full_domain = ctx.get_or_create_full_domain(capture_result.final_url or url)
            if full_domain is not None:
                apex_domain = ctx.get_or_create_apex_domain(capture_result.final_url or url)
                if apex_domain is not None:
                    apex_domain.crawl_count = (apex_domain.crawl_count or 0) + 1
                    apex_domain.success_count = (apex_domain.success_count or 0) + 1
            db.commit()
            result = {
                "capture_kind": capture_kind,
                "capture_id": save.capture_id,
                "artifact_id": save.artifact_id,
                "discovered_count": len(discovered),
                "content_type": capture_result.content_type,
            }
            if capture_kind == "post":
                result["request_body_id"] = save.request_body_id
                result["response_artifact_id"] = save.artifact_id
            if page_topic_score is not None:
                result["page_topic_score"] = page_topic_score
            escalation = capture_result.metadata.get("escalation") if isinstance(capture_result.metadata, dict) else None
            if escalation:
                result["escalation"] = escalation
            if save.record_view is not None:
                result["record_view"] = save.record_view
                result["_site_ai_assert_html"] = save.assert_html or ""
            if save.saved_records is not None:
                result["saved_records"] = save.saved_records
            if save.storage_kind != "capture_artifact":
                result["_site_ai_storage_kind"] = save.storage_kind
                result["_site_ai_assert_html"] = save.assert_html or ""
            if isinstance(save.extra.get("codec_assert"), dict):
                result["_site_ai_codec_assert"] = save.extra["codec_assert"]
            return result
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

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
    ) -> list[dict[str, object]]:
        if not html:
            return []
        topic_profile = self._load_topic_profile_or_none(getattr(ctx, "db", None))
        scorer_parameters = self._active_topic_scorer_parameters(getattr(ctx, "db", None))
        result = self._discovered_url_ingestor().ingest_html_links(
            ctx,
            source_url=source_url,
            html=html,
            topic_profile=topic_profile,
            scorer_parameters=scorer_parameters,
            source_page_score=source_page_score,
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

        approved_terms = list(profile.approved_terms)
        seen_terms = {term.strip().casefold() for term in approved_terms if term.strip()}
        for candidate in candidates:
            if getattr(candidate, "status", None) != TopicTermStatus.APPROVED:
                continue
            term = str(getattr(candidate, "term", "") or "").strip()
            term_key = term.casefold()
            if term and term_key not in seen_terms:
                approved_terms.append(term)
                seen_terms.add(term_key)
        if tuple(approved_terms) == profile.approved_terms:
            return profile
        return TopicProfile(
            canonical_name=profile.canonical_name,
            aliases=profile.aliases,
            transliterations=profile.transliterations,
            negative_terms=profile.negative_terms,
            seed_urls=profile.seed_urls,
            approved_terms=tuple(approved_terms),
        )

    def _source_page_topic_score(self, db, source_url: str) -> int:
        if db is None or not hasattr(db, "query"):
            return 0
        try:
            url_row = (
                db.query(Url)
                .filter(
                    Url.original_url == source_url,
                    Url.is_deleted.is_(False),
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

    def _active_topic_scorer_parameters(self, db) -> TopicScorerParameters:
        if db is None or not hasattr(db, "query"):
            return DEFAULT_TOPIC_SCORER_PARAMETERS
        try:
            row = (
                db.query(TopicScorerVersion)
                .filter(
                    TopicScorerVersion.scorer_kind == "rule_weighted_topic_link",
                    TopicScorerVersion.status == "active",
                )
                .order_by(TopicScorerVersion.activated_at.desc(), TopicScorerVersion.id.desc())
                .first()
            )
        except Exception:
            return DEFAULT_TOPIC_SCORER_PARAMETERS
        if row is None:
            return DEFAULT_TOPIC_SCORER_PARAMETERS
        return scorer_parameters_from_json(
            {
                "version": getattr(row, "version", TOPIC_LINK_SCORER_VERSION),
                "weights": getattr(row, "weights_json", None) or {},
                "thresholds": getattr(row, "thresholds_json", None) or {},
            }
        )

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
        if not self.save_useful_information_only:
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
    "pending_human": CaptureStatus.PENDING_HUMAN,
    "blocked": CaptureStatus.BLOCKED,
    "challenged": CaptureStatus.CHALLENGED,
}


def _escalation_capture_status(capture_result) -> CaptureStatus:
    metadata = getattr(capture_result, "metadata", None)
    escalation = metadata.get("escalation") if isinstance(metadata, dict) else None
    if isinstance(escalation, dict):
        return _ESCALATION_CAPTURE_STATUS.get(str(escalation.get("outcome")), CaptureStatus.COMPLETED)
    return CaptureStatus.COMPLETED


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
