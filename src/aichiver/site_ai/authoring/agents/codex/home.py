"""Owned isolated Codex home and anonymous session lifecycle."""

from __future__ import annotations

import json
import os
import secrets
import stat
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import aichiver.site_ai.authoring.agents.codex.errors as errors
import aichiver.site_ai.authoring.agents.codex.native_runtime as native_runtime
import aichiver.site_ai.authoring.agents.codex.provider as provider
from aichiver.site_ai.authoring.agents.codex.private_storage import (
    atomic_private_write,
)


def _paths_overlap(first: Path, second: Path) -> bool:
    try:
        first.relative_to(second)
        return True
    except ValueError:
        pass
    try:
        second.relative_to(first)
        return True
    except ValueError:
        return False


SITE_AI_CODEX_HOME_ENV = "AICHIVER_SITE_AI_CODEX_HOME"
SITE_AI_CODEX_HOME_MARKER = ".aichiver-site-ai-codex-home.json"
SITE_AI_CODEX_HOME_PROFILE = "aichiver-site-ai-codex-home-v1"
SITE_AI_CODEX_HOME_MARKER_VERSION = 1


def _codex_home_process_start_time(pid: int) -> str | None:
    """Return Linux's boot-relative process start tick without exposing argv."""
    try:
        payload = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        # An unreadable live process must never be classified as stale.
        return ""
    _head, separator, tail = payload.rpartition(")")
    fields = tail.strip().split() if separator else []
    # ``tail`` starts at proc(5) field 3; starttime is field 22.
    return fields[19] if len(fields) > 19 and fields[19].isdigit() else ""


def _codex_home_boot_id() -> str:
    try:
        value = (
            Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        )
    except OSError:
        return ""
    try:
        return str(UUID(value))
    except ValueError:
        return ""


def _current_codex_home_owner() -> dict[str, object]:
    pid = os.getpid()
    start_time = _codex_home_process_start_time(pid)
    boot_id = _codex_home_boot_id()
    if not start_time or not boot_id:
        raise errors.CodexAgentTurnError("isolated Codex home owner is unavailable")
    return {
        "pid": pid,
        "process_start_time": start_time,
        "boot_id": boot_id,
    }


def _new_codex_home_marker() -> dict[str, object]:
    return {
        "profile": SITE_AI_CODEX_HOME_PROFILE,
        "version": SITE_AI_CODEX_HOME_MARKER_VERSION,
        "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "owner": _current_codex_home_owner(),
    }


def _read_codex_home_marker(marker: Path, *, action: str) -> dict[str, object]:
    marker_label = f"{action} marker" if action else "marker"
    if marker.is_symlink() or not marker.is_file():
        raise errors.CodexAgentTurnError(
            f"isolated Codex home {marker_label} is invalid"
        )
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise errors.CodexAgentTurnError(
            f"isolated Codex home {marker_label} is unreadable"
        ) from exc
    if not isinstance(payload, dict) or set(payload) != {
        "profile",
        "version",
        "created_at",
        "owner",
    }:
        raise errors.CodexAgentTurnError(
            f"isolated Codex home {marker_label} is invalid"
        )
    owner = payload.get("owner")
    if (
        payload.get("profile") != SITE_AI_CODEX_HOME_PROFILE
        or payload.get("version") != SITE_AI_CODEX_HOME_MARKER_VERSION
        or not isinstance(payload.get("created_at"), str)
        or not isinstance(owner, dict)
        or set(owner) != {"pid", "process_start_time", "boot_id"}
        or not isinstance(owner.get("pid"), int)
        or isinstance(owner.get("pid"), bool)
        or int(owner["pid"]) <= 0
        or not isinstance(owner.get("process_start_time"), str)
        or not str(owner["process_start_time"]).isdigit()
        or not isinstance(owner.get("boot_id"), str)
    ):
        raise errors.CodexAgentTurnError(
            f"isolated Codex home {marker_label} is invalid"
        )
    try:
        created_at = datetime.fromisoformat(
            str(payload["created_at"]).replace("Z", "+00:00")
        )
        boot_id = str(UUID(str(owner["boot_id"])))
    except ValueError as exc:
        raise errors.CodexAgentTurnError(
            f"isolated Codex home {marker_label} is invalid"
        ) from exc
    if (
        not str(payload["created_at"]).endswith("Z")
        or created_at.tzinfo is None
        or created_at.utcoffset() != UTC.utcoffset(created_at)
        or boot_id != owner["boot_id"]
    ):
        raise errors.CodexAgentTurnError(
            f"isolated Codex home {marker_label} is invalid"
        )
    return payload


def _codex_home_owner_is_active(owner: dict[str, object]) -> bool:
    current_boot_id = _codex_home_boot_id()
    if not current_boot_id:
        return True
    if owner["boot_id"] != current_boot_id:
        return False
    start_time = _codex_home_process_start_time(int(owner["pid"]))
    if start_time == "":
        return True
    return start_time is not None and start_time == owner["process_start_time"]


def _validate_codex_home_secret_copies(target: Path) -> tuple[Path, ...]:
    paths = tuple(
        target / name
        for name in (
            "config.toml",
            "auth.json",
            provider.SITE_AI_CODEX_PROXY_ENV,
            ".config.toml.pending",
            ".auth.json.pending",
            f".{provider.SITE_AI_CODEX_PROXY_ENV}.pending",
        )
    )
    for path in paths:
        if not os.path.lexists(path):
            continue
        try:
            info = path.stat(follow_symlinks=False)
        except OSError:
            raise errors.CodexAgentTurnError(
                "isolated Codex home secret copy is invalid"
            ) from None
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise errors.CodexAgentTurnError(
                "isolated Codex home secret copy is invalid"
            )
    return paths


def _remove_codex_home_secret_copies(target: Path) -> None:
    paths = _validate_codex_home_secret_copies(target)
    for path in paths:
        path.unlink(missing_ok=True)


def scrub_stale_site_ai_codex_homes(
    run_root: str | os.PathLike[str],
) -> dict[str, int]:
    """Remove credentials from inactive immediate ``*/codex-home`` children.

    The marker and all rollout/session evidence are deliberately retained for
    host-side audit. Any ambiguous path, marker, owner, or secret-copy type
    fails closed instead of being followed or removed.
    """
    lexical_root = Path(run_root).expanduser()
    if not lexical_root.is_absolute() or lexical_root.is_symlink():
        raise errors.CodexAgentTurnError("Codex home scrub root is invalid")
    root = lexical_root.resolve(strict=False)
    if not root.exists():
        return {"homes_checked": 0, "active_homes": 0, "stale_homes": 0}
    if not root.is_dir():
        raise errors.CodexAgentTurnError("Codex home scrub root is invalid")
    native_runtime._validate_owned_codex_home_directory(root, label="root")
    audit = {"homes_checked": 0, "active_homes": 0, "stale_homes": 0}
    for run_dir in root.iterdir():
        if run_dir.is_symlink():
            raise errors.CodexAgentTurnError(
                "Codex home scrub run directory is invalid"
            )
        if not run_dir.is_dir():
            continue
        native_runtime._validate_owned_codex_home_directory(
            run_dir, label="run directory"
        )
        target = run_dir / "codex-home"
        if not os.path.lexists(target):
            continue
        audit["homes_checked"] += 1
        if target.is_symlink() or not target.is_dir():
            raise errors.CodexAgentTurnError("Codex home scrub target is invalid")
        native_runtime._validate_owned_codex_home_directory(target, label="target")
        resolved_target = target.resolve(strict=True)
        if (
            resolved_target.name != "codex-home"
            or resolved_target.parent.parent != root
        ):
            raise errors.CodexAgentTurnError("Codex home scrub target escaped its root")
        marker = resolved_target / SITE_AI_CODEX_HOME_MARKER
        if not os.path.lexists(marker):
            secret_paths = _validate_codex_home_secret_copies(resolved_target)
            if any(os.path.lexists(path) for path in secret_paths):
                raise errors.CodexAgentTurnError("Codex home scrub marker is missing")
            continue
        marker_payload = _read_codex_home_marker(marker, action="scrub")
        owner = marker_payload["owner"]
        assert isinstance(owner, dict)
        if _codex_home_owner_is_active(owner):
            audit["active_homes"] += 1
            continue
        _remove_codex_home_secret_copies(resolved_target)
        native_runtime._cleanup_anonymous_codex_native_runtime(resolved_target)
        audit["stale_homes"] += 1
    return audit


def prepare_site_ai_codex_runtime() -> dict[str, Path]:
    """Create one fresh anonymous workspace and Codex home.

    The random segment is unrelated to any apex, repository, evaluation, or
    generation run. Stale homes under this dedicated root are credential-
    scrubbed first; their rollout evidence is never used as model input.
    """

    runtime_root = native_runtime.site_ai_codex_anonymous_runtime_root()
    if runtime_root.is_symlink():
        raise errors.CodexAgentTurnError("anonymous Codex runtime root is invalid")
    runtime_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    runtime_root.chmod(0o700)
    native_runtime._validate_owned_codex_home_directory(
        runtime_root, label="anonymous root"
    )
    scrub_stale_site_ai_codex_homes(runtime_root)

    session_root: Path | None = None
    for _attempt in range(8):
        candidate = runtime_root / (
            native_runtime.SITE_AI_CODEX_ANONYMOUS_SESSION_PREFIX
            + secrets.token_hex(16)
        )
        try:
            candidate.mkdir(mode=0o700)
        except FileExistsError:
            continue
        session_root = candidate
        break
    if session_root is None:
        raise errors.CodexAgentTurnError("anonymous Codex runtime allocation failed")

    workspace = session_root / "workspace"
    workspace.mkdir(mode=0o700)
    native_runtime._assert_clean_codex_instruction_ancestry(workspace)
    codex_home = session_root / "codex-home"
    try:
        prepare_site_ai_codex_home(codex_home)
    except Exception:
        with suppress(OSError):
            codex_home.rmdir()
        with suppress(OSError):
            workspace.rmdir()
        with suppress(OSError):
            session_root.rmdir()
        raise
    return {
        "session_root": session_root,
        "workspace": workspace,
        "codex_home": codex_home,
    }


def _ensure_private_codex_sessions_root(target: Path) -> None:
    sessions = target / "sessions"
    if not os.path.lexists(sessions):
        sessions.mkdir(mode=0o700)
    try:
        identity = sessions.lstat()
    except OSError as exc:
        raise errors.CodexAgentTurnError(
            "isolated Codex sessions root is unavailable"
        ) from exc
    if (
        stat.S_ISLNK(identity.st_mode)
        or not stat.S_ISDIR(identity.st_mode)
        or identity.st_uid != os.geteuid()
        or stat.S_IMODE(identity.st_mode) != 0o700
    ):
        raise errors.CodexAgentTurnError(
            "isolated Codex sessions root must be a private owned directory"
        )


def _validate_private_codex_home_root(target: Path) -> None:
    try:
        identity = target.lstat()
    except OSError as exc:
        raise errors.CodexAgentTurnError("isolated Codex home is unavailable") from exc
    if (
        stat.S_ISLNK(identity.st_mode)
        or not stat.S_ISDIR(identity.st_mode)
        or identity.st_uid != os.geteuid()
        or stat.S_IMODE(identity.st_mode) != 0o700
    ):
        raise errors.CodexAgentTurnError(
            "isolated Codex home must be a private owned directory"
        )


def _validate_private_codex_home_file(
    path: Path,
    *,
    label: str,
    required: bool,
) -> bool:
    if not os.path.lexists(path):
        if required:
            raise errors.CodexAgentTurnError(f"isolated Codex {label} is unavailable")
        return False
    try:
        identity = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise errors.CodexAgentTurnError(
            f"isolated Codex {label} is unavailable"
        ) from exc
    if (
        not stat.S_ISREG(identity.st_mode)
        or identity.st_uid != os.geteuid()
        or stat.S_IMODE(identity.st_mode) != 0o600
    ):
        raise errors.CodexAgentTurnError(
            f"isolated Codex {label} must be a private owned regular file"
        )
    return True


def prepare_site_ai_codex_home(
    codex_home: str | os.PathLike[str],
    *,
    source_codex_home: str | os.PathLike[str] | None = None,
    copy_auth: bool = True,
    copy_model_catalog: bool = True,
    redact_provider_credentials: bool = False,
) -> dict[str, object]:
    """Create or validate one run-scoped Codex home with safe provider state."""
    if (
        type(copy_auth) is not bool
        or type(copy_model_catalog) is not bool
        or type(redact_provider_credentials) is not bool
    ):
        raise TypeError(
            "copy_auth, copy_model_catalog, and redact_provider_credentials "
            "must be bool"
        )
    target_lexical = Path(codex_home).expanduser()
    if not target_lexical.is_absolute():
        raise errors.CodexAgentTurnError("isolated Codex home path must be absolute")
    if target_lexical.is_symlink():
        raise errors.CodexAgentTurnError("isolated Codex home must not be a symlink")
    target = target_lexical.resolve(strict=False)
    source = provider._source_codex_home(source_codex_home)
    if _paths_overlap(target, source):
        raise errors.CodexAgentTurnError(
            "isolated Codex home must be separate from source home"
        )
    marker = target / SITE_AI_CODEX_HOME_MARKER
    config_path = target / "config.toml"
    auth_path = target / "auth.json"
    models_cache_path = target / provider.SITE_AI_CODEX_MODELS_CACHE
    proxy_env_path = target / provider.SITE_AI_CODEX_PROXY_ENV
    if os.path.lexists(marker):
        _validate_private_codex_home_root(target)
        _validate_private_codex_home_file(
            marker,
            label="home marker",
            required=True,
        )
        _validate_private_codex_home_file(
            config_path,
            label="config",
            required=True,
        )
        auth_copied = _validate_private_codex_home_file(
            auth_path,
            label="auth",
            required=False,
        )
        model_catalog_copied = _validate_private_codex_home_file(
            models_cache_path,
            label="model catalog",
            required=False,
        )
        proxy_environment_copied = _validate_private_codex_home_file(
            proxy_env_path,
            label="proxy environment",
            required=False,
        )
        marker_payload = _read_codex_home_marker(marker, action="")
        if marker_payload["owner"] != _current_codex_home_owner():
            raise errors.CodexAgentTurnError(
                "isolated Codex home belongs to another process"
            )
        provider_payload = provider._validate_isolated_provider_config(config_path)
        _ensure_private_codex_sessions_root(target)
        return {
            "isolated_codex_home": True,
            "provider_selected": "model_provider" in provider_payload,
            "provider_table_copied": "model_providers" in provider_payload,
            "auth_copied": auth_copied,
            "model_catalog_copied": model_catalog_copied,
            "proxy_environment_copied": proxy_environment_copied,
        }
    if target.exists() and any(target.iterdir()):
        raise errors.CodexAgentTurnError(
            "uninitialized isolated Codex home is not empty"
        )
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    target.chmod(0o700)
    try:
        provider_payload = provider._read_source_provider_config(source)
        if redact_provider_credentials:
            redacted = provider._redact_codex_provider_credentials(provider_payload)
            if not isinstance(redacted, dict):
                raise errors.CodexAgentTurnError(
                    "preflight Codex provider sanitization failed"
                )
            provider_payload = redacted
        # Establish ownership before the first temporary provider/auth byte is
        # written, so every possible crash residue remains safely scrub-able.
        atomic_private_write(
            marker,
            json.dumps(
                _new_codex_home_marker(),
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8"),
        )
        atomic_private_write(
            config_path,
            provider._encode_isolated_provider_config(provider_payload).encode("utf-8"),
        )
        auth_copied = (
            provider._copy_source_auth(source, auth_path) if copy_auth else False
        )
        model_catalog_copied = (
            provider._copy_source_models_cache(source, models_cache_path)
            if copy_model_catalog
            else False
        )
        proxy_environment_copied = provider._copy_source_proxy_environment(
            source,
            proxy_env_path,
        )
        _ensure_private_codex_sessions_root(target)
    except Exception:
        for partial_path in (
            config_path,
            auth_path,
            models_cache_path,
            proxy_env_path,
        ):
            # Cleanup is secondary to the provider/auth preparation error.
            # A permission race may leave residue for the next stale scrubber,
            # but must not replace the actionable root exception.
            with suppress(Exception):
                partial_path.unlink(missing_ok=True)
        if not any(os.path.lexists(path) for path in (config_path, auth_path)):
            with suppress(Exception):
                marker.unlink(missing_ok=True)
        raise
    return {
        "isolated_codex_home": True,
        "provider_selected": "model_provider" in provider_payload,
        "provider_table_copied": "model_providers" in provider_payload,
        "auth_copied": auth_copied,
        "model_catalog_copied": model_catalog_copied,
        "proxy_environment_copied": proxy_environment_copied,
    }


def cleanup_site_ai_codex_home(codex_home: str | os.PathLike[str]) -> None:
    """Remove only run-scoped provider/auth copies after all resumes finish."""
    target = Path(codex_home).expanduser()
    if not target.is_absolute() or target.is_symlink():
        raise errors.CodexAgentTurnError(
            "isolated Codex home cleanup target is invalid"
        )
    if not target.exists():
        return
    marker = target / SITE_AI_CODEX_HOME_MARKER
    if not os.path.lexists(marker):
        secret_paths = _validate_codex_home_secret_copies(target)
        if any(os.path.lexists(path) for path in secret_paths):
            raise errors.CodexAgentTurnError(
                "isolated Codex home cleanup marker is invalid"
            )
        # ``prepare`` removes its partial marker and copies itself. This makes
        # the outer safety cleanup idempotent without weakening marked homes.
        native_runtime._cleanup_anonymous_codex_native_runtime(target)
        return
    marker_payload = _read_codex_home_marker(marker, action="cleanup")
    if marker_payload["owner"] != _current_codex_home_owner():
        raise errors.CodexAgentTurnError(
            "isolated Codex home cleanup belongs to another process"
        )
    _remove_codex_home_secret_copies(target)
    native_runtime._cleanup_anonymous_codex_native_runtime(target)
