from __future__ import annotations

from tests.unit.site_ai.authoring.tools.broker.support import (
    Path,
    pytest,
    review_paths,
)


@pytest.fixture(autouse=True)
def _isolate_approved_knowledge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        review_paths,
        "scripts_root",
        lambda _configured_root=None: tmp_path / "scripts",
    )
