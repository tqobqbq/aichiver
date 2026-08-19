"""Discovery, validation, materialization, and cleanup of native Codex runtime files."""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import stat
import tempfile
from contextlib import suppress
from pathlib import Path

import aichiver.site_ai.authoring.agents.codex.errors as errors

SITE_AI_CODEX_ANONYMOUS_RUNTIME_DIR = "codex-agent-runtime"
SITE_AI_CODEX_ANONYMOUS_NATIVE_RUNTIME_DIR = "codex-agent-native-runtime"
SITE_AI_CODEX_ANONYMOUS_SESSION_PREFIX = "session-"
SITE_AI_CODEX_CODE_MODE_HOST = "codex-code-mode-host"


def _executable_elf_stat(path: Path) -> os.stat_result | None:
    """Return a safe executable identity without following the final path."""

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(os.fspath(path), flags)
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        mode = stat.S_IMODE(info.st_mode)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or mode & 0o022
            or not mode & stat.S_IXUSR
            or os.read(descriptor, 4) != b"\x7fELF"
        ):
            return None
        return info
    except OSError:
        return None
    finally:
        os.close(descriptor)


def _is_executable_elf(path: Path) -> bool:
    """Return whether *path* is a private owner-executable ELF."""

    return _executable_elf_stat(path) is not None


def _executable_elf_sha256(path: Path) -> str | None:
    """Hash one already-safe executable without following its final path."""

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(os.fspath(path), flags)
    except OSError:
        return None
    digest = hashlib.sha256()
    try:
        before = os.fstat(descriptor)
        mode = stat.S_IMODE(before.st_mode)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or mode & 0o022
            or not mode & stat.S_IXUSR
        ):
            return None
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        after = os.fstat(descriptor)
        if (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        ) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        ):
            return None
        return digest.hexdigest()
    except OSError:
        return None
    finally:
        os.close(descriptor)


def _resolve_native_codex_helper(
    codex_binary: str | os.PathLike[str] | None = None,
) -> Path:
    """Resolve the native Codex ELF used to launch the isolated CLI.

    The npm launcher re-execs this helper when it enters the Linux sandbox.  We
    execute an anonymous hard link outside the model-command sandbox; the
    named profile exposes only that link and its code-mode sibling, never the
    source installation. Resolution is deliberately fail-closed so a missing
    or surprising installation cannot silently widen filesystem access.
    """
    raw_binary = (
        os.fspath(codex_binary) if codex_binary is not None else shutil.which("codex")
    )
    if not raw_binary:
        raise errors.CodexAgentTurnError(
            "site-ai Codex native sandbox helper is unavailable"
        )
    lexical = Path(raw_binary).expanduser()
    if not lexical.is_absolute():
        raise errors.CodexAgentTurnError(
            "site-ai Codex native sandbox helper path must be absolute"
        )
    try:
        resolved_binary = lexical.resolve(strict=True)
    except OSError as exc:
        raise errors.CodexAgentTurnError(
            "site-ai Codex native sandbox helper is unavailable"
        ) from exc
    if _is_executable_elf(resolved_binary):
        return resolved_binary

    system = platform.system().casefold()
    machine = platform.machine().casefold()
    targets = {
        ("linux", "x86_64"): (
            "@openai/codex-linux-x64",
            "x86_64-unknown-linux-musl",
        ),
        ("linux", "amd64"): (
            "@openai/codex-linux-x64",
            "x86_64-unknown-linux-musl",
        ),
        ("linux", "aarch64"): (
            "@openai/codex-linux-arm64",
            "aarch64-unknown-linux-musl",
        ),
        ("linux", "arm64"): (
            "@openai/codex-linux-arm64",
            "aarch64-unknown-linux-musl",
        ),
    }
    target = targets.get((system, machine))
    if target is None:
        raise errors.CodexAgentTurnError(
            "site-ai Codex native sandbox helper is unsupported on this platform"
        )
    platform_package, target_triple = target

    package_roots: list[Path] = []
    if resolved_binary.name == "codex.js" and resolved_binary.parent.name == "bin":
        package_roots.append(resolved_binary.parent.parent)
    managed_root = os.environ.get("CODEX_MANAGED_PACKAGE_ROOT", "").strip()
    if managed_root:
        managed_candidate = Path(managed_root).expanduser()
        if managed_candidate.is_absolute():
            try:
                resolved_managed = managed_candidate.resolve(strict=True)
            except OSError:
                resolved_managed = None
            if resolved_managed is not None and resolved_managed.is_dir():
                package_roots.append(resolved_managed)

    package_parts = tuple(platform_package.split("/"))
    seen: set[Path] = set()
    for root in package_roots:
        for candidate in (
            root
            / "node_modules"
            / Path(*package_parts)
            / "vendor"
            / target_triple
            / "bin"
            / "codex",
            root / "vendor" / target_triple / "bin" / "codex",
        ):
            try:
                resolved = candidate.resolve(strict=True)
            except OSError:
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            if resolved.is_absolute() and _is_executable_elf(resolved):
                return resolved
    raise errors.CodexAgentTurnError(
        "site-ai Codex native sandbox helper is unavailable"
    )


def _resolve_site_ai_codex_rtk_path() -> Path | None:
    """Return the canonical RTK guide path when the single file is available."""
    raw_home = os.environ.get("CODEX_HOME", "").strip()
    codex_home = Path(raw_home).expanduser() if raw_home else Path.home() / ".codex"
    if not codex_home.is_absolute():
        return None
    candidate = codex_home / "RTK.md"
    if candidate.is_symlink():
        return None
    try:
        resolved = candidate.resolve(strict=True)
        info = resolved.stat()
    except OSError:
        return None
    return resolved if stat.S_ISREG(info.st_mode) else None


def _prepare_anonymous_codex_native_runtime(
    codex_home: Path,
    source_helper: Path,
) -> tuple[Path, Path]:
    """Map the complete minimal native CLI runtime into one anonymous session."""

    session_root = codex_home.parent
    _anonymous_cli_path_literals(session_root / "workspace", codex_home)
    native_parent = site_ai_codex_anonymous_native_runtime_root()
    if native_parent.is_symlink():
        raise errors.CodexAgentTurnError(
            "anonymous Codex native runtime root is invalid"
        )
    native_parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    native_parent.chmod(0o700)
    _validate_owned_codex_home_directory(
        native_parent,
        label="anonymous native root",
    )
    native_root = native_parent / session_root.name
    target_helper, _target_code_mode_host = _materialize_codex_native_runtime(
        native_root,
        source_helper,
    )
    return target_helper, native_root


def _native_codex_runtime_sources(source_helper: Path) -> tuple[Path, Path, Path]:
    """Resolve the three immutable files used by Codex's native exec runtime.

    Unified exec starts ``codex-code-mode-host`` as a sibling of the running
    ``codex`` ELF.  The CLI also resolves its packaged zsh from the adjacent
    ``codex-resources`` tree.  Keeping this inventory explicit prevents a
    future package-layout change from silently widening the anonymous copy to
    the whole vendor directory.
    """

    lexical_helper = Path(source_helper).expanduser()
    if not lexical_helper.is_absolute() or lexical_helper.is_symlink():
        raise errors.CodexAgentTurnError(
            "anonymous Codex native runtime source is invalid"
        )
    try:
        resolved_helper = lexical_helper.resolve(strict=True)
    except OSError:
        raise errors.CodexAgentTurnError(
            "anonymous Codex native runtime source is invalid"
        ) from None
    if resolved_helper != lexical_helper or not _is_executable_elf(resolved_helper):
        raise errors.CodexAgentTurnError(
            "anonymous Codex native runtime source is invalid"
        )

    source_code_mode_host = resolved_helper.with_name(SITE_AI_CODEX_CODE_MODE_HOST)
    source_zsh = (
        resolved_helper.parent.parent / "codex-resources" / "zsh" / "bin" / "zsh"
    )
    for source in (source_code_mode_host, source_zsh):
        if source.is_symlink():
            raise errors.CodexAgentTurnError(
                "anonymous Codex native runtime source is invalid"
            )
        try:
            resolved = source.resolve(strict=True)
        except OSError:
            raise errors.CodexAgentTurnError(
                "anonymous Codex native runtime source is invalid"
            ) from None
        if resolved != source or not _is_executable_elf(resolved):
            raise errors.CodexAgentTurnError(
                "anonymous Codex native runtime source is invalid"
            )
    return resolved_helper, source_code_mode_host, source_zsh


def _materialize_codex_native_runtime(
    native_root: Path,
    source_helper: Path,
) -> tuple[Path, Path]:
    """Hard-link, or safely copy, only the native files Codex actually uses."""

    lexical_root = Path(native_root).expanduser()
    if not lexical_root.is_absolute() or lexical_root.is_symlink():
        raise errors.CodexAgentTurnError("anonymous Codex native runtime is invalid")
    source_helper, source_code_mode_host, source_zsh = _native_codex_runtime_sources(
        source_helper
    )

    target_helper = lexical_root / "bin" / "codex"
    target_code_mode_host = lexical_root / "bin" / SITE_AI_CODEX_CODE_MODE_HOST
    target_zsh = lexical_root / "codex-resources" / "zsh" / "bin" / "zsh"
    sources_and_targets = (
        (source_helper, target_helper),
        (source_code_mode_host, target_code_mode_host),
        (source_zsh, target_zsh),
    )
    if not os.path.lexists(lexical_root):
        created_directories: list[Path] = []
        try:
            for parent in dict.fromkeys((target_helper.parent, target_zsh.parent)):
                missing: list[Path] = []
                current = parent
                while not current.exists():
                    missing.append(current)
                    current = current.parent
                parent.mkdir(mode=0o700, parents=True, exist_ok=False)
                created_directories.extend(reversed(missing))
            for source, target in sources_and_targets:
                try:
                    os.link(source, target)
                except OSError:
                    shutil.copy2(source, target, follow_symlinks=False)
        except OSError:
            for _source, target in reversed(sources_and_targets):
                with suppress(OSError):
                    target.unlink(missing_ok=True)
            for directory in reversed(created_directories):
                with suppress(OSError):
                    directory.rmdir()
            raise errors.CodexAgentTurnError(
                "anonymous Codex native runtime materialization failed"
            ) from None
    elif lexical_root.is_symlink() or not lexical_root.is_dir():
        raise errors.CodexAgentTurnError("anonymous Codex native runtime is invalid")
    for source, target in sources_and_targets:
        source_info = _executable_elf_stat(source)
        target_info = _executable_elf_stat(target)
        if source_info is None or target_info is None:
            raise errors.CodexAgentTurnError(
                "anonymous Codex native runtime copy is invalid"
            )
        if target_info.st_size != source_info.st_size:
            raise errors.CodexAgentTurnError(
                "anonymous Codex native runtime copy is invalid"
            )
        if (target_info.st_dev, target_info.st_ino) != (
            source_info.st_dev,
            source_info.st_ino,
        ):
            source_digest = _executable_elf_sha256(source)
            target_digest = _executable_elf_sha256(target)
            if (
                source_digest is None
                or target_digest is None
                or target_digest != source_digest
            ):
                raise errors.CodexAgentTurnError(
                    "anonymous Codex native runtime copy is invalid"
                )
    for directory in (
        lexical_root,
        target_helper.parent,
        lexical_root / "codex-resources",
        lexical_root / "codex-resources" / "zsh",
        target_zsh.parent,
    ):
        _validate_owned_codex_home_directory(
            directory,
            label="anonymous native runtime",
        )
    return target_helper, target_code_mode_host


def _cleanup_anonymous_codex_native_runtime(codex_home: Path) -> None:
    """Remove only the native tree bound to one validated anonymous session."""

    runtime_root = site_ai_codex_anonymous_runtime_root()
    try:
        resolved_runtime_root = runtime_root.resolve(strict=True)
        resolved_home = codex_home.resolve(strict=True)
    except OSError:
        return
    session_root = resolved_home.parent
    if (
        resolved_home.name != "codex-home"
        or session_root.parent != resolved_runtime_root
        or re.fullmatch(
            re.escape(SITE_AI_CODEX_ANONYMOUS_SESSION_PREFIX) + r"[0-9a-f]{32}",
            session_root.name,
        )
        is None
    ):
        return
    native_parent = site_ai_codex_anonymous_native_runtime_root()
    if not os.path.lexists(native_parent):
        return
    if native_parent.is_symlink() or not native_parent.is_dir():
        raise errors.CodexAgentTurnError(
            "anonymous Codex native runtime cleanup is invalid"
        )
    _validate_owned_codex_home_directory(
        native_parent,
        label="anonymous native cleanup root",
    )
    native_root = native_parent / session_root.name
    if not os.path.lexists(native_root):
        return
    if native_root.is_symlink() or not native_root.is_dir():
        raise errors.CodexAgentTurnError(
            "anonymous Codex native runtime cleanup is invalid"
        )
    expected_files = {
        Path("bin/codex"),
        Path(f"bin/{SITE_AI_CODEX_CODE_MODE_HOST}"),
        Path("codex-resources/zsh/bin/zsh"),
    }
    expected_directories = {
        Path("bin"),
        Path("codex-resources"),
        Path("codex-resources/zsh"),
        Path("codex-resources/zsh/bin"),
    }
    observed_files: set[Path] = set()
    observed_directories: set[Path] = set()
    try:
        for item in native_root.rglob("*"):
            relative = item.relative_to(native_root)
            if item.is_symlink():
                raise errors.CodexAgentTurnError(
                    "anonymous Codex native runtime cleanup is invalid"
                )
            if item.is_dir():
                observed_directories.add(relative)
            elif item.is_file():
                observed_files.add(relative)
            else:
                raise errors.CodexAgentTurnError(
                    "anonymous Codex native runtime cleanup is invalid"
                )
    except OSError:
        raise errors.CodexAgentTurnError(
            "anonymous Codex native runtime cleanup is invalid"
        ) from None
    if observed_files != expected_files or observed_directories != expected_directories:
        raise errors.CodexAgentTurnError(
            "anonymous Codex native runtime cleanup is invalid"
        )
    for relative in expected_files:
        target = native_root / relative
        if target.is_symlink() or not _is_executable_elf(target):
            raise errors.CodexAgentTurnError(
                "anonymous Codex native runtime cleanup is invalid"
            )
    for relative in expected_directories:
        _validate_owned_codex_home_directory(
            native_root / relative,
            label="anonymous native cleanup directory",
        )
    _validate_owned_codex_home_directory(
        native_root,
        label="anonymous native cleanup session",
    )
    try:
        for relative in expected_files:
            (native_root / relative).unlink()
        for relative in sorted(
            expected_directories,
            key=lambda path: len(path.parts),
            reverse=True,
        ):
            (native_root / relative).rmdir()
        native_root.rmdir()
    except OSError:
        raise errors.CodexAgentTurnError(
            "anonymous Codex native runtime cleanup failed"
        ) from None


def _validate_owned_codex_home_directory(path: Path, *, label: str) -> None:
    try:
        info = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise errors.CodexAgentTurnError(
            f"Codex home scrub {label} is invalid"
        ) from exc
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) & 0o022
    ):
        raise errors.CodexAgentTurnError(f"Codex home scrub {label} is invalid")


def site_ai_codex_anonymous_runtime_root() -> Path:
    """Return the host-owned root for identity-free CLI workspace paths."""

    return (
        Path(tempfile.gettempdir()).resolve(strict=True)
        / SITE_AI_CODEX_ANONYMOUS_RUNTIME_DIR
    )


def site_ai_codex_anonymous_native_runtime_root() -> Path:
    """Return the separate host-owned root for anonymous native executables."""

    return (
        Path(tempfile.gettempdir()).resolve(strict=True)
        / SITE_AI_CODEX_ANONYMOUS_NATIVE_RUNTIME_DIR
    )


def _assert_clean_codex_instruction_ancestry(workspace: Path) -> None:
    """Reject hidden project instructions inherited above the clean-room cwd."""

    try:
        current = workspace.resolve(strict=True)
    except OSError as exc:
        raise errors.CodexAgentTurnError(
            "anonymous Codex workspace instruction ancestry is unavailable"
        ) from exc
    while True:
        for name in ("AGENTS.md", "AGENTS.override.md"):
            candidate = current / name
            if os.path.lexists(candidate):
                raise errors.CodexAgentTurnError(
                    "anonymous Codex workspace instruction ancestry is not clean"
                )
        parent = current.parent
        if parent == current:
            break
        current = parent


def _anonymous_cli_path_literals(
    workspace: Path,
    codex_home: Path,
) -> tuple[str, str]:
    """Validate the only anonymous CLI roots allowed in model bootstrap."""

    runtime_root = site_ai_codex_anonymous_runtime_root()
    try:
        resolved_root = runtime_root.resolve(strict=True)
        resolved_workspace = workspace.resolve(strict=True)
        resolved_home = codex_home.resolve(strict=True)
    except OSError as exc:
        raise errors.CodexAgentTurnError(
            "anonymous Codex CLI paths are unavailable"
        ) from exc
    session_root = resolved_workspace.parent
    if (
        resolved_workspace.name != "workspace"
        or resolved_home.name != "codex-home"
        or resolved_home.parent != session_root
        or session_root.parent != resolved_root
        or re.fullmatch(
            re.escape(SITE_AI_CODEX_ANONYMOUS_SESSION_PREFIX) + r"[0-9a-f]{32}",
            session_root.name,
        )
        is None
    ):
        raise errors.CodexAgentTurnError("anonymous Codex CLI paths are invalid")
    for path, label in (
        (resolved_root, "anonymous root"),
        (session_root, "anonymous session"),
        (resolved_workspace, "anonymous workspace"),
        (resolved_home, "anonymous home"),
    ):
        _validate_owned_codex_home_directory(path, label=label)
    return str(resolved_workspace), str(resolved_home)
