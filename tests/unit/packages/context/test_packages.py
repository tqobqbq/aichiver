from unittest.mock import Mock

from aichiver.packages.context.packages import DirectPackages, route_admission
from aichiver.packages.context.parent import PackageAdmission
from aichiver.packages.routing import ApexRoute


def test_route_admission_preserves_policy_and_first_seen_package_groups(monkeypatch):
    session = object()
    items = [
        ("ready.example", "https://ready.example/first"),
        ("unknown.example", "https://unknown.example/new"),
        ("ready.example", "https://ready.example/second"),
        ("waiting.example", "https://waiting.example/queued"),
        ("blocked.example", "https://blocked.example/blocked"),
        ("modifying.example", "https://modifying.example/updating"),
        ("unavailable.example", "https://unavailable.example/unpublished"),
        ("builtin.example", "https://builtin.example/current"),
    ]
    routes = {
        "ready.example": ApexRoute(7, "ready"),
        "waiting.example": ApexRoute(9, "waiting"),
        "blocked.example": ApexRoute(7, "modifying", blacklisted=True),
        "modifying.example": ApexRoute(7, "modifying"),
        "unavailable.example": ApexRoute(7, "unavailable"),
        "builtin.example": ApexRoute(0, "ready"),
    }
    lookup = Mock(return_value=routes)
    monkeypatch.setattr("aichiver.packages.context.packages.apex_routes", lookup)
    calls = []

    def admit(package_id, urls):
        calls.append((package_id, urls))
        return [package_id != 0 and not url.endswith("/second") for url in urls]

    admission = PackageAdmission(
        7, admit_local=lambda urls: admit(7, urls), admit_foreign=admit,
    )
    accepted = route_admission(session, admission, items)

    assert accepted == {url: result for (_, url), result in zip(
        items, [True, False, False, True, False, True, True, False], strict=True,
    )}
    assert calls == [
        (7, [items[0][1], items[2][1]]),
        (0, [items[1][1], items[7][1]]),
        (9, [items[3][1]]),
    ]
    lookup.assert_called_once()
    assert lookup.call_args.args[0] is session
    assert list(lookup.call_args.args[1]) == list(dict.fromkeys(hostname for hostname, _ in items))


def test_direct_packages_canonicalizes_before_the_shared_policy(monkeypatch):
    canonical = "https://www.example.com/item"
    shared = Mock(return_value={canonical: False})
    monkeypatch.setattr("aichiver.packages.context.packages.route_admission", shared)
    session, admission = object(), object()

    assert DirectPackages(session, admission=admission).can_admit_url(
        "https://WWW.Example.com/item#section",
    ) is False
    shared.assert_called_once_with(session, admission, [("example.com", canonical)])
