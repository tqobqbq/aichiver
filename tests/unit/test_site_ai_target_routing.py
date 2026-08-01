from __future__ import annotations

from urllib.parse import parse_qs, unquote, urlsplit

from webarchiver.site_ai.target_routing import (
    audit_code_owned_target_routing,
    audit_target_routing,
)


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
        "target_entry_count": 2,
        "subject_entry_count": 2,
        "generalized_probe_count": 2,
        "variant_target_count": 4,
        "variant_probe_count": 8,
        "required_query_target_count": 0,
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


def test_target_routing_generalizes_subject_query_value() -> None:
    audit = audit_target_routing(
        lambda _url: "0.py",
        entry_urls=("https://example.test/search?q=topic",),
        subject_term="topic",
    )

    assert audit["configured"] is True
    assert audit["passed"] is True
    assert audit["target_entry_count"] == 1
    assert audit["subject_entry_count"] == 1
    assert audit["generalized_probe_count"] == 1


def test_target_routing_rejects_subject_query_literal_and_near_miss() -> None:
    def literal_router(url: str) -> str:
        return "0.py" if urlsplit(url).query == "q=topic" else ""

    literal = audit_target_routing(
        literal_router,
        entry_urls=("https://example.test/search?q=topic",),
        subject_term="topic",
    )
    assert literal["passed"] is False
    assert literal["category_counts"] == {
        "benign_query_fragment_route_changed": 1,
        "required_query_values_not_generalized": 1,
        "subject_query_not_generalized": 1,
    }

    near_miss = audit_target_routing(
        lambda _url: "0.py",
        entry_urls=("https://example.test/search?q=topic",),
        subject_term="topic",
        live_check_urls=("https://example.test/search?q=other",),
    )
    assert near_miss["passed"] is False
    assert near_miss["category_counts"] == {"live_check_subject_near_miss": 1}


def test_target_routing_checks_entries_without_subject_in_url() -> None:
    audit = audit_target_routing(
        lambda _url: "",
        entry_urls=("https://example.test/latest",),
        subject_term="topic",
    )

    assert audit["configured"] is True
    assert audit["target_entry_count"] == 1
    assert audit["subject_entry_count"] == 0
    assert audit["passed"] is False
    assert audit["category_counts"] == {"target_entry_unrouted": 1}


def test_target_routing_accepts_required_query_key_and_url_decorations() -> None:
    def keyed_router(url: str) -> str:
        parsed = urlsplit(url)
        query = parse_qs(parsed.query)
        if (
            parsed.hostname == "example.test"
            and parsed.path == "/show.php"
            and query.get("id")
        ):
            return "0.py"
        return ""

    audit = audit_target_routing(
        keyed_router,
        entry_urls=("https://example.test/show.php?id=123",),
        subject_term="topic",
        live_check_urls=("https://example.test/show.php?id=456",),
    )

    assert audit["passed"] is True
    assert audit["variant_target_count"] == 2
    assert audit["variant_probe_count"] == 10
    assert audit["required_query_target_count"] == 2


def test_query_identity_rejects_path_only_router_without_target_context() -> None:
    identity_url = "https://private.example/show.php?identity_id=987654"

    def path_only_router(url: str) -> str:
        return "0.py" if urlsplit(url).path == "/show.php" else ""

    audit = audit_code_owned_target_routing(
        None,
        apex_hostname="private.example",
        route_url=path_only_router,
        live_check_urls=(identity_url,),
        query_identity_urls=(identity_url,),
    )

    assert audit["passed"] is False
    assert audit["required_query_target_count"] == 1
    assert audit["category_counts"] == {"required_query_key_not_enforced": 1}
    report = repr(audit)
    assert "private.example" not in report
    assert "identity_id" not in report
    assert "987654" not in report


def test_query_identity_accepts_exact_key_presence_and_generalized_value() -> None:
    identity_url = "https://example.test/show.php?identity_id=123"

    def keyed_router(url: str) -> str:
        parts = urlsplit(url)
        query = parse_qs(parts[3])
        if parts[2] == "/show.php" and query.get("identity_id"):
            return "0.py"
        return ""

    audit = audit_target_routing(
        keyed_router,
        entry_urls=(),
        subject_term="topic",
        live_check_urls=(identity_url,),
        query_identity_urls=(identity_url,),
    )

    assert audit["passed"] is True
    assert audit["required_query_target_count"] == 1
    assert audit["category_counts"] == {}


def test_query_identity_accepts_identity_key_alongside_tracking_key() -> None:
    identity_url = (
        "https://example.test/show.php?identity_id=123&utm_source=private-marker"
    )

    def keyed_router(url: str) -> str:
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        if parts.path == "/show.php" and query.get("identity_id"):
            return "0.py"
        return ""

    audit = audit_target_routing(
        keyed_router,
        entry_urls=(),
        subject_term="topic",
        live_check_urls=(identity_url,),
        query_identity_urls=(identity_url,),
    )

    assert audit["passed"] is True
    assert audit["required_query_target_count"] == 1
    assert audit["variant_probe_count"] == 8
    assert audit["category_counts"] == {}
    report = repr(audit)
    assert "identity_id" not in report
    assert "utm_source" not in report
    assert "private-marker" not in report


def test_listing_pagination_query_is_not_an_implicit_query_identity() -> None:
    listing_url = "https://example.test/items?page=2"

    def listing_router(url: str) -> str:
        return "0.py" if urlsplit(url).path == "/items" else ""

    audit = audit_target_routing(
        listing_router,
        entry_urls=(listing_url,),
        subject_term="topic",
        live_check_urls=(listing_url,),
    )

    assert audit["passed"] is True
    assert audit["required_query_target_count"] == 0
    assert audit["category_counts"] == {}


def test_query_identity_rejects_raw_substring_key_match_with_renamed_probe() -> None:
    identity_url = "https://example.test/show.php?id=123"

    def substring_router(url: str) -> str:
        parsed = urlsplit(url)
        if parsed.path == "/show.php" and "id=" in parsed.query:
            return "0.py"
        return ""

    audit = audit_target_routing(
        substring_router,
        entry_urls=(),
        subject_term="topic",
        live_check_urls=(identity_url,),
        query_identity_urls=(identity_url,),
    )

    assert audit["passed"] is False
    assert audit["required_query_target_count"] == 1
    assert audit["category_counts"] == {"required_query_key_not_enforced": 1}


def test_target_routing_rejects_any_query_instead_of_required_key() -> None:
    def any_query_router(url: str) -> str:
        parsed = urlsplit(url)
        if parsed.path == "/show.php" and parsed.query:
            return "0.py"
        return ""

    audit = audit_target_routing(
        any_query_router,
        entry_urls=("https://secret.example/show.php?required_id=987654",),
        subject_term="private topic",
    )

    assert audit["passed"] is False
    assert audit["category_counts"] == {"required_query_key_not_enforced": 1}
    assert audit["required_query_target_count"] == 1
    report = repr(audit)
    assert "secret.example" not in report
    assert "required_id" not in report
    assert "987654" not in report
    assert "private topic" not in report


def test_query_identity_rejects_fixed_required_query_value() -> None:
    identity_url = "https://example.test/show.php?id=123"

    def fixed_value_router(url: str) -> str:
        parsed = urlsplit(url)
        return "0.py" if parse_qs(parsed.query).get("id") == ["123"] else ""

    audit = audit_target_routing(
        fixed_value_router,
        entry_urls=(),
        subject_term="topic",
        live_check_urls=(identity_url,),
        query_identity_urls=(identity_url,),
    )

    assert audit["passed"] is False
    assert audit["required_query_target_count"] == 1
    assert audit["category_counts"] == {
        "required_query_values_not_generalized": 1
    }


def test_target_routing_rejects_fragment_or_benign_query_sensitive_routes() -> None:
    def decoration_sensitive_router(url: str) -> str:
        parsed = urlsplit(url)
        if parsed.path == "/items" and not parsed.query and not parsed.fragment:
            return "0.py"
        return ""

    audit = audit_target_routing(
        decoration_sensitive_router,
        entry_urls=("https://example.test/items",),
        subject_term="topic",
    )

    assert audit["passed"] is False
    assert audit["category_counts"] == {
        "benign_query_fragment_route_changed": 1,
        "fragment_variant_route_changed": 1,
    }


def test_target_routing_audits_live_check_variants_independently() -> None:
    def router(url: str) -> str:
        parsed = urlsplit(url)
        if parsed.path == "/entry":
            return "0.py"
        if parsed.path == "/detail" and not parsed.fragment:
            return "1.py"
        return ""

    audit = audit_target_routing(
        router,
        entry_urls=("https://example.test/entry",),
        subject_term="topic",
        live_check_urls=("https://example.test/detail",),
    )

    assert audit["passed"] is False
    assert audit["variant_target_count"] == 2
    assert audit["category_counts"] == {
        "benign_query_fragment_route_changed": 1,
        "fragment_variant_route_changed": 1,
    }
