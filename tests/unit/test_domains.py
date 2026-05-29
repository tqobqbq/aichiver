from webarchiver.scheduler.domain_identity import extract_domain_parts


def test_extract_domain_parts_for_subdomain() -> None:
    apex, subdomain = extract_domain_parts("https://forum.example.com/thread/1")
    assert apex == "example.com"
    assert subdomain == "forum"


def test_extract_domain_parts_for_apex_domain() -> None:
    apex, subdomain = extract_domain_parts("https://example.com/post/1")
    assert apex == "example.com"
    assert subdomain is None
