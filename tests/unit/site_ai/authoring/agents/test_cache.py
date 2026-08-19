from __future__ import annotations

from aichiver.site_ai.authoring.agents.cache import ai_response_cache_clear_profile, ai_response_cache_maintenance_profile


def test_ai_response_cache_maintenance_uses_bounded_default_ttl_and_size(tmp_path) -> None:
    result = ai_response_cache_maintenance_profile(cache_dir=str(tmp_path / "missing-cache"))

    assert result["ttl_seconds"] == 604_800
    assert result["max_entry_bytes"] == 262_144
    assert result["prompt_text_returned"] is False
    assert result["raw_completion_text_returned"] is False
    assert result["api_key_returned"] is False


def test_ai_response_cache_clear_deletes_only_json_entries(tmp_path) -> None:
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    (cache_dir / "a.json").write_text("{}", encoding="utf-8")
    (cache_dir / "b.json").write_text("{}", encoding="utf-8")
    (cache_dir / "keep.txt").write_text("x", encoding="utf-8")

    result = ai_response_cache_clear_profile(cache_dir=str(cache_dir))

    assert result["profile"] == "aichiver-ai-provider-local-json-response-cache-clear-v1"
    assert result["scanned_entry_count"] == 2
    assert result["deleted_entry_count"] == 2
    assert result["failed_delete_count"] == 0
    assert not (cache_dir / "a.json").exists()
    assert (cache_dir / "keep.txt").exists()
