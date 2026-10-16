"""Run accepted packages with current runtime code for post-round diagnostics.

This does not resume or rewrite a frozen generation round. Start only after
generation and publication have finished; do not submit new authoring jobs.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import uvicorn

from local_experiments.site_ai.server import load_configuration, round_proxy_pool


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("configuration", type=Path)
    args = parser.parse_args()
    configuration = load_configuration(args.configuration)
    for key in ("environment", "codex_environment", "claude_environment"):
        os.environ.update(configuration.get(key, {}))
    with round_proxy_pool(configuration):
        uvicorn.run("aichiver.app:app", host="127.0.0.1", port=8000, workers=1)


if __name__ == "__main__":
    main()
