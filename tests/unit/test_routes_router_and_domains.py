from webarchiver.api.routes_domains import domain_public_suffix_identity_profile, list_apex_domains


def test_domains_routes_exist() -> None:
    assert callable(list_apex_domains)
    assert callable(domain_public_suffix_identity_profile)


def test_public_suffix_identity_profile_route_delegates_to_identity_helper() -> None:
    result = domain_public_suffix_identity_profile()

    assert result["profile"] == "tldextract-inspired-public-suffix-identity-profile-v1"
    assert result["source"] == "scheduler.url_identity.public_suffix_identity_profile"
    assert result["sample_profiles"]
