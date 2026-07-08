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
    PENDING_HUMAN = "pending_human"


class ScriptStatus(str, Enum):
    DRAFT = "draft"
    TRIAL = "trial"
    VALIDATED = "validated"
    ACTIVE = "active"
    DISABLED = "disabled"


class DdlMode(str, Enum):
    SIMULATE = "simulate"
    ENABLED = "enabled"


class PageType(str, Enum):
    HOME = "home"
    LISTING = "listing"
    ARTICLE = "article"
    THREAD = "thread"
    AUTHOR = "author"
    TAG = "tag"
    ARCHIVE = "archive"
    SEARCH = "search"
    OTHER = "other"


class TopicPageLabel(str, Enum):
    STRONG = "strong"
    WEAK = "weak"
    IRRELEVANT = "irrelevant"


class TopicTermStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
