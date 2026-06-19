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
    #   "custom_table"               -> capture anchor + rows in a script-owned table
    storage_kind: str = "capture_artifact"
    custom_table_name: str | None = None
    custom_table_columns: dict = {}

    def site_ai_record_view(self, *, script_id, url, capture_result, artifact_id):
        """D1: when the package codec declares extraction_engine="codec", build the record by
        running the codec engine (assert_extract) over the page; else the legacy imperative path."""
        if self._uses_codec_engine():
            return self._codec_record_view(
                script_id=script_id, url=url, capture_result=capture_result, artifact_id=artifact_id,
            )
        return super().site_ai_record_view(
            script_id=script_id, url=url, capture_result=capture_result, artifact_id=artifact_id,
        )

    def _uses_codec_engine(self) -> bool:
        template = self._wrapper_template()
        return bool(template) and str(template.meta.get("extraction_engine")) == "codec"

    def _codec_record_view(self, *, script_id, url, capture_result, artifact_id):
        if not self.save_useful_information_only:
            return None
        from webarchiver.site_ai.template_tree import assert_extract

        template = self._wrapper_template()
        html = capture_result.html or capture_result.text_content or (capture_result.raw_bytes or b"").decode("utf-8", errors="ignore")
        extracted = assert_extract(template, html).extracted
        record: dict[str, object] = {
            "source_url": capture_result.final_url or url,
            "artifact_refs": {
                "useful_payload": {"artifact_id": artifact_id, "script_id": script_id, "kind": "site_ai_useful_artifact"}
            },
        }
        for key, value in extracted.items():
            if value not in (None, "", [], {}):
                record[key] = value
        return record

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
        result = super().save_data(ctx, url, capture_result)
        if self.storage_kind == "custom_table" and self.custom_table_name:
            ensure = ctx.ensure_custom_table(self.custom_table_name, self.custom_table_columns)
            rows = list(self.extract_rows(url, capture_result))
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

    def extract_rows(self, url, capture_result) -> list[dict]:
        """Rows to write to the script-owned custom table. Override per site."""
        return []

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

        from webarchiver.site_ai.site_packages import load_package_manifest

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
        template = self._wrapper_template()
        if template is not None and records:
            from webarchiver.site_ai.template_tree.render import render

            return {
                "html": "".join(render(template, rec) for rec in records),
                "record_keys": [str(r.get("record_key") or r.get("source_url") or "") for r in records],
                "record_type": record_type,
                "script_version": getattr(manifest, "package_version", None),
                "template_version": "template.hbs",
                "warnings": [],
            }
        return render_records(
            records,
            record_type=record_type,
            script_version=getattr(manifest, "package_version", None),
        )

    def _wrapper_template(self):
        """Load the single codec artifact (§1): prefers contracts/codec.html, falls back to
        template.json. Drives both render and (when extraction_engine=codec) extraction."""
        if not self.package_dir:
            return None
        from pathlib import Path

        try:
            from webarchiver.site_ai.site_packages import load_codec

            return load_codec(Path(self.package_dir))
        except Exception:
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
