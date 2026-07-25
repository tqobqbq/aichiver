from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from uuid import uuid4


_REF_ROOT = "refs/webarchiver/site-ai"
_ZERO_OID_MIN_LENGTH = 40
_GIT_ARGUMENT_BATCH = 256
_AMBIENT_GIT_PATH_VARIABLES = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_WORK_TREE",
)


class PackageGitError(RuntimeError):
    """A package Git object or ref operation failed."""


class PackageGitRefConflict(PackageGitError):
    """A newer package ref won the compare-and-swap publication."""


@dataclass(frozen=True, slots=True)
class PreparedPackageCommit:
    root: Path
    package_path: str
    package_relative: str
    package_id: int
    commit: str
    tree: str
    prepared_ref: str
    final_ref: str
    expected_old: str | None


def prepare_approval_package_commit(
    *,
    package_path: str,
    apex_hostname: str,
    package_id: int,
    message: str | None = None,
) -> PreparedPackageCommit | None:
    """Create and retain an approval commit without changing a public ref."""

    normalized_id = _package_id(package_id)
    if not Path(package_path).expanduser().is_dir():
        raise PackageGitError(
            f"approval package path is not an existing directory: {package_path}"
        )
    return _prepare_package_commit(
        package_path=package_path,
        package_id=normalized_id,
        message=message
        or f"Generate site AI package for {apex_hostname} #{normalized_id}",
        final_ref=_package_ref(normalized_id),
        fallback_ref="HEAD",
    )


def publish_prepared_package_commit(prepared: PreparedPackageCommit) -> None:
    """CAS-publish a prepared commit and release its retention ref atomically."""

    zero = _zero_oid(prepared.commit)
    expected = prepared.expected_old or zero
    commands = (
        "start\n"
        f"update {prepared.final_ref} {prepared.commit} {expected}\n"
        f"delete {prepared.prepared_ref} {prepared.commit}\n"
        "prepare\n"
        "commit\n"
    )
    result = _git(
        prepared.root,
        "update-ref",
        "--stdin",
        input_text=commands,
        check=False,
    )
    if result.returncode == 0:
        return
    raise PackageGitRefConflict(
        "package Git ref changed before prepared commit publication: "
        f"{_compact_error(result)}"
    )


def discard_prepared_package_commit(prepared: PreparedPackageCommit) -> None:
    """Release only this prepared ref; never move a final ref."""

    result = _git(
        prepared.root,
        "update-ref",
        "-d",
        prepared.prepared_ref,
        prepared.commit,
        check=False,
    )
    if result.returncode != 0:
        raise PackageGitError(
            f"could not release prepared package Git ref: {_compact_error(result)}"
        )


def snapshot_review_package(
    *,
    package_path: str,
    apex_hostname: str,
    package_id: int,
    message: str | None = None,
) -> dict[str, object]:
    """Publish a post-commit review snapshot to its independent review ref."""

    normalized_id = _package_id(package_id)
    prepared = _prepare_package_commit(
        package_path=package_path,
        package_id=normalized_id,
        message=message
        or f"Record site AI package review for {apex_hostname} #{normalized_id}",
        final_ref=_review_ref(normalized_id),
        fallback_ref=_package_ref(normalized_id),
    )
    if prepared is None:
        return {"managed": False, "reason": "not_in_git_worktree"}
    publish_prepared_package_commit(prepared)
    return {
        "managed": True,
        "committed": True,
        "commit": prepared.commit,
        "path": prepared.package_relative,
        "managed_paths": [prepared.package_relative],
        "ref": prepared.final_ref,
    }


def package_git_baseline(*, package_path: str) -> dict[str, object]:
    context = _git_context(package_path)
    if context is None:
        return {"managed": False, "reason": "not_in_git_worktree"}
    root, _path, relative = context
    status = _git(
        root,
        "status",
        "--porcelain",
        "--",
        _literal_pathspec(relative),
    ).stdout.strip().splitlines()
    return {
        "managed": True,
        "commit": _ref_commit(root, "HEAD"),
        "path": relative,
        "managed_paths": [relative],
        "status": status,
    }


def package_diff_summary(
    *,
    package_path: str,
    base_ref: str | None,
) -> dict[str, object]:
    context = _git_context(package_path)
    if context is None:
        return {"managed": False, "reason": "not_in_git_worktree"}
    root, _path, relative = context
    common = {
        "managed": True,
        "base_ref": base_ref,
        "path": relative,
        "managed_paths": [relative],
    }
    pathspec = _literal_pathspec(relative)
    if not base_ref:
        status = _git(
            root,
            "status",
            "--porcelain",
            "--",
            pathspec,
        ).stdout.strip().splitlines()
        return {**common, "status": status}
    if _ref_commit(root, base_ref) is None:
        return {**common, "error": "base_ref_not_found"}
    stat_summary = _git(
        root,
        "diff",
        "--stat",
        base_ref,
        "--",
        pathspec,
    ).stdout.strip()
    names = _git(
        root,
        "diff",
        "--name-status",
        base_ref,
        "--",
        pathspec,
    ).stdout.strip().splitlines()
    return {**common, "stat": stat_summary, "name_status": names}


def _prepare_package_commit(
    *,
    package_path: str,
    package_id: int,
    message: str,
    final_ref: str,
    fallback_ref: str,
) -> PreparedPackageCommit | None:
    context = _git_context(package_path)
    if context is None:
        return None
    root, package, relative = context
    expected_old = _ref_commit(root, final_ref)
    base = expected_old or _ref_commit(root, fallback_ref) or _ref_commit(root, "HEAD")
    files = _package_files(package, relative)
    token = uuid4().hex
    prepared_ref = f"{_REF_ROOT}/prepared/{package_id}/{token}"

    with tempfile.TemporaryDirectory(prefix="site-ai-git-index-") as temporary:
        index_path = Path(temporary) / "index"
        environment = {**_git_environment(), "GIT_INDEX_FILE": str(index_path)}
        if base is None:
            _git(root, "read-tree", "--empty", env=environment)
        else:
            _git(root, "read-tree", base, env=environment)
        _git(
            root,
            "rm",
            "-r",
            "-f",
            "--cached",
            "--ignore-unmatch",
            "--",
            _literal_pathspec(relative),
            env=environment,
        )
        for offset in range(0, len(files), _GIT_ARGUMENT_BATCH):
            batch = files[offset : offset + _GIT_ARGUMENT_BATCH]
            _git(
                root,
                "add",
                "-f",
                "--",
                *(_literal_pathspec(path) for path in batch),
                env=environment,
            )
        tree = _git(root, "write-tree", env=environment).stdout.strip()
        _verify_package_tree(
            root,
            package=package,
            package_relative=relative,
            files=files,
            tree=tree,
        )

    arguments = ["commit-tree", tree]
    if base is not None:
        arguments.extend(("-p", base))
    arguments.extend(("-m", message))
    commit = _git(root, *arguments).stdout.strip()
    created = _git(
        root,
        "update-ref",
        prepared_ref,
        commit,
        _zero_oid(commit),
        check=False,
    )
    if created.returncode != 0:
        raise PackageGitError(
            f"could not retain prepared package Git commit: {_compact_error(created)}"
        )
    return PreparedPackageCommit(
        root=root,
        package_path=str(package),
        package_relative=relative,
        package_id=package_id,
        commit=commit,
        tree=tree,
        prepared_ref=prepared_ref,
        final_ref=final_ref,
        expected_old=expected_old,
    )


def _verify_package_tree(
    root: Path,
    *,
    package: Path,
    package_relative: str,
    files: list[str],
    tree: str,
) -> None:
    result = _git_bytes(
        root,
        "ls-tree",
        "-r",
        "-z",
        tree,
        "--",
        _literal_pathspec(package_relative),
    )
    observed: dict[str, str] = {}
    for record in result.stdout.split(b"\0"):
        if not record:
            continue
        metadata, raw_path = record.split(b"\t", 1)
        _mode, kind, object_id = metadata.decode("ascii").split(" ", 2)
        if kind != "blob":
            raise PackageGitError(
                f"package Git tree contains a non-blob entry: {os.fsdecode(raw_path)}"
            )
        observed[os.fsdecode(raw_path)] = object_id
    if set(observed) != set(files):
        missing = sorted(set(files) - set(observed))
        extra = sorted(set(observed) - set(files))
        raise PackageGitError(
            f"prepared package Git tree path mismatch: missing={missing[:8]} extra={extra[:8]}"
        )
    for relative in files:
        source = package / Path(relative).relative_to(package_relative)
        expected = _git(
            root,
            "hash-object",
            "--path",
            relative,
            "--filters",
            str(source),
        ).stdout.strip()
        if observed[relative] != expected:
            raise PackageGitError(
                f"prepared package Git blob mismatch: {relative}"
            )


def _package_files(package: Path, package_relative: str) -> list[str]:
    if not package.exists():
        return []
    try:
        metadata = package.lstat()
    except OSError as exc:
        raise PackageGitError(f"package path is unavailable: {package}") from exc
    if not stat.S_ISDIR(metadata.st_mode):
        raise PackageGitError(f"package path is not a plain directory: {package}")
    files: list[str] = []
    for path in sorted(package.rglob("*")):
        try:
            metadata = path.lstat()
        except OSError as exc:
            raise PackageGitError(f"package path changed during Git preparation: {path}") from exc
        if stat.S_ISLNK(metadata.st_mode):
            raise PackageGitError(f"package Git snapshot refuses symlink: {path}")
        if stat.S_ISDIR(metadata.st_mode):
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise PackageGitError(f"package Git snapshot refuses special file: {path}")
        local = path.relative_to(package)
        if _transient_review_file(local):
            continue
        files.append((Path(package_relative) / local).as_posix())
    return files


def _transient_review_file(relative: Path) -> bool:
    if relative.parent != Path("reviews"):
        return False
    return relative.name.startswith(".review_history.") and relative.name.endswith(
        ".tmp"
    )


def _git_context(package_path: str) -> tuple[Path, Path, str] | None:
    package = Path(
        os.path.abspath(os.fspath(Path(package_path).expanduser()))
    )
    if package.resolve(strict=False) != package:
        raise PackageGitError(f"package Git snapshot refuses symlinked path: {package}")
    root = _git_root(package)
    if root is None:
        return None
    try:
        relative = package.relative_to(root).as_posix()
    except ValueError:
        return None
    if relative in {"", "."}:
        raise PackageGitError("package Git snapshot cannot target the repository root")
    return root, package, relative


def _git_root(path: Path) -> Path | None:
    cursor = path
    while not cursor.exists() and cursor.parent != cursor:
        cursor = cursor.parent
    result = subprocess.run(
        ["git", "-C", str(cursor), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        env=_git_environment(),
        check=False,
    )
    if result.returncode != 0:
        return None
    return Path(result.stdout.strip()).resolve(strict=False)


def _ref_commit(root: Path, ref: str) -> str | None:
    result = _git(
        root,
        "rev-parse",
        "--verify",
        "--quiet",
        f"{ref}^{{commit}}",
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def _package_ref(package_id: int) -> str:
    return f"{_REF_ROOT}/packages/{_package_id(package_id)}"


def _review_ref(package_id: int) -> str:
    return f"{_REF_ROOT}/reviews/{_package_id(package_id)}"


def _package_id(value: int) -> int:
    if isinstance(value, bool):
        raise ValueError("package_id must be a positive integer")
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("package_id must be a positive integer") from exc
    if normalized <= 0:
        raise ValueError("package_id must be a positive integer")
    return normalized


def _literal_pathspec(path: str) -> str:
    return f":(top,literal){path}"


def _zero_oid(object_id: str) -> str:
    if len(object_id) < _ZERO_OID_MIN_LENGTH:
        raise PackageGitError(f"invalid Git object id: {object_id!r}")
    return "0" * len(object_id)


def _git_environment() -> dict[str, str]:
    environment = os.environ.copy()
    for name in _AMBIENT_GIT_PATH_VARIABLES:
        environment.pop(name, None)
    return environment


def _git(
    root: Path,
    *args: str,
    env: dict[str, str] | None = None,
    input_text: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            input=input_text,
            env=env or _git_environment(),
            check=False,
        )
    except OSError as exc:
        raise PackageGitError(f"could not execute Git: {exc}") from exc
    if check and result.returncode != 0:
        raise PackageGitError(_compact_error(result))
    return result


def _git_bytes(
    root: Path,
    *args: str,
) -> subprocess.CompletedProcess[bytes]:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            env=_git_environment(),
            check=False,
        )
    except OSError as exc:
        raise PackageGitError(f"could not execute Git: {exc}") from exc
    if result.returncode != 0:
        error = (result.stderr or result.stdout or b"").decode(
            "utf-8", errors="replace"
        ).strip()
        raise PackageGitError(error[:500])
    return result


def _compact_error(result: subprocess.CompletedProcess[str]) -> str:
    return (result.stderr or result.stdout or "unknown Git failure").strip()[:500]


__all__ = [
    "PackageGitError",
    "PackageGitRefConflict",
    "PreparedPackageCommit",
    "discard_prepared_package_commit",
    "package_diff_summary",
    "package_git_baseline",
    "prepare_approval_package_commit",
    "publish_prepared_package_commit",
    "snapshot_review_package",
]
