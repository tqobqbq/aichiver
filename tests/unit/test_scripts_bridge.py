from __future__ import annotations

import importlib
from types import SimpleNamespace


def test_scripts_bridge_uses_configured_scripts_root(tmp_path, monkeypatch) -> None:
    scripts_root = tmp_path / "custom_scripts"
    system_dir = scripts_root / "system"
    system_dir.mkdir(parents=True)
    (system_dir / "baseline_script_base.py").write_text(
        "class BaselineCrawlerScript:\n"
        "    marker = 'configured-baseline'\n",
        encoding="utf-8",
    )
    (system_dir / "post_script_base.py").write_text(
        "class PostBaselineCrawlerScript:\n"
        "    marker = 'configured-post'\n",
        encoding="utf-8",
    )

    import webarchiver.scripts_bridge as bridge

    with monkeypatch.context() as scoped:
        scoped.setattr(
            "webarchiver.settings.get_settings",
            lambda: SimpleNamespace(scripts_root=str(scripts_root)),
        )
        configured_bridge = importlib.reload(bridge)

        assert configured_bridge.BaselineCrawlerScript.marker == "configured-baseline"
        assert configured_bridge.PostBaselineCrawlerScript.marker == "configured-post"

    importlib.reload(bridge)
