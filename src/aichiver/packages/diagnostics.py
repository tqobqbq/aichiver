"""Host-owned runtime evidence, independent of the script repair queue."""
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
from threading import Lock


class RuntimeDiagnostics:
    def __init__(self, path: Path | None):
        self.path = path
        self._lock = Lock()

    def __call__(self, record: dict) -> None:
        line = json.dumps({"at": datetime.now(UTC).isoformat(), **record}, ensure_ascii=False, default=str)
        logging.getLogger(__name__).info("package_runtime_diagnostic %s", line)
        if self.path is not None:
            try:
                with self._lock:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    with self.path.open("a", encoding="utf-8") as stream:
                        stream.write(line + "\n")
                        stream.flush()
                        os.fsync(stream.fileno())
            except OSError:
                # Diagnostics failure must not replace the original failure.
                logging.getLogger(__name__).exception("cannot persist runtime diagnostic")
