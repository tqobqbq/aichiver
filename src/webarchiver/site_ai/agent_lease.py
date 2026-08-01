"""Pure lease state and the single autonomous build result envelope."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from webarchiver.site_ai.contracts import (
    ActiveCrawlAssessment,
    LiveCheck,
    NextUrlPagination,
)


class LeaseState(str, Enum):
    REQUESTED = "requested"
    ACTIVE = "active"
    FINISHED = "finished"
    REFUSED = "refused"
    APPROVED = "approved"
    DISCARDED = "discarded"
    REVOKED = "revoked"


_ALLOWED_TRANSITIONS: dict[LeaseState, frozenset[LeaseState]] = {
    LeaseState.REQUESTED: frozenset({LeaseState.ACTIVE, LeaseState.DISCARDED}),
    LeaseState.ACTIVE: frozenset(
        {
            LeaseState.FINISHED,
            LeaseState.REFUSED,
            LeaseState.REVOKED,
            LeaseState.DISCARDED,
        }
    ),
    LeaseState.FINISHED: frozenset({LeaseState.APPROVED, LeaseState.DISCARDED}),
    LeaseState.REFUSED: frozenset(),
    LeaseState.APPROVED: frozenset(),
    LeaseState.DISCARDED: frozenset(),
    LeaseState.REVOKED: frozenset(),
}
TERMINAL_STATES = frozenset(
    {
        LeaseState.APPROVED,
        LeaseState.REFUSED,
        LeaseState.DISCARDED,
        LeaseState.REVOKED,
    }
)


class LeaseTransitionError(RuntimeError):
    pass


class FolderRequest(BaseModel):
    """Host-owned target request; never part of the model result schema."""

    model_config = ConfigDict(extra="forbid")

    choice: Literal["existing", "new", "package", "apex"]
    script_id: int | None = None
    new_folder_name: str | None = None
    package_id: int | None = None
    apex_domain_id: int | None = None

    @model_validator(mode="after")
    def _check(self) -> "FolderRequest":
        values = {
            "existing": self.script_id,
            "new": self.new_folder_name,
            "package": self.package_id,
            "apex": self.apex_domain_id,
        }
        valid = {
            "existing": isinstance(self.script_id, int)
            and not isinstance(self.script_id, bool)
            and self.script_id >= 0,
            "new": bool((self.new_folder_name or "").strip()),
            "package": isinstance(self.package_id, int)
            and not isinstance(self.package_id, bool)
            and self.package_id > 0,
            "apex": isinstance(self.apex_domain_id, int)
            and not isinstance(self.apex_domain_id, bool)
            and self.apex_domain_id > 0,
        }
        if not valid[self.choice]:
            raise ValueError(f"invalid {self.choice} folder request")
        ambiguous = sorted(
            name
            for name, value in values.items()
            if name != self.choice and value is not None
        )
        if ambiguous:
            raise ValueError(
                f"{self.choice} folder request contains unrelated targets: {ambiguous}"
            )
        if self.choice == "new":
            self.new_folder_name = str(self.new_folder_name).strip()
        return self


class KnowledgeDeclaration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    updated_topics: list[str] = Field(
        default_factory=list,
        json_schema_extra={"uniqueItems": True},
    )
    no_candidate_reason: str = ""

    @model_validator(mode="after")
    def _exactly_one(self) -> "KnowledgeDeclaration":
        topics = [str(item).strip() for item in self.updated_topics if str(item).strip()]
        if len(topics) != len(set(topics)):
            raise ValueError("knowledge.updated_topics must be unique")
        reason = str(self.no_candidate_reason or "").strip()
        if bool(topics) == bool(reason):
            raise ValueError(
                "knowledge requires updated_topics or no_candidate_reason, exclusively"
            )
        self.updated_topics = topics
        self.no_candidate_reason = reason
        return self


class FinishArtifacts(BaseModel):
    """Complete files and live checks handed to the deterministic finish gate."""

    model_config = ConfigDict(extra="forbid")

    scripts: list[str] = Field(min_length=1)
    codecs: list[str] = Field(min_length=1)
    router: str
    supersedes: dict[str, int] = Field(default_factory=dict)
    plans: dict[str, int | None | dict[str, object]] = Field(default_factory=dict)
    active_crawl: ActiveCrawlAssessment
    live_checks: list[LiveCheck] = Field(min_length=1)
    knowledge: KnowledgeDeclaration

    @field_validator("supersedes")
    @classmethod
    def _validate_supersedes(cls, value: dict[str, int]) -> dict[str, int]:
        normalized: dict[str, int] = {}
        for raw_key, raw_id in value.items():
            key = str(raw_key or "").strip()
            if not key:
                raise ValueError("supersedes keys must be non-empty")
            if isinstance(raw_id, bool) or int(raw_id) < 0:
                raise ValueError("supersedes values must be non-negative script ids")
            normalized[key] = int(raw_id)
        return normalized

    @field_validator("plans")
    @classmethod
    def _validate_plans(
        cls,
        value: dict[str, int | None | dict[str, object]],
    ) -> dict[str, int | None | dict[str, object]]:
        from webarchiver.application.crawl_plans import (
            PlanEntrypointError,
            parse_entrypoint,
        )

        normalized: dict[str, int | None | dict[str, object]] = {}
        for raw_entry, declaration in value.items():
            entry = str(raw_entry).strip()
            try:
                parse_entrypoint(entry)
            except PlanEntrypointError as exc:
                raise ValueError(str(exc)) from exc
            if not isinstance(declaration, Mapping):
                if declaration is not None and (
                    isinstance(declaration, bool) or int(declaration) <= 0
                ):
                    raise ValueError("plan interval_seconds must be positive or null")
                normalized[entry] = (
                    None if declaration is None else int(declaration)
                )
                continue
            unknown = set(declaration) - {
                "interval_seconds",
                "max_run_seconds",
                "no_progress_seconds",
            }
            if unknown:
                raise ValueError(
                    f"plan declaration has unknown fields: {sorted(unknown)}"
                )
            interval = declaration.get("interval_seconds")
            if interval is not None and (
                isinstance(interval, bool) or int(interval) <= 0
            ):
                raise ValueError("plan interval_seconds must be positive or null")
            row: dict[str, object] = {
                "interval_seconds": None if interval is None else int(interval)
            }
            for name in ("max_run_seconds", "no_progress_seconds"):
                seconds = declaration.get(name)
                if seconds is None:
                    continue
                if isinstance(seconds, bool) or float(seconds) <= 0:
                    raise ValueError(f"plan {name} must be positive or null")
                row[name] = float(seconds)
            normalized[entry] = row
        return normalized

    @model_validator(mode="after")
    def _validate_active_crawl(self) -> "FinishArtifacts":
        periodic_entries = [
            entry
            for entry, declaration in self.plans.items()
            if (
                isinstance(declaration, int)
                and not isinstance(declaration, bool)
            )
            or (
                isinstance(declaration, Mapping)
                and declaration.get("interval_seconds") is not None
            )
        ]
        if self.active_crawl.worthwhile:
            if not periodic_entries:
                raise ValueError(
                    "active_crawl worthwhile=true requires at least one plan "
                    "with positive interval_seconds"
                )
            return self
        if self.plans:
            raise ValueError(
                "active_crawl worthwhile=false requires plans to be empty"
            )
        return self

    @model_validator(mode="after")
    def _validate_live_checks(self) -> "FinishArtifacts":
        scripts = set(self.scripts)
        checked = {check.crawler for check in self.live_checks}
        unknown = sorted(checked - scripts)
        if unknown:
            raise ValueError(f"live_checks reference unknown crawler(s): {unknown}")
        uncovered = sorted(scripts - checked)
        if uncovered:
            raise ValueError(f"live_checks do not cover crawler(s): {uncovered}")

        listing_checks = [
            check for check in self.live_checks if check.page_role == "listing"
        ]
        detail_checks = [
            check for check in self.live_checks if check.page_role == "detail"
        ]
        detail_targets = {
            (check.crawler, check.page_type) for check in detail_checks
        }
        discovered_targets: set[tuple[str, str]] = set()
        for listing in listing_checks:
            for link in listing.discovery_links or ():
                target = (link.target_crawler, link.target_page_type)
                if target not in detail_targets:
                    raise ValueError(
                        "listing discovery_links target must match a declared "
                        "detail live check by crawler and page_type: "
                        f"{link.target_crawler!r}, {link.target_page_type!r}"
                    )
                discovered_targets.add(target)
            pagination = listing.pagination
            if (
                isinstance(pagination, NextUrlPagination)
                and pagination.target_crawler not in scripts
            ):
                raise ValueError(
                    "listing next_url pagination references unknown crawler: "
                    f"{pagination.target_crawler!r}"
                )

        if listing_checks:
            undiscovered = sorted(
                {
                    (check.crawler, check.page_type)
                    for check in detail_checks
                    if (check.crawler, check.page_type) not in discovered_targets
                }
            )
            if undiscovered:
                raise ValueError(
                    "detail live checks are not reachable from listing "
                    f"discovery_links: {undiscovered}"
                )
        return self


class ControlEnvelope(BaseModel):
    """Validated terminal result; ``phase`` is host-only telemetry."""

    model_config = ConfigDict(extra="forbid")

    phase: Literal["build"] = "build"
    action: Literal["finish", "refuse"]
    reason: str
    artifacts: FinishArtifacts | None = None

    @model_validator(mode="after")
    def _validate_terminal_action(self) -> "ControlEnvelope":
        if self.action == "finish":
            if self.artifacts is None:
                raise ValueError("finish control envelope requires artifacts")
            return self
        reason = str(self.reason or "").strip()
        if not reason:
            raise ValueError("refuse control envelope requires a non-empty reason")
        if self.artifacts is not None:
            raise ValueError("refuse control envelope must not contain artifacts")
        self.reason = reason
        return self


def control_envelope_schema() -> dict[str, object]:
    """Compact provider schema; the strict nested gate runs after decoding."""

    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["finish", "refuse"]},
            "reason": {"type": "string", "description": "Concise outcome."},
            "payload_json": {
                "type": "string",
                "description": (
                    "For finish, a JSON-encoded artifacts object containing only "
                    "scripts, codecs, router, supersedes, plans, active_crawl, "
                    "live_checks, and knowledge. For refuse, exactly {}."
                ),
            },
        },
        "required": ["action", "reason", "payload_json"],
        "additionalProperties": False,
    }


def parse_control_envelope_json(raw: str) -> ControlEnvelope:
    decoded = json.loads(raw)
    if not isinstance(decoded, dict):
        raise ValueError("control envelope must be a JSON object")
    if "phase" in decoded:
        raise ValueError("control envelope must not expose a phase field")
    payload_text = decoded.pop("payload_json", None)
    if not isinstance(payload_text, str):
        raise ValueError("control envelope payload_json must be a string")
    payload = json.loads(payload_text)
    if not isinstance(payload, dict):
        raise ValueError("control envelope payload_json must encode an object")
    conflicts = sorted(
        set(payload) & {"phase", "action", "reason", "payload_json", "artifacts"}
    )
    if conflicts:
        raise ValueError(
            f"control envelope payload_json overrides wire field(s): {conflicts}"
        )
    if decoded.get("action") == "refuse":
        if payload:
            raise ValueError(
                "refuse control envelope payload_json must encode exactly an empty object"
            )
        return ControlEnvelope.model_validate(decoded)
    return ControlEnvelope.model_validate({**decoded, "artifacts": payload})


@dataclass(slots=True)
class Lease:
    lease_id: str
    run_id: str
    apex_domain_id: int
    apex_hostname: str
    folder_key: str
    draft_root: str
    target_script_id: int | None = None
    agent_provider: str = "codex"
    state: LeaseState = LeaseState.REQUESTED
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    revoked_at: datetime | None = None

    def transition(self, target: LeaseState) -> None:
        if target not in _ALLOWED_TRANSITIONS[self.state]:
            raise LeaseTransitionError(
                f"cannot move lease from {self.state.value} to {target.value}"
            )
        self.state = target
        if target in {LeaseState.REVOKED, LeaseState.DISCARDED}:
            self.revoked_at = datetime.now(UTC)

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def writable(self) -> bool:
        return self.state is LeaseState.ACTIVE


__all__ = [
    "ControlEnvelope",
    "FinishArtifacts",
    "FolderRequest",
    "KnowledgeDeclaration",
    "Lease",
    "LeaseState",
    "LeaseTransitionError",
    "control_envelope_schema",
    "parse_control_envelope_json",
]
