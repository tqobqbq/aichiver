"""Run an experiment command with the prepared deployment's environment."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--round-config", type=Path, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command
    if command[:1] == ["--"]:
        command = command[1:]
    if not command:
        parser.error("a command is required after --")
    configuration = json.loads(args.round_config.read_text())
    environment = {**os.environ, **configuration["environment"]}
    os.execvpe(command[0], command, environment)


if __name__ == "__main__":
    main()
