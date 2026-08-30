from pathlib import Path

import pytest

from aichiver.site_ai.authoring.preflight.host import (
    _host_authoring_cgroup_root,
)


@pytest.mark.parametrize(
    "value",
    (None, "", "relative", "/", "/sys/fs/cgroup", " /delegated"),
)
def test_host_authoring_cgroup_root_rejects_implicit_or_broad_values(
    value: str | None,
) -> None:
    assert _host_authoring_cgroup_root(value) is None


def test_host_authoring_cgroup_root_accepts_an_explicit_subtree() -> None:
    assert _host_authoring_cgroup_root("/sys/fs/cgroup/aichiver") == Path(
        "/sys/fs/cgroup/aichiver"
    )
