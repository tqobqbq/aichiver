from __future__ import annotations

from enum import Enum


class TriggerType(str, Enum):
    SEED = "seed"
    RECRAWL = "recrawl"
    PLUGIN = "plugin"
    MANUAL = "manual"


class CaptureStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CHALLENGED = "challenged"
    BLOCKED = "blocked"


class ScriptStatus(str, Enum):
    DRAFT = "draft"
    TRIAL = "trial"
    VALIDATED = "validated"
    ACTIVE = "active"
    DISABLED = "disabled"


class DdlMode(str, Enum):
    SIMULATE = "simulate"
    ENABLED = "enabled"


class TopicPageLabel(str, Enum):
    STRONG = "strong"
    WEAK = "weak"
    IRRELEVANT = "irrelevant"


class TopicTermStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class LlmJobKind(str, Enum):
    GENERATE = "generate"
    REWRITE = "rewrite"


class LlmJobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class HumanLabelKind(str, Enum):
    SEARCH_RELEVANCE = "search_relevance"
    CAPTURE_QUALITY = "capture_quality"
    LINK_IMPORTANCE = "link_importance"
    EXTRACTION_QUALITY = "extraction_quality"
