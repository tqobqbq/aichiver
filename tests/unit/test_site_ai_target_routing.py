from __future__ import annotations

from urllib.parse import unquote, urlsplit

from webarchiver.site_ai.target_routing import audit_target_routing


SUBJECT = "日本語の主題"
ENTRIES = (
    "https://example.test/tags/日本語の主題/novels",
    "https://example.test/tags/%E6%97%A5%E6%9C%AC%E8%AA%9E%E3%81%AE%E4%B8%BB%E9%A1%8C/manga",
)


def _structural_router(url: str) -> str:
    parsed = urlsplit(url)
    segments = [unquote(item) for item in parsed.path.split("/") if item]
    if parsed.hostname != "example.test" or len(segments) != 3 or segments[0] != "tags":
        return ""
    return {"novels": "0.py", "manga": "1.py"}.get(segments[2], "")


def test_target_routing_accepts_structural_subject_segment_and_exact_entries() -> None:
    audit = audit_target_routing(
        _structural_router,
        entry_urls=ENTRIES,
        subject_term=SUBJECT,
        live_check_urls=ENTRIES,
    )

    assert audit == {
        "profile": "webarchiver-target-routing-v1",
        "configured": True,
        "subject_entry_count": 2,
        "generalized_probe_count": 2,
        "live_check_near_miss_count": 0,
        "violation_count": 0,
        "category_counts": {},
        "passed": True,
    }


def test_target_routing_rejects_router_literal_for_supplied_subject() -> None:
    def literal_router(url: str) -> str:
        segments = [unquote(item) for item in urlsplit(url).path.split("/") if item]
        if len(segments) == 3 and segments[0] == "tags" and segments[1] == SUBJECT:
            return {"novels": "0.py", "manga": "1.py"}.get(segments[2], "")
        return ""

    audit = audit_target_routing(
        literal_router,
        entry_urls=ENTRIES,
        subject_term=SUBJECT,
    )

    assert audit["passed"] is False
    assert audit["category_counts"] == {"subject_path_not_generalized": 2}
    assert SUBJECT not in repr(audit)
    assert "example.test" not in repr(audit)


def test_target_routing_rejects_live_check_that_changes_only_subject_segment() -> None:
    audit = audit_target_routing(
        _structural_router,
        entry_urls=ENTRIES,
        subject_term=SUBJECT,
        live_check_urls=(
            "https://example.test/tags/近似だが誤り/novels",
            "https://example.test/artworks/123",
        ),
    )

    assert audit["passed"] is False
    assert audit["live_check_near_miss_count"] == 1
    assert audit["category_counts"] == {"live_check_subject_near_miss": 1}
    assert "近似だが誤り" not in repr(audit)


def test_target_routing_is_not_applicable_when_subject_is_not_a_path_segment() -> None:
    audit = audit_target_routing(
        lambda _url: "0.py",
        entry_urls=("https://example.test/search?q=topic",),
        subject_term="topic",
        live_check_urls=("https://example.test/search?q=other",),
    )

    assert audit["configured"] is False
    assert audit["passed"] is True
    assert audit["generalized_probe_count"] == 0
