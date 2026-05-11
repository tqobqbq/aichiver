from __future__ import annotations

from webarchiver.application.script_generation import generate_script_file


class ClaudeProvider:
    def profile(self, *, samples: list[dict]) -> dict:
        sample_urls = [str(item.get('url') or '') for item in samples]
        has_thread = any('/thread/' in url or '/topic/' in url for url in sample_urls)
        has_article = any('/post/' in url or '/article/' in url for url in sample_urls)
        has_tag = any('/tag/' in url for url in sample_urls)
        has_archive = any('/archive/' in url for url in sample_urls)
        return {
            "provider": "claude",
            "stage": "profile",
            "samples": len(samples),
            "status": "analyzed",
            "has_thread_pattern": has_thread,
            "has_article_pattern": has_article,
            "has_tag_pattern": has_tag,
            "has_archive_pattern": has_archive,
            "suggested_script_name": "generated_script",
        }

    def generate(self, *, profile: dict, samples: list[dict]) -> dict:
        script_name = str(profile.get("suggested_script_name") or "generated_script")
        transport = "webarchiver.capture.requests_capture.fetch_url"
        script_path = generate_script_file(
            name=script_name,
            module_capture_transport=transport,
            script_tables=[f"{script_name}_records"],
            extra_logic={
                "thread_bias": bool(profile.get("has_thread_pattern")),
                "article_bias": bool(profile.get("has_article_pattern")),
                "tag_bias": bool(profile.get("has_tag_pattern")),
                "archive_bias": bool(profile.get("has_archive_pattern")),
                "render_label": f"generated:{script_name}",
            },
        )
        return {
            "provider": "claude",
            "stage": "generate",
            "profile": profile,
            "analysis": profile,
            "script_name": script_name,
            "script_path": script_path,
            "status": "generated",
        }

    def evaluate(self, *, archive_service, db, script_id: int, trial_urls: list[str] | None) -> dict:
        trial_results: list[dict[str, object]] = []
        if trial_urls:
            for url in trial_urls:
                trial_results.append(archive_service.capture_url_with_script(db, url=url, script_id=script_id))
        return {
            "provider": "claude",
            "stage": "evaluate",
            "trial_count": len(trial_results),
            "trial_results": trial_results,
        }

    def summarize_page(self, snapshot: dict) -> dict:
        return {"provider": "claude", "summary": None, "status": "not-implemented"}
