from webarchiver.api.routes_domains import domain_public_suffix_identity_profile, list_apex_domains


def test_domain_routes_keep_identity_and_listing_surface() -> None:
    assert callable(list_apex_domains)
    assert callable(domain_public_suffix_identity_profile)
