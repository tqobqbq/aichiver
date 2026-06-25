from __future__ import annotations

import inspect

from scripts.system.baseline_script_base import BaselineCrawlerScript
from webarchiver.site_ai.script_identity import site_script_id_from_path


class SiteScript(BaselineCrawlerScript):
    """Base for AI-generated per-site packages.

    Capture still flows through BaselineCrawlerScript (fetch -> save_data ->
    discover_urls); a subclass selects where useful data lands via the
    SaveResult.storage_kind returned from save_data. Render is overridden to be
    record-backed: it reads the platform-stored record_view rows for this apex
    and renders them through the single records.render_records path, so the
    package render and the review/query render emit identical HTML.

    The platform routes capture and render through package router.py, then
    loads the routed numbered module and calls its module-level capture_url,
    render_url, or get_record_by_url entrypoint. The generated module binds
    those names to a SiteScript instance whose package_dir points at the apex
    package root so the manifest (apex_domain_id, package_version) is reachable.
    """

    package_dir: str | None = None

    # Storage strategy a subclass opts into:
    #   "capture_artifact" (default) -> GetCapture + Artifact + platform record_view
    #   "artifact_only"              -> GetCapture + Artifact, no record_view row
    #   "custom_table"               -> capture anchor + codec-derived rows in a script-owned table
    storage_kind: str = "capture_artifact"
    custom_table_name: str | None = None
    custom_table_columns: dict = {}
    _last_codec_assert: dict | None = None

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
        if not self.save_useful_information_only:
            return payload, content_type, processor_id
        return payload, content_type, self.site_script_id()

    def site_script_id(self) -> int:
        path = getattr(self, "script_provenance_path", None) or inspect.getfile(type(self))
        return site_script_id_from_path(path)

    def save_data(self, ctx, url, capture_result):
        self._last_codec_assert = None
        result = super().save_data(ctx, url, capture_result)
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

        return RenderResult.model_validate(self.render_url(url, db=db, stage=stage))

    def render_url(self, url: str, *, db=None, stage: str = "production") -> dict:
        if self.storage_kind == "custom_table" and self.custom_table_name:
            return self._with_db(db, lambda session: self._render_custom_table(session))
        return self._with_db(db, lambda session: self._render_rows(self._query_url(session, url, stage=stage)))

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

    def discover_urls(self, html: str, base_url: str = "") -> list[str]:
        """Outlinks + asset URLs found in a fetched page (§11 发现 url 函数)."""
        from webarchiver.site_ai.discovery import discover_urls as _discover

        return _discover(html, base_url)

    def receive_url(self, url: str, *, apex: str | None = None, seen=None) -> dict:
        """Disposition for an incoming URL: scope + single owner + content fork (§11)."""
        from webarchiver.site_ai.discovery import receive

        return receive(url, apex=apex, seen=seen)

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

        apex_domain_id = self._apex_domain_id()
        if apex_domain_id is None:
            return []
        return records_for_url(session, apex_domain_id=apex_domain_id, url=url, stage=stage)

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
