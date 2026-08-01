import pytest

from webarchiver.url_identity import (
    canonical_wire_url,
    embedded_original_url,
    equivalent_persisted_urls,
    parse_unix_second,
    replay_url,
)


def test_canonical_wire_url_preserves_ascii_request_target_and_encodes_unicode() -> None:
    assert canonical_wire_url("https://例子.测试/路径/%2F?a=一&a=%23&empty=") == (
        "https://xn--fsqu00a.xn--0zwm56d/%E8%B7%AF%E5%BE%84/%2F?"
        "a=%E4%B8%80&a=%23&empty="
    )
    assert canonical_wire_url("http://%65xample.com:80/") == "http://example.com/"
    assert canonical_wire_url("http://[2001:0db8::1]/") == "http://[2001:db8::1]/"
    assert canonical_wire_url("http://faß.de/") == "http://xn--fa-hia.de/"


@pytest.mark.parametrize(
    ("source", "expected_path"),
    [
        ("/a/../b", "/b"),
        ("/a/%2e%2e/b", "/b"),
        ("/a/.%2E/b", "/b"),
        ("/a/%2e./b", "/b"),
        ("/a//../b", "/a/b"),
        ("//../b", "/b"),
        ("/a///../../b", "/a/b"),
        ("/%2e//b", "//b"),
        ("/a//..", "/a/"),
        ("/a/%252e%252e/b", "/a/%252e%252e/b"),
        ("/a/..;x/b", "/a/..;x/b"),
    ],
)
def test_canonical_wire_url_matches_browser_dot_segment_normalization(
    source: str,
    expected_path: str,
) -> None:
    assert canonical_wire_url(f"https://example.com{source}") == f"https://example.com{expected_path}"


def test_equivalent_reads_are_bounded_and_never_decode_reserved_ascii() -> None:
    candidates = equivalent_persisted_urls(
        "https://xn--bcher-kva.example/%C3%BCber?next=%2Fkeep&name=%C3%A4"
    )

    assert "https://bücher.example/über?next=%2Fkeep&name=ä" in candidates
    assert all("next=/keep" not in candidate for candidate in candidates)
    assert len(candidates) <= 8


def test_embedded_original_url_uses_raw_path_and_original_query_once() -> None:
    assert embedded_original_url(
        b"/render/100/https://example.com/a%2Fb",
        b"x=1&x=2%23part",
        timestamp_text="100",
    ) == "https://example.com/a%2Fb?x=1&x=2%23part"


def test_replay_url_keeps_raw_url_readable_and_fragment_outside_request_identity() -> None:
    assert replay_url(
        "https://archive.example",
        123,
        "https://example.com/a b?q=值#part",
    ) == "https://archive.example/render/123/https://example.com/a%20b?q=%E5%80%BC#part"
    assert replay_url(
        "https://archive.example",
        123,
        "https://example.com/#章节 1",
    ).endswith("#%E7%AB%A0%E8%8A%82%201")


@pytest.mark.parametrize("value", ["", "-1", "1.5", "2026-01-01", "01", " 1"])
def test_unix_timestamp_parser_accepts_only_canonical_nonnegative_decimal(value: str) -> None:
    with pytest.raises(ValueError):
        parse_unix_second(value)


def test_url_validation_rejects_userinfo_bad_ports_controls_and_percent_escapes() -> None:
    for value in (
        "https://user:secret@example.com/",
        "https://example.com:bad/",
        "https://example.com/%GG",
        "https://exa mple.com/",
        "http://[fe80::1%25eth0]/",
        "https://example.com/\npath",
        "file:///tmp/data",
    ):
        with pytest.raises(ValueError):
            canonical_wire_url(value)
