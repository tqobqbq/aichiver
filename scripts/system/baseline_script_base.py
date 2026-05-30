from __future__ import annotations

from urllib.parse import urljoin, urlsplit

from selectolax.parser import HTMLParser

from webarchiver.capture.base import CaptureResult
from webarchiver.db.enums import CaptureStatus, TopicTermApprovalStatus, TriggerType
from webarchiver.db.codebooks import content_type_codes
from webarchiver.db.models import GetCapture, TopicFrontierState, TopicScorerVersion, TopicTermCandidate, Url
from webarchiver.db.session import SessionLocal
from webarchiver.scheduler.domain_budget import record_domain_success
from webarchiver.parsing.links import extract_links
from webarchiver.replay.render_context import RenderContext, render_context_message
from webarchiver.replay.render_interpretation import build_render_context
from webarchiver.scoring.link_features import compute_features
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION, TopicLinkScore, TopicScorerParameters, score_topic_link_with_parameters
from webarchiver.scoring.topic_scorer_versions import DEFAULT_TOPIC_SCORER_PARAMETERS, scorer_parameters_from_json
from webarchiver.script_runtime.context import ScriptContext
from webarchiver.settings import get_settings
from webarchiver.scoring.topic_profile import TopicProfile, load_topic_profile


def ensure_topic_frontier_state(
    db,
    *,
    url_id: int,
    discovered_at,
    discovery_depth: int,
    discovery_source_url_id: int | None = None,
    discovery_source_capture_kind: str | None = None,
    discovery_source_capture_id: int | None = None,
    priority_score: int = 0,
    topic_score: int = 0,
    uncertainty_score: int = 100,
    score_breakdown_json: dict | None = None,
    feature_log_json: dict | None = None,
) -> TopicFrontierState | None:
    if not hasattr(db, "query"):
        return None
    state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == url_id).one_or_none()
    if state is None:
        state = TopicFrontierState(
            url_id=url_id,
            discovered_at=discovered_at,
            discovery_depth=discovery_depth,
            discovery_source_url_id=discovery_source_url_id,
            discovery_source_capture_kind=discovery_source_capture_kind,
            discovery_source_capture_id=discovery_source_capture_id,
            crawl_status="queued",
            priority_score=priority_score,
            topic_score=topic_score,
            uncertainty_score=uncertainty_score,
            score_breakdown_json=score_breakdown_json,
            metadata_json={"topic_feature_log": feature_log_json} if feature_log_json is not None else None,
            selected_count=0,
            success_count=0,
            failure_count=0,
        )
        db.add(state)
        return state

    if state.discovered_at is None or (discovered_at is not None and discovered_at < state.discovered_at):
        state.discovered_at = discovered_at
    if discovery_depth < state.discovery_depth:
        state.discovery_depth = discovery_depth
        state.discovery_source_url_id = discovery_source_url_id
        state.discovery_source_capture_kind = discovery_source_capture_kind
        state.discovery_source_capture_id = discovery_source_capture_id
    if priority_score > (state.priority_score or 0):
        state.priority_score = priority_score
    if topic_score > (state.topic_score or 0):
        state.topic_score = topic_score
        state.uncertainty_score = uncertainty_score
        state.score_breakdown_json = score_breakdown_json
        if feature_log_json is not None:
            metadata = dict(state.metadata_json or {})
            metadata["topic_feature_log"] = feature_log_json
            state.metadata_json = metadata
    return state


class BaselineCrawlerScript:
    script_tables = ["baseline_records"]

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

    def capture_url(self, script_id: int, url: str, **kwargs) -> dict:
        db = SessionLocal()
        try:
            ctx = ScriptContext(db=db, script_id=script_id)
            capture_result = self._consume_pending_response_as_capture(ctx, url) or self.capture_transport(url)
            url_row = ctx.get_or_create_url(url, method_name="get")
            response_bytes = capture_result.raw_bytes or (capture_result.html or capture_result.text_content or "").encode("utf-8")
            artifact = ctx.store_artifact(response_bytes, capture_result.content_type)
            capture = GetCapture(
                url_id=url_row.id,
                script_id=script_id,
                artifact_id=artifact.id,
                trigger_type=TriggerType.SEED,
                status=CaptureStatus.COMPLETED,
                http_status=capture_result.status_code,
                content_type_code=_capture_content_type_code(db, capture_result.content_type),
                final_url=capture_result.final_url,
            )
            db.add(capture)
            db.flush()
            discovered = self._record_discovered_urls(ctx, capture_id=capture.id, source_url=capture_result.final_url or url, html=capture_result.html or "")
            discovered.extend(self._record_network_discovered_urls(ctx, capture_result, source_capture_id=capture.id))
            self_validation_passed = bool(capture_result.raw_bytes)
            ctx.record_trial(
                capture_kind="get",
                capture_id=capture.id,
                success=True,
                self_validation_passed=self_validation_passed,
                validation_report_json={
                    "raw_present": bool(capture_result.raw_bytes),
                    "status_code": capture_result.status_code,
                    "content_type": capture_result.content_type,
                    "discovered_count": len(discovered),
                },
            )
            full_domain = ctx.get_or_create_full_domain(capture_result.final_url or url)
            if full_domain is not None:
                apex_domain = ctx.get_or_create_apex_domain(capture_result.final_url or url)
                if apex_domain is not None:
                    record_domain_success(apex_domain)
            db.commit()
            return {
                "capture_kind": "get",
                "capture_id": capture.id,
                "artifact_id": artifact.id,
                "discovered_count": len(discovered),
            }
        finally:
            db.close()

    def _consume_pending_response_as_capture(self, ctx: ScriptContext, url: str) -> CaptureResult | None:
        pending = ctx.consume_pending_network_response(url, method_name="get")
        if pending is None:
            return None
        body = pending.body_bytes
        content_type = pending.content_type or "application/octet-stream"
        text_content = self._decode_pending_body(body, content_type)
        html = text_content if "html" in content_type.lower() else None
        return CaptureResult(
            request_url=url,
            final_url=getattr(pending, "url", None) or url,
            status_code=pending.status_code,
            content_type=content_type,
            html=html,
            raw_bytes=body,
            text_content=text_content,
            metadata={
                "headers": pending.headers_json or {},
                "transport": "playwright_pending_network_response",
                "source_capture_kind": getattr(pending, "source_capture_kind", None),
                "source_capture_id": getattr(pending, "source_capture_id", None),
            },
        )

    def _decode_pending_body(self, body: bytes, content_type: str) -> str | None:
        lowered = content_type.lower()
        if not any(marker in lowered for marker in ("text/", "json", "javascript", "xml", "html")):
            return None
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError:
            return body.decode("utf-8", errors="replace")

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

    def _record_discovered_urls(self, ctx: ScriptContext, *, capture_id: int, source_url: str, html: str) -> list[dict[str, object]]:
        if not html:
            return []
        topic_profile = self._load_topic_profile_or_none(getattr(ctx, "db", None))
        scorer_parameters = self._active_topic_scorer_parameters(getattr(ctx, "db", None))
        source_page_score = self._source_page_topic_score(getattr(ctx, "db", None), source_url)
        source_url_id = self._url_id_for_original_url(getattr(ctx, "db", None), source_url)
        topic_scores_by_url: dict[str, TopicLinkScore] = {}
        link_context_by_url: dict[str, dict[str, str | None]] = {}
        topic_link_observations: list[tuple[object, TopicLinkScore | None]] = []
        for link in extract_links(source_url, html):
            parsed = urlsplit(link.target_url)
            if parsed.scheme not in {"http", "https"} or parsed.fragment:
                continue
            link_context_by_url.setdefault(
                link.target_url,
                {
                    "anchor_text": link.anchor_text,
                    "surrounding_text": link.surrounding_text,
                    "dom_region": link.dom_region,
                    "rel": link.rel,
                },
            )
            topic_score = self._score_extracted_topic_link(
                topic_profile,
                link,
                source_page_score=source_page_score,
                scorer_parameters=scorer_parameters,
            )
            if topic_score is not None:
                current = topic_scores_by_url.get(link.target_url)
                if current is None or topic_score.hit_score > current.hit_score:
                    topic_scores_by_url[link.target_url] = topic_score
            topic_link_observations.append((link, topic_score))
        tree = HTMLParser(html)
        discovered: list[dict[str, object]] = []
        seen: set[str] = set()
        for selector, attr in (("a[href]", "href"), ("img[src]", "src"), ("script[src]", "src"), ("link[href]", "href"), ("iframe[src]", "src")):
            for node in tree.css(selector):
                value = node.attributes.get(attr)
                if not value:
                    continue
                absolute_url = urljoin(source_url, value)
                absolute_parts = urlsplit(absolute_url)
                if absolute_parts.scheme not in {"http", "https"} or absolute_parts.fragment:
                    continue
                if absolute_url in seen:
                    continue
                seen.add(absolute_url)
                item: dict[str, object] = {
                    "url": absolute_url,
                    "source_attr": attr,
                    "source_selector": selector,
                    "suggested_priority": self.discovered_priority(attr, absolute_url),
                    "reason": f"discovered_{attr}",
                }
                topic_score = topic_scores_by_url.get(absolute_url)
                topic_evidence = self._topic_score_json(topic_score, scorer_version=scorer_parameters.version)
                if topic_evidence is not None and topic_score is not None and topic_score.hit_score > 0:
                    link_context = link_context_by_url.get(absolute_url)
                    if link_context is not None:
                        item["link_context"] = link_context
                    item["topic_evidence"] = topic_evidence
                discovered.append(item)
        url_ids_by_url: dict[str, int] = {}
        for item in discovered[:500]:
            url_row = ctx.ingest_discovered_url(str(item["url"]), method_name="get")
            url_id = getattr(url_row, "id", None)
            if url_id is not None:
                url_ids_by_url[str(item["url"])] = url_id
                topic_score = topic_scores_by_url.get(str(item["url"]))
                ensure_topic_frontier_state(
                    db=getattr(ctx, "db", None),
                    url_id=url_id,
                    discovered_at=None,
                    discovery_depth=1,
                    discovery_source_capture_kind="get",
                    discovery_source_capture_id=capture_id,
                    priority_score=topic_score.hit_score if topic_score is not None else 0,
                    topic_score=topic_score.hit_score if topic_score is not None else 0,
                    uncertainty_score=topic_score.uncertainty_score if topic_score is not None else 100,
                    score_breakdown_json=topic_score.breakdown if topic_score is not None else None,
                    feature_log_json=topic_score.feature_log if topic_score is not None else None,
                )
        if hasattr(ctx, "record_topic_link_observation"):
            for link, topic_score in topic_link_observations:
                ctx.record_topic_link_observation(
                    source_url_id=source_url_id,
                    target_url_id=url_ids_by_url.get(link.target_url),
                    source_url=link.source_url,
                    target_url=link.target_url,
                    anchor_text=link.anchor_text,
                    surrounding_text=link.surrounding_text,
                    dom_region=link.dom_region,
                    score_json=self._topic_score_json(topic_score, scorer_version=scorer_parameters.version),
                )
        return discovered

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
                .filter(TopicTermCandidate.status == TopicTermApprovalStatus.APPROVED)
                .all()
            )
        except Exception:
            return profile

        approved_terms = list(profile.approved_terms)
        seen_terms = {term.strip().casefold() for term in approved_terms if term.strip()}
        for candidate in candidates:
            if getattr(candidate, "status", None) != TopicTermApprovalStatus.APPROVED:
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
        source_url_id = self._url_id_for_original_url(db, source_url)
        if source_url_id is None:
            return 0
        if db is None or not hasattr(db, "query"):
            return 0
        try:
            state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == source_url_id).one_or_none()
        except Exception:
            return 0
        if state is None:
            return 0
        try:
            return max(0, int(getattr(state, "topic_score", 0) or 0))
        except (TypeError, ValueError):
            return 0

    def _url_id_for_original_url(self, db, url: str) -> int | None:
        if db is None or not hasattr(db, "query"):
            return None
        try:
            url_row = (
                db.query(Url)
                .filter(Url.original_url == url, Url.is_deleted.is_(False))
                .one_or_none()
            )
        except Exception:
            return None
        if url_row is None:
            return None
        try:
            return int(getattr(url_row, "id"))
        except (TypeError, ValueError):
            return None

    def _score_extracted_topic_link(
        self,
        profile: TopicProfile | None,
        link,
        *,
        source_page_score: int = 0,
        scorer_parameters: TopicScorerParameters = DEFAULT_TOPIC_SCORER_PARAMETERS,
    ) -> TopicLinkScore | None:
        if profile is None:
            return None
        features = compute_features(
            source_url=link.source_url,
            target_url=link.target_url,
            anchor_text=link.anchor_text,
            surrounding_text=link.surrounding_text,
            dom_region=link.dom_region,
            source_page_score=source_page_score,
        )
        return score_topic_link_with_parameters(profile, features, scorer_parameters)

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

    def _topic_score_json(self, score: TopicLinkScore | None, *, scorer_version: str = TOPIC_LINK_SCORER_VERSION) -> dict | None:
        if score is None:
            return None
        return {
            "scorer_version": scorer_version,
            "hit_score": score.hit_score,
            "uncertainty_score": score.uncertainty_score,
            "breakdown": score.breakdown,
            "feature_log": score.feature_log,
        }

    def _record_network_discovered_urls(self, ctx: ScriptContext, capture_result, *, source_capture_id: int | None = None) -> list[dict[str, object]]:
        metadata = getattr(capture_result, "metadata", None)
        raw_urls = metadata.get("route_discovered_urls", []) if isinstance(metadata, dict) else []
        raw_bodies = metadata.get("route_response_bodies", []) if isinstance(metadata, dict) else []
        body_by_url = {item.get("url"): item for item in raw_bodies if isinstance(item, dict)}
        discovered: list[dict[str, object]] = []
        seen: set[str] = set()
        for raw_url in raw_urls:
            if not isinstance(raw_url, str) or not raw_url:
                continue
            parts = urlsplit(raw_url)
            if parts.scheme not in {"http", "https"} or parts.fragment:
                continue
            if raw_url in seen:
                continue
            seen.add(raw_url)
            discovered.append(
                {
                    "url": raw_url,
                    "source_attr": "network",
                    "source_selector": "playwright",
                    "suggested_priority": 35,
                    "reason": "network_route_as_crawl",
                }
            )
        for item in discovered[:500]:
            url = str(item["url"])
            url_row = ctx.ingest_discovered_url(url, method_name="get")
            url_id = getattr(url_row, "id", None)
            if url_id is not None:
                ensure_topic_frontier_state(
                    db=getattr(ctx, "db", None),
                    url_id=url_id,
                    discovered_at=None,
                    discovery_depth=1,
                    discovery_source_capture_kind="get",
                    discovery_source_capture_id=source_capture_id,
                )
            body_item = body_by_url.get(url)
            body = body_item.get("body") if isinstance(body_item, dict) else None
            if isinstance(body, bytes) and source_capture_id is not None and hasattr(ctx, "store_pending_network_response"):
                ctx.store_pending_network_response(
                    url_id=url_row.id,
                    url=url,
                    method_name="get",
                    body=body,
                    content_type=body_item.get("content_type") if isinstance(body_item.get("content_type"), str) else None,
                    status_code=body_item.get("status_code") if isinstance(body_item.get("status_code"), int) else None,
                    headers=body_item.get("headers") if isinstance(body_item.get("headers"), dict) else None,
                    source_capture_kind="get",
                    source_capture_id=source_capture_id,
                )
        return discovered


def _capture_content_type_code(db, content_type: str | None) -> int | None:
    if hasattr(db, "query"):
        return content_type_codes.get_or_create(db, content_type or "application/octet-stream")
    return None
