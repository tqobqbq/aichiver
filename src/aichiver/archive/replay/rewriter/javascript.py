"""Static JavaScript module-specifier rewriting."""

from __future__ import annotations

from dataclasses import dataclass

from .runtime import archived_url


def rewrite_replay_javascript(
    source: str,
    *,
    base_url: str,
    parent_timestamp: int,
    replay_origin: str,
) -> str:
    """Rewrite statically identifiable ESM specifiers without changing code shape.

    The lexer deliberately skips constructs it cannot prove are string-literal
    module specifiers. CSP and replay-origin routing then make those cases fail
    locally instead of reaching the live origin.
    """

    tokens = _javascript_tokens(source)
    replacements: dict[tuple[int, int], str] = {}
    for index, token in enumerate(tokens):
        if token.kind != "identifier" or token.value not in {"import", "export"}:
            continue
        if index and tokens[index - 1].value == ".":
            continue
        string_token = _module_specifier_token(tokens, index)
        if string_token is None:
            continue
        specifier = _javascript_string_value(string_token.value)
        if specifier is None or not _is_url_like_module_specifier(specifier):
            continue
        mapped = archived_url(
            specifier,
            base_url=base_url,
            parent_timestamp=parent_timestamp,
            replay_origin=replay_origin,
        )
        if mapped != specifier:
            replacements[(string_token.start, string_token.end)] = _javascript_string(mapped, string_token.value[0])
    if not replacements:
        return source
    ordered = sorted(replacements.items())
    parts: list[str] = []
    cursor = 0
    for (start, end), replacement in ordered:
        if start < cursor:
            output = source
            for (fallback_start, fallback_end), fallback in reversed(ordered):
                output = output[:fallback_start] + fallback + output[fallback_end:]
            return output
        parts.extend((source[cursor:start], replacement))
        cursor = end
    parts.append(source[cursor:])
    return "".join(parts)

@dataclass(frozen=True, slots=True)
class _JavaScriptToken:
    kind: str
    value: str
    start: int
    end: int

def _javascript_tokens(source: str) -> list[_JavaScriptToken]:
    tokens: list[_JavaScriptToken] = []
    index = 0
    while index < len(source):
        character = source[index]
        if character.isspace():
            index += 1
            continue
        if source.startswith("//", index):
            newline = source.find("\n", index + 2)
            index = len(source) if newline < 0 else newline + 1
            continue
        if source.startswith("/*", index):
            closing = source.find("*/", index + 2)
            index = len(source) if closing < 0 else closing + 2
            continue
        if character in {"'", '"'}:
            end = _scan_javascript_quoted(source, index, character)
            tokens.append(_JavaScriptToken("string", source[index:end], index, end))
            index = end
            continue
        if character == "`":
            index = _scan_javascript_quoted(source, index, character)
            continue
        if _javascript_identifier_start(character):
            end = index + 1
            while end < len(source) and _javascript_identifier_part(source[end]):
                end += 1
            tokens.append(_JavaScriptToken("identifier", source[index:end], index, end))
            index = end
            continue
        if character.isdigit():
            end = index + 1
            while end < len(source) and (source[end].isalnum() or source[end] in {".", "_"}):
                end += 1
            tokens.append(_JavaScriptToken("number", source[index:end], index, end))
            index = end
            continue
        if character == "/" and _javascript_regex_can_start(tokens[-1] if tokens else None):
            end = _scan_javascript_regex(source, index)
            tokens.append(_JavaScriptToken("regex", source[index:end], index, end))
            index = end
            continue
        tokens.append(_JavaScriptToken("punctuation", character, index, index + 1))
        index += 1
    return tokens

def _module_specifier_token(tokens: list[_JavaScriptToken], index: int) -> _JavaScriptToken | None:
    token = tokens[index]
    following = index + 1
    if following >= len(tokens):
        return None
    if token.value == "import":
        if tokens[following].value == "(":
            following += 1
            return tokens[following] if following < len(tokens) and tokens[following].kind == "string" else None
        if tokens[following].kind == "string":
            return tokens[following]
        if tokens[following].value == ".":
            return None
    for cursor in range(following, len(tokens) - 1):
        current = tokens[cursor]
        if current.value == ";":
            break
        if current.kind == "identifier" and current.value == "from" and tokens[cursor + 1].kind == "string":
            return tokens[cursor + 1]
    return None

def _javascript_string_value(token: str) -> str | None:
    if len(token) < 2 or token[-1] != token[0] or token[0] not in {"'", '"'}:
        return None
    value = token[1:-1]
    if "\\" not in value:
        return value
    unescaped = value.replace("\\/", "/")
    return unescaped if "\\" not in unescaped else None

def _javascript_string(value: str, quote_character: str) -> str:
    escaped = value.replace("\\", "\\\\").replace(quote_character, f"\\{quote_character}")
    return f"{quote_character}{escaped}{quote_character}"

def _is_url_like_module_specifier(value: str) -> bool:
    lowered = value.casefold()
    return value.startswith(("/", "./", "../", "?", "#")) or lowered.startswith(("http://", "https://"))

def _scan_javascript_quoted(source: str, start: int, quote_character: str) -> int:
    index = start + 1
    while index < len(source):
        if source[index] == "\\":
            index += 2
            continue
        if source[index] == quote_character:
            return index + 1
        index += 1
    return len(source)

def _scan_javascript_regex(source: str, start: int) -> int:
    index = start + 1
    character_class = False
    while index < len(source):
        character = source[index]
        if character == "\\":
            index += 2
            continue
        if character == "[":
            character_class = True
        elif character == "]":
            character_class = False
        elif character == "/" and not character_class:
            index += 1
            while index < len(source) and _javascript_identifier_part(source[index]):
                index += 1
            return index
        elif character in {"\n", "\r"}:
            return start + 1
        index += 1
    return len(source)

def _javascript_regex_can_start(previous: _JavaScriptToken | None) -> bool:
    if previous is None:
        return True
    if previous.kind == "identifier":
        return previous.value in {
            "await", "case", "delete", "in", "instanceof", "new", "of", "return", "throw", "typeof", "void", "yield"
        }
    if previous.kind in {"number", "regex", "string"} or previous.value in {")", "]", "}"}:
        return False
    return previous.value != "."

def _javascript_identifier_start(character: str) -> bool:
    return character in {"$", "_"} or character.isalpha() or ord(character) >= 128

def _javascript_identifier_part(character: str) -> bool:
    return _javascript_identifier_start(character) or character.isdigit()
