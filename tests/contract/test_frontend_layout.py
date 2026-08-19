from __future__ import annotations

from tests.contract.repository_structure_support import ROOT


def test_frontend_has_one_feature_first_layout() -> None:
    frontend_root = ROOT / "frontend/src"
    for old_leaf in (
        "App.tsx",
        "main.tsx",
        "api.ts",
        "types.ts",
        "styles.css",
    ):
        assert (frontend_root / old_leaf).exists() is False

    assert {path.name for path in (frontend_root / "app").glob("*.tsx")} == {
        "App.tsx",
        "main.tsx",
    }
    assert {
        path.name for path in (frontend_root / "features").iterdir() if path.is_dir()
    } == {
        "archive",
        "crawl",
        "data",
        "overview",
        "review",
        "settings",
        "site_ai",
    }
    assert (frontend_root / "shared/api/client.ts").is_file()
    assert (frontend_root / "shared/api/wire.ts").is_file()
    assert (frontend_root / "shared/api/types.ts").exists() is False
    assert (frontend_root / "shared/styles/app.css").is_file()
