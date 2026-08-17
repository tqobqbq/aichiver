from uuid import UUID

import pytest

from webarchiver.scheduler.domain_identity import extract_domain_parts
from webarchiver.url_identity import (
    canonical_wire_url,
    embedded_original_url,
    parse_unix_second,
    path_digest,
    persisted_url_identity,
    reconstruct_persisted_url,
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


def test_canonical_wire_url_folds_one_dns_root_marker_and_rejects_empty_labels() -> None:
    assert canonical_wire_url("https://WWW.Example.COM./path") == (
        "https://www.example.com/path"
    )

    for value in (
        "https://.example.com/",
        "https://www..example.com/",
        "https://example.com../",
        "https://./",
    ):
        with pytest.raises(ValueError, match="empty hostname label"):
            canonical_wire_url(value)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/", "d6f5222f-fc6d-3eaf-4742-92953285562e"),
        ("/items?page=1", "55a6b0ce-14aa-0a00-29f3-2127cfc3630a"),
        (
            "@port=8443:/items?page=1",
            "349348be-ea4d-0ae1-fde2-fe243b670776",
        ),
        (
            "/%C3%BCber?q=%E7%BA%A2",
            "897a5f47-38fb-be51-db28-c24729fd6044",
        ),
        ("/path?empty=", "76446c0c-62f8-e717-19df-5f9b88b72a61"),
    ],
)
def test_path_digest_is_full_xxh3_128_uuid_golden_vector(
    path: str,
    expected: str,
) -> None:
    digest = path_digest(path)

    assert isinstance(digest, UUID)
    assert digest == UUID(expected)


def test_path_digest_requires_the_complete_text_identity() -> None:
    assert path_digest("/items") != path_digest("@port=8443:/items")
    assert path_digest("/items?a=1&b=2") != path_digest("/items?b=2&a=1")
    with pytest.raises(TypeError, match="must be text"):
        path_digest(b"/items")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    (
        "source",
        "apex_hostname",
        "subdomain",
        "is_https",
        "expected_path",
        "expected",
    ),
    [
        (
            "https://example.com./",
            "example.com",
            None,
            True,
            "/",
            "https://example.com/",
        ),
        (
            "https://www.example.com/a%2Fb?b=2&a=1&empty=",
            "example.com",
            "www",
            True,
            "/a%2Fb?b=2&a=1&empty=",
            "https://www.example.com/a%2Fb?b=2&a=1&empty=",
        ),
        (
            "https://bücher.example:8443/über?q=红",
            "example",
            "xn--bcher-kva",
            True,
            "@port=8443:/%C3%BCber?q=%E7%BA%A2",
            "https://xn--bcher-kva.example:8443/%C3%BCber?q=%E7%BA%A2",
        ),
        (
            "http://[2001:0db8::1]:8080/a?x=1",
            "2001:db8::1",
            None,
            False,
            "@port=8080:/a?x=1",
            "http://[2001:db8::1]:8080/a?x=1",
        ),
    ],
)
def test_persisted_url_reconstruction_is_the_exact_canonical_inverse(
    source: str,
    apex_hostname: str,
    subdomain: str | None,
    is_https: bool,
    expected_path: str,
    expected: str,
) -> None:
    scheme, hostname, path = persisted_url_identity(source)

    assert scheme == ("https" if is_https else "http")
    assert hostname == (f"{subdomain}.{apex_hostname}" if subdomain else apex_hostname)
    assert path == expected_path
    assert reconstruct_persisted_url(
        apex_hostname=apex_hostname,
        subdomain=subdomain,
        is_https=is_https,
        path=path,
    ) == expected


@pytest.mark.parametrize(
    "source",
    [
        "https://example.com./",
        "https://deep.www.example.co.uk/a%2Fb?b=2&a=1&empty=",
        "https://bücher.example:8443/über?q=红",
        "http://[2001:0db8::1]:8080/a?x=1",
        "http://127.0.0.1./",
    ],
)
def test_domain_decomposition_and_persisted_path_round_trip_without_raw_url(
    source: str,
) -> None:
    canonical = canonical_wire_url(source)
    scheme, _hostname, path = persisted_url_identity(canonical)
    apex_hostname, subdomain = extract_domain_parts(canonical)

    assert apex_hostname is not None
    assert reconstruct_persisted_url(
        apex_hostname=apex_hostname,
        subdomain=subdomain,
        is_https=scheme == "https",
        path=path,
    ) == canonical


@pytest.mark.parametrize(
    ("apex_hostname", "subdomain", "is_https", "path"),
    [
        ("Example.com", None, True, "/"),
        ("example.com.", None, True, "/"),
        ("example.com", "", True, "/"),
        ("2001:db8::1", "www", True, "/"),
        ("example.com", None, True, "items"),
        ("example.com", None, True, "@port=0443:/items"),
        ("example.com", None, True, "@port=443:/items"),
        ("example.com", None, True, "@port=70000:/items"),
        ("example.com", None, True, "/items#fragment"),
        ("example.com", None, True, "/items/%GG"),
    ],
)
def test_persisted_url_reconstruction_fails_closed_on_noncanonical_components(
    apex_hostname: str,
    subdomain: str | None,
    is_https: bool,
    path: str,
) -> None:
    with pytest.raises((TypeError, ValueError)):
        reconstruct_persisted_url(
            apex_hostname=apex_hostname,
            subdomain=subdomain,
            is_https=is_https,
            path=path,
        )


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
