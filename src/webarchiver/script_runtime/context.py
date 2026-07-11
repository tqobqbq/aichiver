from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from sqlalchemy.orm import Session

from webarchiver.db.enums import DdlMode
from webarchiver.db.models import CrawlerScript
from webarchiver.db.session import current_trial_schema
from webarchiver.script_runtime.custom_tables import ensure_custom_table, write_custom_rows
from webarchiver.script_runtime.helpers import (
    can_enable_real_ddl,
    get_script_trial_summary,
    get_or_create_content_type_code,
    get_or_create_method_code,
    get_or_create_scheme_code,
    record_script_trial,
)
from webarchiver.storage.shared import (
    get_or_create_apex_domain,
    get_or_create_full_domain,
    get_or_create_request_body,
    get_or_create_url,
    ingest_discovered_url,
    store_artifact,
)


@dataclass(slots=True)
class ScriptContext:
    db: Session
    script_id: int

    def get_script(self) -> CrawlerScript | None:
        return self.db.query(CrawlerScript).filter(CrawlerScript.id == self.script_id).one_or_none()

    def can_enable_real_ddl(self) -> bool:
        return can_enable_real_ddl(self.db, self.script_id)

    def in_trial_sandbox(self) -> bool:
        return current_trial_schema() is not None

    def ensure_custom_table(self, name: str, columns: Mapping[str, str] | Sequence[tuple[str, str]]) -> dict[str, object]:
        return ensure_custom_table(self.db, script_id=self.script_id, name=name, columns=columns)

    def write_custom_rows(self, name: str, rows: Sequence[Mapping[str, Any]]) -> dict[str, object]:
        return write_custom_rows(self.db, script_id=self.script_id, name=name, rows=rows)

    def trial_summary(self) -> dict[str, object]:
        return get_script_trial_summary(self.db, self.script_id)

    def record_trial(self, *, capture_kind: str, capture_id: int | None, success: bool, self_validation_passed: bool, validation_report_json: dict | None, ddl_mode: DdlMode = DdlMode.SIMULATE):
        return record_script_trial(
            self.db,
            script_id=self.script_id,
            capture_kind=capture_kind,
            capture_id=capture_id,
            success=success,
            self_validation_passed=self_validation_passed,
            validation_report_json=validation_report_json,
            ddl_mode=ddl_mode,
        )

    def scheme_code(self, value: str) -> int:
        return get_or_create_scheme_code(self.db, value)

    def method_code(self, value: str) -> int:
        return get_or_create_method_code(self.db, value)

    def content_type_code(self, value: str) -> int:
        return get_or_create_content_type_code(self.db, value)

    def get_or_create_apex_domain(self, url: str):
        return get_or_create_apex_domain(self.db, url)

    def get_or_create_full_domain(self, url: str):
        return get_or_create_full_domain(self.db, url)

    def get_or_create_request_body(self, data: bytes, content_type: str):
        return get_or_create_request_body(self.db, data, content_type)

    def get_or_create_url(
        self,
        url: str,
        method_name: str = "get",
        request_body_id: int | None = None,
        *,
        request_retry_safe: bool = False,
        idempotency_key: str | None = None,
    ):
        options: dict[str, object] = {
            "request_body_id": request_body_id,
        }
        if request_retry_safe:
            options["request_retry_safe"] = True
        if idempotency_key is not None:
            options["idempotency_key"] = idempotency_key
        return get_or_create_url(
            self.db,
            url,
            method_name,
            **options,
        )

    def ingest_discovered_url(self, url: str, method_name: str = "get"):
        return ingest_discovered_url(self.db, url, method_name)

    def store_artifact(self, data: bytes, content_type: str | None):
        return store_artifact(self.db, data, content_type)
