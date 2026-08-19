"""Environment projection shared by authoring CLI transports."""

from __future__ import annotations

import os
from collections.abc import Mapping


def site_ai_cli_env(
    *,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return the host environment without project database credentials."""

    env = dict(os.environ if base_env is None else base_env)
    for name in tuple(env):
        if name == "DATABASE_URL" or name.endswith("_DATABASE_URL"):
            env.pop(name)
    return env
