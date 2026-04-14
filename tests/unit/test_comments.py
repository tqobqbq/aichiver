from webarchiver.parsing.comments import extract_comments


def test_extract_comments_from_simple_markup() -> None:
    html = """
    <html><body>
      <div class='comment'>
        <span class='author'>Alice</span>
        <p>Hello world</p>
      </div>
      <div class='comment'>
        <span class='author'>Bob</span>
        <p>Reply text</p>
      </div>
    </body></html>
    """
    comments = extract_comments(html)
    assert len(comments) == 2
    assert comments[0].author_name == "Alice"
    assert "Hello world" in comments[0].body_text
