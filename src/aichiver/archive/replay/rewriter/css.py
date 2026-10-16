"""CSS URL rewriting for offline replay."""

from __future__ import annotations

from .runtime import archived_url


def rewrite_replay_css(
    css: str,
    *,
    base_url: str,
    parent_timestamp: int,
    replay_origin: str,
) -> str:
    return _rewrite_css_tokens(
        css,
        lambda value: archived_url(
            value,
            base_url=base_url,
            parent_timestamp=parent_timestamp,
            replay_origin=replay_origin,
        ),
    )

def _rewrite_css_tokens(css: str, mapper) -> str:
    output: list[str] = []
    index = 0
    import_pending = False
    while index < len(css):
        if css.startswith("/*", index):
            end = css.find("*/", index + 2)
            end = len(css) if end < 0 else end + 2
            output.append(css[index:end])
            index = end
            continue
        character = css[index]
        if character in {"'", '"'}:
            token, index = _css_string(css, index)
            if import_pending:
                quote_char = token[0]
                mapped = mapper(_css_unescape(token[1:-1]))
                output.append(f"{quote_char}{mapped}{quote_char}")
                import_pending = False
            else:
                output.append(token)
            continue
        if css[index : index + 7].casefold() == "@import" and _identifier_boundary(css, index + 7):
            output.append(css[index : index + 7])
            index += 7
            import_pending = True
            continue
        if css[index : index + 3].casefold() == "url" and _identifier_boundary(css, index + 3):
            cursor = index + 3
            while cursor < len(css) and css[cursor].isspace():
                cursor += 1
            if cursor < len(css) and css[cursor] == "(":
                token, cursor = _css_url(css, index, cursor)
                raw = token[token.find("(") + 1 : -1].strip()
                quote_char = raw[0] if raw[:1] in {"'", '"'} and raw[-1:] == raw[:1] else "'"
                if raw[:1] in {"'", '"'} and raw[-1:] == raw[:1]:
                    raw = raw[1:-1]
                output.append(f"url({quote_char}{mapper(_css_unescape(raw))}{quote_char})")
                index = cursor
                import_pending = False
                continue
        output.append(character)
        if character == ";":
            import_pending = False
        index += 1
    return "".join(output)

def _css_string(css: str, start: int) -> tuple[str, int]:
    quote_char = css[start]
    index = start + 1
    while index < len(css):
        if css[index] == "\\":
            index += 2
            continue
        if css[index] == quote_char:
            return css[start : index + 1], index + 1
        index += 1
    return css[start:], len(css)

def _css_url(css: str, start: int, opening: int) -> tuple[str, int]:
    index = opening + 1
    quote_char: str | None = None
    while index < len(css):
        character = css[index]
        if character == "\\":
            index += 2
            continue
        if quote_char:
            if character == quote_char:
                quote_char = None
        elif character in {"'", '"'}:
            quote_char = character
        elif character == ")":
            return css[start : index + 1], index + 1
        index += 1
    return css[start:], len(css)

def _identifier_boundary(css: str, index: int) -> bool:
    return index >= len(css) or not (css[index].isalnum() or css[index] in {"_", "-"})

def _css_unescape(value: str) -> str:
    return value.replace("\\\n", "").replace("\\\r\n", "")
