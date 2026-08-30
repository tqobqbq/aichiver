"""Direct host capabilities exposed to one package-authoring conversation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from aichiver.site_ai.package.path_safety import path_is_under


_DIRECT_ENV_NAMES = frozenset(
    {
        "AICHIVER_ARTIFACT_PACKFILE_ROOT",
        "AICHIVER_APPROVED_KNOWLEDGE_ROOT",
        "AICHIVER_CANDIDATE_ROOT",
        "AICHIVER_DATABASE_URL",
        "AICHIVER_KNOWLEDGE_PROPOSAL_ROOT",
        "AICHIVER_SOURCE_PATHS_JSON",
        "DATABASE_URL",
    }
)
_CURRENT_AUTHORING_DOCUMENTS = (
    "architecture.md",
    "repository-structure.md",
    "requirements-and-framework.md",
    "script-authoring.md",
    "script-runtime-capabilities.md",
    "script-runtime.md",
    "security.md",
    "setup-local.md",
    "site-ai-package-runtime-contract.md",
    "template-tree-codec-contract-reference.md",
)


def _absolute_plain_path(value: str | Path, *, label: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute() or path.is_symlink():
        raise ValueError(f"{label} must be an absolute non-symlink path")
    return path.resolve(strict=False)


@dataclass(frozen=True, slots=True)
class DirectAuthoringAccess:
    """One invocation's complete model-visible data plane."""

    candidate_workspace: Path
    knowledge_proposal_workspace: Path
    environment: dict[str, str]
    read_paths: tuple[Path, ...]
    write_paths: tuple[Path, ...]
    network_enabled: bool
    network_domains: tuple[str, ...]
    unix_sockets: tuple[Path, ...]
    clean_room_audit: dict[str, object]

    def __post_init__(self) -> None:
        if set(self.environment) != _DIRECT_ENV_NAMES:
            raise ValueError("direct authoring environment is incomplete")
        if self.network_enabled is not True:
            raise ValueError("direct authoring network must be enabled")
        if self.network_domains != ("*",):
            raise ValueError("direct authoring network must be unrestricted")
        if self.write_paths != (
            self.candidate_workspace,
            self.knowledge_proposal_workspace,
        ):
            raise ValueError("direct authoring write paths are invalid")


@dataclass(frozen=True, slots=True)
class DirectAuthoringCapabilities:
    """Application-owned SQL, packfile, source, and network inputs.

    The candidate and current claim's knowledge proposals are the only writable
    roots. Every other path is an explicit current-production read input; run
    outputs, previous candidates, evaluation reports, experiments, and
    unapproved knowledge are never added.
    """

    application_dsn: str
    artifact_packfile_root: Path
    approved_knowledge_root: Path
    source_read_paths: tuple[Path, ...]

    def __post_init__(self) -> None:
        dsn = str(self.application_dsn).strip()
        if not dsn or "\x00" in dsn:
            raise ValueError("application DSN is required")
        _postgresql_url(dsn)
        packfiles = _absolute_plain_path(
            self.artifact_packfile_root,
            label="artifact packfile root",
        )
        approved = _absolute_plain_path(
            self.approved_knowledge_root,
            label="approved knowledge root",
        )
        if not approved.is_dir():
            raise ValueError("approved knowledge root must be an existing directory")
        sources: list[Path] = []
        for raw_path in self.source_read_paths:
            path = _absolute_plain_path(raw_path, label="authoring source path")
            if path not in sources:
                sources.append(path)
        if not sources:
            raise ValueError("at least one authoring source path is required")
        if approved in sources:
            raise ValueError("approved knowledge root must be a distinct read input")
        object.__setattr__(self, "application_dsn", dsn)
        object.__setattr__(self, "artifact_packfile_root", packfiles)
        object.__setattr__(self, "approved_knowledge_root", approved)
        object.__setattr__(self, "source_read_paths", tuple(sources))

    def bind(
        self,
        *,
        candidate_workspace: str | Path,
        knowledge_proposal_workspace: str | Path,
        run_root: str | Path,
    ) -> DirectAuthoringAccess:
        candidate = _absolute_plain_path(
            candidate_workspace,
            label="candidate workspace",
        )
        if not candidate.is_dir():
            raise ValueError("candidate workspace must be an existing directory")
        proposal = _absolute_plain_path(
            knowledge_proposal_workspace,
            label="knowledge proposal workspace",
        )
        if not proposal.is_dir():
            raise ValueError("knowledge proposal workspace must be an existing directory")
        history_root = _absolute_plain_path(run_root, label="authoring run root")
        if path_is_under(proposal, history_root) or path_is_under(
            history_root,
            proposal,
        ):
            raise ValueError(
                "knowledge proposal workspace must be outside authoring history"
            )
        if path_is_under(proposal, candidate) or path_is_under(candidate, proposal):
            raise ValueError("knowledge proposal workspace overlaps the candidate")
        read_paths = (
            *self.source_read_paths,
            self.approved_knowledge_root,
            self.artifact_packfile_root,
        )
        for path in read_paths:
            if path_is_under(path, candidate) or path_is_under(candidate, path):
                raise ValueError("candidate workspace overlaps a read-only input")
            if path_is_under(path, history_root) or path_is_under(history_root, path):
                raise ValueError("authoring history overlaps a direct read input")
        environment = {
            "AICHIVER_ARTIFACT_PACKFILE_ROOT": str(self.artifact_packfile_root),
            "AICHIVER_APPROVED_KNOWLEDGE_ROOT": str(
                self.approved_knowledge_root
            ),
            "AICHIVER_CANDIDATE_ROOT": str(candidate),
            "AICHIVER_DATABASE_URL": self.application_dsn,
            "AICHIVER_KNOWLEDGE_PROPOSAL_ROOT": str(proposal),
            "AICHIVER_SOURCE_PATHS_JSON": json.dumps(
                [str(path) for path in self.source_read_paths],
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            "DATABASE_URL": _postgresql_client_dsn(self.application_dsn),
        }
        unix_sockets = _database_unix_sockets(self.application_dsn)
        return DirectAuthoringAccess(
            candidate_workspace=candidate,
            knowledge_proposal_workspace=proposal,
            environment=environment,
            read_paths=read_paths,
            write_paths=(candidate, proposal),
            network_enabled=True,
            network_domains=("*",),
            unix_sockets=unix_sockets,
            clean_room_audit={
                "profile": "site-ai-direct-inputs-v1",
                "writable_root_count": 2,
                "writable_roots": ("candidate", "knowledge_proposal"),
                "claim_knowledge_proposal_writable": True,
                "knowledge_proposal_excluded_from_candidate": True,
                "current_source_readable": True,
                "approved_knowledge_only": True,
                "raw_packfiles_readable": True,
                "application_dsn_visible": True,
                "direct_network_enabled": True,
                "network_unrestricted": True,
                "database_unix_socket_count": len(unix_sockets),
                "proxy_environment_inherited": True,
                "cross_round_history_exposed": False,
                "read_path_count": len(read_paths),
                "environment_names": sorted(environment),
            },
        )


def _database_unix_sockets(dsn: str) -> tuple[Path, ...]:
    """Resolve libpq socket candidates without narrowing ordinary TCP access."""

    url = _postgresql_url(dsn)
    port = url.port or 5432
    raw_hosts: list[str] = []
    for value in (url.host, url.query.get("host")):
        if isinstance(value, str):
            raw_hosts.extend(part.strip() for part in value.split(","))
        elif isinstance(value, tuple):
            raw_hosts.extend(str(part).strip() for part in value)
    socket_roots = [host for host in raw_hosts if host.startswith("/")]
    if not raw_hosts:
        socket_roots = ["/var/run/postgresql", "/tmp"]
    sockets: list[Path] = []
    for raw_root in socket_roots:
        root = Path(raw_root)
        socket = root if root.name.startswith(".s.PGSQL.") else root / f".s.PGSQL.{port}"
        resolved = socket.resolve(strict=False)
        if resolved not in sockets:
            sockets.append(resolved)
    return tuple(sockets)


def _postgresql_url(dsn: str):
    try:
        url = make_url(dsn)
    except (ArgumentError, TypeError, ValueError) as exc:
        raise ValueError("application DSN is invalid") from exc
    if not url.drivername.startswith("postgresql"):
        raise ValueError("application DSN must use PostgreSQL")
    return url


def _postgresql_client_dsn(dsn: str) -> str:
    """Return the same application DSN in libpq's directly usable URL form."""

    return _postgresql_url(dsn).set(drivername="postgresql").render_as_string(
        hide_password=False
    )


def project_direct_authoring_capabilities(
    *,
    application_dsn: str,
    local_artifact_root: str | Path,
    project_root: str | Path,
) -> DirectAuthoringCapabilities:
    """Build the one production capability set shared by startup and preflight."""

    root = _absolute_plain_path(project_root, label="project root")
    artifact_root = _absolute_plain_path(
        local_artifact_root,
        label="local artifact root",
    )
    return DirectAuthoringCapabilities(
        application_dsn=application_dsn,
        artifact_packfile_root=artifact_root / "packfiles",
        approved_knowledge_root=(
            root / "scripts" / "site_packages" / "knowledge"
        ),
        source_read_paths=(
            root / "src",
            *(root / "docs" / name for name in _CURRENT_AUTHORING_DOCUMENTS),
            root / "scripts" / "site_packages" / "0",
            root / "README.md",
            root / "pyproject.toml",
        ),
    )


__all__ = [
    "DirectAuthoringAccess",
    "DirectAuthoringCapabilities",
    "project_direct_authoring_capabilities",
]
