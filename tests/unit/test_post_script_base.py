from webarchiver.scripts_bridge import PostBaselineCrawlerScript


def test_post_baseline_base_exists() -> None:
    assert PostBaselineCrawlerScript is not None
