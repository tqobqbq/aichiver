from __future__ import annotations

from tests.contract.repository_structure_support import ROOT


def test_capture_and_replay_large_modules_have_owned_subpackages() -> None:
    expected = {
        "capture/persistence": {
            "__init__.py",
            "graph.py",
            "latest.py",
            "models.py",
            "readback.py",
            "serialization.py",
            "writer.py",
        },
        "capture/requests_capture": {
            "__init__.py",
            "direct_transport.py",
            "facade.py",
            "proxy_transport.py",
            "response_stream.py",
            "transport_pool.py",
        },
        "replay/capture_lookup": {
            "__init__.py",
            "graph.py",
            "models.py",
            "queries.py",
            "selection.py",
            "validation.py",
        },
        "replay/rewriter": {
            "__init__.py",
            "css.py",
            "decision.py",
            "html.py",
            "javascript.py",
            "runtime.py",
        },
    }
    source_root = ROOT / "src/aichiver"
    for relative, files in expected.items():
        assert (source_root / f"{relative}.py").exists() is False
        assert {path.name for path in (source_root / relative).glob("*.py")} == files
