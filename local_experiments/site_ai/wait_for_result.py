"""Wait for a CLI turn's result file without polling its intermediate output."""

from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import select
import struct
import time


class TurnResults:
    """Observe completed turns in a growing run tree, never intermediate output."""

    def __init__(self, root: Path):
        self.root = root
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.fd = self.libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1")
        self.watched: dict[int, Path] = {}
        self.seen: dict[Path, tuple[int, int]] = {}
        try:
            self._watch(root)
            self._watch_sessions()
        except BaseException:
            self.close()
            raise

    def _watch(self, path: Path) -> None:
        if path in self.watched.values():
            return
        wd = self.libc.inotify_add_watch(self.fd, os.fsencode(path), 0x100 | 0x80 | 0x08)
        if wd < 0:
            raise OSError(ctypes.get_errno(), "inotify_add_watch", str(path))
        self.watched[wd] = path

    def _watch_sessions(self) -> None:
        for path in self.root.iterdir():
            if path.is_dir():
                self._watch(path)

    def _completed(self) -> list[Path]:
        changed = []
        for directory in self.watched.values():
            path = directory / "result.json"
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            identity = (stat.st_ino, stat.st_mtime_ns)
            if self.seen.get(path) != identity:
                self.seen[path] = identity
                changed.append(path)
        return changed

    def wait(self, seconds: float) -> list[Path]:
        """Return new terminal files, or [] when the observation interval ends."""
        stop = time.monotonic() + seconds
        while True:
            self._watch_sessions()
            if completed := self._completed():
                return completed
            remaining = stop - time.monotonic()
            if remaining <= 0 or not select.select([self.fd], [], [], remaining)[0]:
                return []
            os.read(self.fd, 65536)

    def close(self) -> None:
        os.close(self.fd)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def wait_for_result(path: Path, seconds: float) -> bool:
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "inotify_init1")
    try:
        # Results are installed atomically; also accept an ordinary closed write.
        if libc.inotify_add_watch(fd, os.fsencode(path.parent), 0x80 | 0x08) < 0:
            raise OSError(ctypes.get_errno(), "inotify_add_watch")
        if path.is_file():
            return True
        stop = time.monotonic() + seconds
        while (remaining := stop - time.monotonic()) > 0:
            if not select.select([fd], [], [], remaining)[0]:
                return False
            data = os.read(fd, 65536)
            offset = 0
            while offset < len(data):
                _, _, _, length = struct.unpack_from("iIII", data, offset)
                offset += 16
                name = os.fsdecode(data[offset:offset + length].split(b"\0", 1)[0])
                offset += length
                if name == path.name:
                    return True
        return False
    finally:
        os.close(fd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--seconds", type=float, default=3000)
    args = parser.parse_args()
    completed = wait_for_result(args.path, args.seconds)
    print(json.dumps({"event": "turn_result_ready" if completed else "observation_interval_elapsed"}), flush=True)
