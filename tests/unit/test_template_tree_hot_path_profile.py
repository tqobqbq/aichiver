from webarchiver.site_ai.template_tree.codec import to_codec_html
from webarchiver.site_ai.template_tree.hot_path_profile import (
    codec_hot_path_profile,
)
from webarchiver.site_ai.template_tree.model import Hole, Template


def test_hot_path_profile_compiles_an_explicit_codec(tmp_path) -> None:
    codec_path = tmp_path / "article.codec.html"
    codec_path.write_text(
        to_codec_html(
            Template(parts=["<main><h1>", Hole(field="title"), "</h1></main>"])
        ),
        encoding="utf-8",
    )

    profile = codec_hot_path_profile(
        codec_path=codec_path,
        html="<main><h1>Example</h1></main>",
        iterations=2,
        verify_round_trip=True,
    )

    assert profile["codec_path"] == str(codec_path)
    assert profile["status_counts"] == {"ok": 2}
    assert profile["last_extracted_field_count"] == 1
    assert profile["round_trip_ok"] is True
