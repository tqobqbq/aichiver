from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Mapping, Sequence

from sqlalchemy.orm import Session

from webarchiver.capture.budget import BudgetExhausted
from webarchiver.db.enums import DdlMode
from webarchiver.db.models import CrawlerScript
from webarchiver.db.session import current_trial_schema
from webarchiver.script_runtime.custom_tables import (
    delete_custom_rows,
    ensure_custom_table,
    select_custom_rows,
    update_custom_rows,
    write_custom_rows,
)
from webarchiver.script_runtime.helpers import (
    can_enable_real_ddl,
    get_script_trial_summary,
    get_or_create_content_type_code,
    get_or_create_scheme_code,
    record_script_trial,
)
from webarchiver.script_runtime.plan_progress import report_plan_progress
from webarchiver.storage.shared import (
    get_or_create_apex_domain,
    get_or_create_full_domain,
    get_or_create_post_url,
    get_or_create_request_body,
    get_or_create_url,
    ingest_discovered_url,
    store_artifact,
)


@dataclass(slots=True)
class ScriptContext:
    db: Session
    script_id: int

    def plan_progress(self, kind: str = "explicit") -> None:
        """Emit a cooperative progress edge for an isolated active plan.

        The call is a no-op outside a process-supervised plan, so existing
        scripts can use it without coupling themselves to the scheduler.
        """

        report_plan_progress(kind)

    def get_script(self) -> CrawlerScript | None:
        return self.db.query(CrawlerScript).filter(CrawlerScript.id == self.script_id).one_or_none()

    def can_enable_real_ddl(self) -> bool:
        return can_enable_real_ddl(self.db, self.script_id)

    def in_trial_sandbox(self) -> bool:
        return current_trial_schema() is not None

    def ensure_custom_table(self, name: str, columns: Mapping[str, str] | Sequence[tuple[str, str]]) -> dict[str, object]:
        result = ensure_custom_table(self.db, script_id=self.script_id, name=name, columns=columns)
        if result.get("status") == "applied":
            report_plan_progress("table_ensure")
        return result

    def write_custom_rows(self, name: str, rows: Sequence[Mapping[str, Any]]) -> dict[str, object]:
        result = write_custom_rows(self.db, script_id=self.script_id, name=name, rows=rows)
        if int(result.get("written") or 0) > 0:
            report_plan_progress("table_insert")
        return result

    def select_custom_rows(
        self,
        name: str,
        *,
        where: Mapping[str, Any] | None = None,
        order_by: str | None = None,
        descending: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        return select_custom_rows(
            self.db,
            script_id=self.script_id,
            name=name,
            where=where,
            order_by=order_by,
            descending=descending,
            limit=limit,
        )

    def update_custom_rows(
        self, name: str, *, values: Mapping[str, Any], where: Mapping[str, Any]
    ) -> dict[str, object]:
        result = update_custom_rows(
            self.db, script_id=self.script_id, name=name, values=values, where=where
        )
        if int(result.get("updated") or 0) > 0:
            report_plan_progress("table_update")
        return result

    def delete_custom_rows(self, name: str, *, where: Mapping[str, Any]) -> dict[str, object]:
        result = delete_custom_rows(self.db, script_id=self.script_id, name=name, where=where)
        if int(result.get("deleted") or 0) > 0:
            report_plan_progress("table_delete")
        return result

    def trial_summary(self) -> dict[str, object]:
        return get_script_trial_summary(self.db, self.script_id)

    def record_trial(
        self,
        *,
        capture_kind: str,
        capture_id: int | None,
        success: bool,
        self_validation_passed: bool,
        validation_report_json: dict | None,
        ddl_mode: DdlMode = DdlMode.SIMULATE,
        commit: bool = True,
    ):
        # Active plan runtimes own the outer transaction. A plan may still use
        # this convenience method directly, but it must not commit halfway
        # through a slice.
        try:
            from webarchiver.script_runtime.binding import current_runtime

            if current_runtime().defer_commit:
                commit = False
        except RuntimeError:
            pass
        return record_script_trial(
            self.db,
            script_id=self.script_id,
            capture_kind=capture_kind,
            capture_id=capture_id,
            success=success,
            self_validation_passed=self_validation_passed,
            validation_report_json=validation_report_json,
            ddl_mode=ddl_mode,
            commit=commit,
        )

    def scheme_code(self, value: str) -> int:
        return get_or_create_scheme_code(self.db, value)

    def content_type_code(self, value: str) -> int:
        return get_or_create_content_type_code(self.db, value)

    def get_or_create_apex_domain(self, url: str):
        return get_or_create_apex_domain(self.db, url)

    def get_or_create_full_domain(self, url: str):
        return get_or_create_full_domain(self.db, url)

    def get_or_create_request_body(self, data: bytes, content_type: str):
        return get_or_create_request_body(self.db, data, content_type)

    def get_or_create_url(self, url: str):
        return get_or_create_url(self.db, url)

    def get_or_create_post_url(self, url: str, *, request_content_type: str):
        return get_or_create_post_url(self.db, url, request_content_type=request_content_type)

    def ingest_discovered_url(self, url: str):
        try:
            from webarchiver.script_api import submit_url

            result = submit_url(url)
        except BudgetExhausted:
            raise
        except RuntimeError:
            return ingest_discovered_url(self.db, url)
        return SimpleNamespace(
            id=-1 if result.accepted else None,
            score=0,
            topic_score=0,
            uncertainty=100,
        )

    def flush_discovered_urls(self, candidates) -> None:
        try:
            from webarchiver.script_api import flush_database_writes
            from webarchiver.script_runtime.binding import current_runtime
            from webarchiver.storage.shared import persisted_url_identity
            runtime = current_runtime()
            for candidate in candidates:
                runtime.url_pool.submit(
                    runtime.db,
                    candidate.url,
                    score=candidate.score.priority_score,
                    topic_score=candidate.score.relevance_score,
                    uncertainty=candidate.score.uncertainty_score,
                )
            ids = flush_database_writes()
        except BudgetExhausted:
            raise
        except RuntimeError:
            return
        for candidate in candidates:
            candidate.url_id = ids.get(persisted_url_identity(candidate.url))

    def ingest_discovered_url_immediately(self, url: str):
        return ingest_discovered_url(self.db, url)

    def store_artifact(self, data: bytes, content_type: str | None):
        result = store_artifact(self.db, data, content_type)
        report_plan_progress("artifact_store")
        return result
