from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.graph.topic_link_edges import record_topic_link_edge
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

    def trial_summary(self) -> dict[str, object]:
        return get_script_trial_summary(self.db, self.script_id)

    def record_trial(self, *, capture_kind: str, capture_id: int | None, success: bool, self_validation_passed: bool, validation_report_json: dict | None):
        return record_script_trial(
            self.db,
            script_id=self.script_id,
            capture_kind=capture_kind,
            capture_id=capture_id,
            success=success,
            self_validation_passed=self_validation_passed,
            validation_report_json=validation_report_json,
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

    def get_or_create_url(self, url: str, method_name: str = "get"):
        return get_or_create_url(self.db, url, method_name)

    def ingest_discovered_url(self, url: str, method_name: str = "get"):
        return ingest_discovered_url(self.db, url, method_name)

    def record_topic_link_edge(
        self,
        *,
        source_url_id: int | None = None,
        target_url_id: int | None = None,
        score_json: dict | None = None,
    ):
        return record_topic_link_edge(
            self.db,
            source_url_id=source_url_id,
            target_url_id=target_url_id,
            score_json=score_json,
        )

    def store_artifact(self, data: bytes, content_type: str | None):
        return store_artifact(self.db, data, content_type)
