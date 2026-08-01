from __future__ import annotations

import difflib
import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
import tempfile

from webarchiver.paths import generated_scripts_dir, scripts_root
from webarchiver.site_ai.package_paths import site_packages_root


MAX_EDIT_BYTES = 1_000_000


class FileTargetError(ValueError):
    pass


class FileConflictError(RuntimeError):
    pass


@dataclass(frozen=True)
class FileTarget:
    kind: str
    relative_path: str
    path: Path
    editable: bool
    llm_editable: bool

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.relative_path}"


def sha256_text(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


class ConsoleFileService:
    def list_files(self) -> dict[str, object]:
        items: list[dict[str, object]] = []
        for kind, root, suffixes, editable, recursive in (
            ("domain", scripts_root() / "domain", {".py"}, True, False),
            ("generated", generated_scripts_dir(), {".py"}, False, True),
            ("knowledge", site_packages_root() / "knowledge", {".md"}, True, True),
        ):
            if not root.is_dir():
                continue
            paths = root.rglob("*") if recursive else root.glob("*")
            for path in sorted(paths):
                if path.is_symlink() or not path.is_file() or path.suffix.lower() not in suffixes:
                    continue
                relative = path.relative_to(root).as_posix()
                if kind == "knowledge" and relative.startswith("candidate/"):
                    continue
                llm_editable = editable and not (kind == "domain" and path.name == "__init__.py")
                items.append(self._metadata(FileTarget(kind, relative, path, editable, llm_editable)))
        legacy_root = site_packages_root()
        for name in ("global_prompt.md", "global_notes.md"):
            path = legacy_root / name
            if path.is_file() and not path.is_symlink():
                items.append(self._metadata(FileTarget("legacy", name, path, True, True)))
        return {
            "items": items,
            "categories": [
                {"kind": "domain", "label": "Hand-written Domain"},
                {"kind": "generated", "label": "Generated"},
                {"kind": "site-package", "label": "Site-AI Packages"},
                {"kind": "knowledge", "label": "Approved Knowledge"},
                {"kind": "legacy", "label": "Review Notes"},
            ],
        }

    def read(self, target_key: str) -> dict[str, object]:
        target = self.resolve(target_key, must_exist=True)
        content = target.path.read_text(encoding="utf-8")
        return {**self._metadata(target, content=content), "content": content}

    def save(self, target_key: str, *, content: str, base_digest: str) -> dict[str, object]:
        target = self.resolve(target_key, must_exist=False)
        if not target.editable:
            raise FileTargetError("target is read-only")
        if not isinstance(base_digest, str) or len(base_digest) != 64:
            raise FileTargetError("base_digest must be a SHA-256 hex digest")
        self.validate(target, content)
        current = target.path.read_text(encoding="utf-8") if target.path.is_file() else ""
        current_digest = sha256_text(current)
        if current_digest != base_digest:
            raise FileConflictError("target changed after it was read")
        self._atomic_write(target.path, content)
        return self.read(target.key)

    def diff(self, target_key: str, *, candidate: str) -> dict[str, object]:
        target = self.resolve(target_key, must_exist=False)
        current = target.path.read_text(encoding="utf-8") if target.path.is_file() else ""
        patch = "".join(
            difflib.unified_diff(
                current.splitlines(keepends=True),
                candidate.splitlines(keepends=True),
                fromfile=f"a/{target.relative_path}",
                tofile=f"b/{target.relative_path}",
            )
        )
        return {
            "target": target.key,
            "base_digest": sha256_text(current),
            "candidate_digest": sha256_text(candidate),
            "changed": current != candidate,
            "unified_diff": patch,
        }

    def resolve(self, target_key: str, *, must_exist: bool) -> FileTarget:
        if not isinstance(target_key, str) or ":" not in target_key:
            raise FileTargetError("target must use kind:relative-path")
        kind, relative_text = target_key.split(":", 1)
        relative = self._safe_relative(relative_text)
        if kind == "domain":
            if len(relative.parts) != 1 or relative.suffix.lower() != ".py":
                raise FileTargetError("domain targets must be scripts/domain/*.py")
            root, editable = scripts_root() / "domain", True
        elif kind == "generated":
            if relative.suffix.lower() != ".py":
                raise FileTargetError("generated targets must be Python files")
            root, editable = generated_scripts_dir(), False
        elif kind == "knowledge":
            if relative.suffix.lower() != ".md" or relative.parts[0] == "candidate":
                raise FileTargetError("knowledge targets must be approved Markdown paths")
            root, editable = site_packages_root() / "knowledge", True
        elif kind == "legacy":
            if relative.as_posix() not in {"global_prompt.md", "global_notes.md"}:
                raise FileTargetError("unknown legacy review asset")
            root, editable = site_packages_root(), True
        else:
            raise FileTargetError("unknown file target kind")
        root = root.expanduser().resolve(strict=False)
        path = (root / relative).resolve(strict=False)
        if path.parent != root and root not in path.parents:
            raise FileTargetError("target escapes its allowed root")
        if path.is_symlink() or any(part.is_symlink() for part in self._existing_parents(path, root)):
            raise FileTargetError("symlink targets are not allowed")
        if must_exist and (not path.is_file() or path.is_symlink()):
            raise FileNotFoundError(target_key)
        if path.exists() and not path.is_file():
            raise FileTargetError("target is not a regular file")
        llm_editable = editable and not (kind == "domain" and relative.name == "__init__.py")
        return FileTarget(kind, relative.as_posix(), path, editable, llm_editable)

    def validate(self, target: FileTarget, content: str) -> dict[str, object]:
        if not isinstance(content, str):
            raise FileTargetError("content must be text")
        encoded = content.encode("utf-8")
        if len(encoded) > MAX_EDIT_BYTES:
            raise FileTargetError(f"content exceeds {MAX_EDIT_BYTES} bytes")
        if "\x00" in content:
            raise FileTargetError("content contains a NUL byte")
        checks: list[dict[str, object]] = []
        if target.path.suffix.lower() == ".py":
            try:
                compile(content, target.relative_path, "exec")
            except SyntaxError as exc:
                raise FileTargetError(f"Python compile failed at line {exc.lineno}: {exc.msg}") from exc
            checks.append({"name": "python_compile", "passed": True})
        elif not content.strip():
            raise FileTargetError("Markdown content must not be empty")
        else:
            checks.append({"name": "markdown_nonempty", "passed": True})
        return {"passed": True, "checks": checks}

    def _metadata(self, target: FileTarget, *, content: str | None = None) -> dict[str, object]:
        if content is None:
            content = target.path.read_text(encoding="utf-8")
        return {
            "target": target.key,
            "kind": target.kind,
            "path": target.relative_path,
            "editable": target.editable,
            "llm_editable": target.llm_editable,
            "sha256": sha256_text(content),
            "size_bytes": len(content.encode("utf-8")),
            "legacy_not_agent_knowledge": target.kind == "legacy",
        }

    @staticmethod
    def _safe_relative(value: str) -> Path:
        if not value or "\\" in value:
            raise FileTargetError("path must be a non-empty POSIX relative path")
        path = Path(value)
        if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
            raise FileTargetError("path must be a safe relative path")
        return path

    @staticmethod
    def _existing_parents(path: Path, root: Path) -> list[Path]:
        parents: list[Path] = []
        cursor = path.parent
        while cursor != root and root in cursor.parents:
            if cursor.exists():
                parents.append(cursor)
            cursor = cursor.parent
        return parents

    @staticmethod
    def _atomic_write(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()


console_file_service = ConsoleFileService()
