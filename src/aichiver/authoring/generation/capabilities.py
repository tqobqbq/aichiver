"""Direct host capabilities exposed to one package-authoring conversation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.engine import make_url

from aichiver.authoring.global_notes import GLOBAL_NOTES_FILENAME
from aichiver.config import Settings
from aichiver.infra.proxy_pool import parse_proxy_pool


SITE_AI_AUTHORING_PROXY_POOL_ENV = "AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON"
SITE_AI_AUTHORING_PROXY_TOOL_ENV = "AICHIVER_SITE_AI_AUTHORING_PROXY_TOOL"
SITE_AI_AUTHORING_CANDIDATE_TOOL_ENV = (
    "AICHIVER_SITE_AI_AUTHORING_CANDIDATE_TOOL"
)
SITE_AI_AUTHORING_EVIDENCE_TOOL_ENV = (
    "AICHIVER_SITE_AI_AUTHORING_EVIDENCE_TOOL"
)
SITE_AI_GLOBAL_NOTES_PATH_ENV = "AICHIVER_GLOBAL_NOTES_PATH"
_DIRECT_PROXY_POOL = '{"routes":[]}'
# The model-facing procedure. Interface semantics come from ``--api``; the human
# runtime documents are not inputs.
_CURRENT_AUTHORING_DOCUMENTS = ("site-ai-authoring-quickstart.md",)
_PACKAGE_ZERO_SOURCE_FILES = ("default_site.py", "lifecycle.py", "router.py")


@dataclass(frozen=True, slots=True)
class DirectAuthoringCapabilities:
    """Application-owned SQL, packfile, source, and tool inputs.

    Run outputs, previous candidates, evaluation reports, experiments, and
    unapproved knowledge are never named here.
    """

    application_dsn: str
    artifact_packfile_root: Path
    approved_knowledge_root: Path
    source_read_paths: tuple[Path, ...]
    proxy_tool_path: Path
    candidate_tool_path: Path
    evidence_tool_path: Path
    proxy_pool_json: str = _DIRECT_PROXY_POOL
    validation_settings_json: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "proxy_pool_json", _normalized_proxy_pool_json(self.proxy_pool_json)
        )

    def environment(
        self,
        candidate: Path | None = None,
        evidence: Path | None = None,
        *,
        package_id: int | None = None,
        released_source: Path | None = None,
        discovery_root: Path | None = None,
        include_candidate_tool: bool | None = None,
    ) -> dict[str, str]:
        """Return one turn's model-visible inputs; Discovery omits candidate and candidate tool."""

        with_candidate_tool = (
            (candidate is not None or package_id is not None)
            if include_candidate_tool is None
            else include_candidate_tool
        )
        sources = (
            *self.source_read_paths,
            self.proxy_tool_path,
            self.evidence_tool_path,
            *((self.candidate_tool_path,) if with_candidate_tool else ()),
        )
        environment = {
            "AICHIVER_ARTIFACT_PACKFILE_ROOT": str(self.artifact_packfile_root),
            "AICHIVER_APPROVED_KNOWLEDGE_ROOT": str(self.approved_knowledge_root),
            "AICHIVER_DATABASE_URL": self.application_dsn,
            SITE_AI_AUTHORING_PROXY_POOL_ENV: self.proxy_pool_json,
            SITE_AI_AUTHORING_PROXY_TOOL_ENV: str(self.proxy_tool_path),
            SITE_AI_AUTHORING_EVIDENCE_TOOL_ENV: str(self.evidence_tool_path),
            "AICHIVER_SOURCE_PATHS_JSON": json.dumps(
                [str(path) for path in sources],
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            "DATABASE_URL": _postgresql_client_dsn(self.application_dsn),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        for path in self.source_read_paths:
            if path.name == "site-ai-authoring-quickstart.md":
                environment["AICHIVER_AUTHORING_QUICKSTART"] = str(path)
                break
        if candidate is not None:
            environment["AICHIVER_CANDIDATE_ROOT"] = str(candidate)
            environment[SITE_AI_GLOBAL_NOTES_PATH_ENV] = str(candidate / GLOBAL_NOTES_FILENAME)
        if evidence is not None:
            environment["AICHIVER_EVIDENCE_DIR"] = str(evidence)
        if discovery_root is not None:
            environment["AICHIVER_DISCOVERY_ROOT"] = str(discovery_root)
        if released_source is not None:
            environment["AICHIVER_RELEASE_ROOT"] = str(released_source)
        if package_id is not None:
            environment["AICHIVER_TARGET_PACKAGE_ID"] = str(package_id)
        if with_candidate_tool:
            environment[SITE_AI_AUTHORING_CANDIDATE_TOOL_ENV] = str(self.candidate_tool_path)
            if self.validation_settings_json is not None:
                environment["AICHIVER_AUTHORING_VALIDATION_SETTINGS_JSON"] = self.validation_settings_json
        return environment


def _normalized_proxy_pool_json(raw: str) -> str:
    return json.dumps(
        {"routes": [{"name": name, "url": url} for name, url in parse_proxy_pool(raw).items()]},
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _postgresql_client_dsn(dsn: str) -> str:
    """Return the same application DSN in libpq's directly usable URL form."""

    return make_url(dsn).set(drivername="postgresql").render_as_string(
        hide_password=False
    )


def project_direct_authoring_capabilities(
    settings: Settings,
    *,
    project_root: str | Path,
) -> DirectAuthoringCapabilities:
    """Build the one production capability set shared by startup and preflight."""

    root = Path(project_root).resolve()
    artifact_root = Path(settings.local_artifact_root).expanduser().resolve()
    return DirectAuthoringCapabilities(
        application_dsn=settings.database_url,
        artifact_packfile_root=artifact_root / "packfiles",
        approved_knowledge_root=(
            root / "scripts" / "site_packages" / "knowledge"
        ),
        source_read_paths=(
            *(root / "docs" / name for name in _CURRENT_AUTHORING_DOCUMENTS),
            root / "src",
            *(
                root / "scripts" / "site_packages" / "0" / name
                for name in _PACKAGE_ZERO_SOURCE_FILES
            ),
            root / "README.md",
            root / "pyproject.toml",
        ),
        proxy_tool_path=root / "scripts" / "site_ai_authoring_proxy_pool.py",
        candidate_tool_path=(
            root / "scripts" / "site_ai_authoring_candidate_tool.py"
        ),
        evidence_tool_path=(
            root / "scripts" / "site_ai_authoring_evidence_tool.py"
        ),
        proxy_pool_json=settings.site_ai_authoring_proxy_pool_json.get_secret_value(),
        validation_settings_json=json.dumps({
            name: getattr(settings, name) for name in (
                "database_owner_role", "site_ai_package_store_root", "local_artifact_packfile_max_bytes",
                "crawl_apex_rate_limit_windows", "crawl_apex_rate_limit_lock_timeout_seconds",
                "default_request_timeout_seconds",
            )
        }),
    )


__all__ = [
    "DirectAuthoringCapabilities",
    "GLOBAL_NOTES_FILENAME",
    "SITE_AI_AUTHORING_CANDIDATE_TOOL_ENV",
    "SITE_AI_AUTHORING_EVIDENCE_TOOL_ENV",
    "SITE_AI_AUTHORING_PROXY_POOL_ENV",
    "SITE_AI_AUTHORING_PROXY_TOOL_ENV",
    "SITE_AI_GLOBAL_NOTES_PATH_ENV",
    "project_direct_authoring_capabilities",
]
