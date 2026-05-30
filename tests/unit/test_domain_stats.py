from webarchiver.scheduler.domain_identity import extract_apex_domain, extract_domain_parts


def test_domain_identity_groups_by_public_suffix_apex() -> None:
    assert extract_apex_domain("https://forum.example.co.uk/thread") == "example.co.uk"
    assert extract_domain_parts("https://forum.example.co.uk/thread") == ("example.co.uk", "forum")
