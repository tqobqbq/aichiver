from webarchiver.capture.escalation import adapters
from webarchiver.settings import Settings


def test_solver_statuses_report_unconfigured_plugins() -> None:
    statuses = adapters.solver_statuses(Settings())

    assert statuses["selected"] == {"cloudflare": None, "captcha": None}
    assert all(
        plugin["status"] == "unavailable"
        for plugin in statuses["plugins"]
    )


def test_solver_statuses_select_one_configured_plugin_per_kind() -> None:
    statuses = adapters.solver_statuses(
        Settings(
            flaresolverr_endpoint="http://fs.local:8191",
            twocaptcha_api_key="one",
            capsolver_api_key="two",
        )
    )

    assert statuses["selected"] == {
        "cloudflare": "flaresolverr",
        "captcha": "2captcha",
    }
    by_name = {plugin["name"]: plugin for plugin in statuses["plugins"]}
    assert by_name["flaresolverr"]["status"] == "enabled"
    assert by_name["2captcha"]["status"] == "enabled"
    assert by_name["capsolver"]["status"] == "configured"
