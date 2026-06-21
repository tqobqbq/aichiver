from pathlib import Path

from webarchiver.script_runtime.loader import clear_script_module_cache, load_script_module


def test_can_load_domain_script_module() -> None:
    path = Path(__file__).resolve().parents[2] / "scripts" / "domain" / "example_com.py"
    module = load_script_module(str(path))
    assert hasattr(module, 'capture_url')
    assert hasattr(module, 'render_view')


def test_load_script_module_caches_by_path_mtime_and_size(tmp_path) -> None:
    clear_script_module_cache()
    script = tmp_path / "cached.py"
    counter = tmp_path / "count.txt"
    script.write_text(
        "from pathlib import Path\n"
        f"p = Path({str(counter)!r})\n"
        "n = int(p.read_text() or '0') if p.exists() else 0\n"
        "p.write_text(str(n + 1))\n"
        "VALUE = n + 1\n",
        encoding="utf-8",
    )

    first = load_script_module(str(script))
    second = load_script_module(str(script))

    assert first is second
    assert first.VALUE == 1
    assert counter.read_text(encoding="utf-8") == "1"


def test_load_script_module_reloads_when_file_changes(tmp_path) -> None:
    clear_script_module_cache()
    script = tmp_path / "changing.py"
    base_ns = 1_700_000_000_000_000_000
    script.write_text("VALUE = 1\n", encoding="utf-8")
    script.touch()
    import os

    os.utime(script, ns=(base_ns, base_ns))
    first = load_script_module(str(script))

    script.write_text("VALUE = 2\n", encoding="utf-8")
    os.utime(script, ns=(base_ns + 1, base_ns + 1))
    second = load_script_module(str(script))

    assert first is not second
    assert first.VALUE == 1
    assert second.VALUE == 2
