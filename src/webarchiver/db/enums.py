from __future__ import annotations

from enum import Enum


class UserLevel(str, Enum):
    VIEWER = "viewer"
    OPERATOR = "operator"
    ANALYST = "analyst"
    MANAGER = "manager"
    ADMIN = "admin"


class WorkspaceRole(str, Enum):
    OWNER = "owner"
    EDITOR = "editor"
    VIEWER = "viewer"


class CrawlJobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"


class FrontierStatus(str, Enum):
    QUEUED = "queued"
    CLAIMED = "claimed"
    FETCHED = "fetched"
    SKIPPED = "skipped"
    FAILED = "failed"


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


class ScriptStatus(str, Enum):
    DRAFT = "draft"
    TRIAL = "trial"
    VALIDATED = "validated"
    ACTIVE = "active"
    DISABLED = "disabled"


class RoutePackageTrialStatus(str, Enum):
    RUNNING = "running"
    PROMOTED = "promoted"
    REJECTED = "rejected"


class RoutePackageBlockedUrlStatus(str, Enum):
    BLOCKED_TRIAL_QUOTA = "blocked_trial_quota"
    RELEASED = "released"
    FALLBACK = "fallback"


class DdlMode(str, Enum):
    SIMULATE = "simulate"
    ENABLED = "enabled"


class TextKind(str, Enum):
    MAIN_TEXT = "main_text"
    TITLE_TEXT = "title_text"
    CLEANED_TEXT = "cleaned_text"
    COMMENT_TEXT = "comment_text"
    SUMMARY_TEXT = "summary_text"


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


class LinkDecision(str, Enum):
    CRAWL = "crawl"
    DEFER = "defer"
    SKIP = "skip"


class BrowserSessionStatus(str, Enum):
    ACTIVE = "active"
    COMPLETED = "completed"
    FAILED = "failed"


class TokenKind(str, Enum):
    API = "api"
    PLUGIN = "plugin"
