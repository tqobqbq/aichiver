"""Round-local Claude sessions, native credentials, and inference settings only."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil


def prepare_claude_home(destination: Path, *, source: Path | None = None) -> dict[str, str]:
    source = (source or Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude")))).resolve()
    settings_path = source / "settings.json"
    original = json.loads(settings_path.read_text()) if settings_path.is_file() else {}
    # --safe-mode suppresses instructions, hooks, memory and plugins while
    # retaining the native tools, auth and provider behavior. Do not copy
    # project records, model-specific effort overrides or past sessions.
    settings = {
        key: original[key]
        for key in ("env", "apiKeyHelper", "alwaysThinkingEnabled", "skipDangerousModePermissionPrompt")
        if key in original
    }
    settings.update(ultracode=False, autoMemoryEnabled=False)
    destination.mkdir(parents=True, mode=0o700, exist_ok=False)
    target = destination / "settings.json"
    target.write_text(json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
    target.chmod(0o600)
    credentials = source / ".credentials.json"
    if credentials.is_file():
        shutil.copyfile(credentials, destination / credentials.name)
        (destination / credentials.name).chmod(0o600)
    environment = {"CLAUDE_CONFIG_DIR": str(destination)}
    # This host routes CLI traffic through a CA configured for Codex. Native
    # Claude uses Node's CA variable; keep the same trust without disabling TLS.
    if not os.environ.get("NODE_EXTRA_CA_CERTS") and os.environ.get("CODEX_CA_CERTIFICATE"):
        environment["NODE_EXTRA_CA_CERTS"] = os.environ["CODEX_CA_CERTIFICATE"]
    return environment
