"""Lossless cookie-jar wire format shared by HTTP helper workers."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy


_REQUIRED_KEYS = frozenset(
    {
        "name",
        "value",
        "domain",
        "domain_specified",
        "domain_initial_dot",
        "path",
        "path_specified",
        "secure",
        "discard",
        "http_only",
    }
)
_OPTIONAL_KEYS = frozenset({"expires"})


def encode_cookie_jar(jar: CookieJar) -> tuple[dict[str, object], ...]:
    if not isinstance(jar, CookieJar):
        raise TypeError("HTTP cookies require CookieJar")
    result: list[dict[str, object]] = []
    for cookie in jar:
        value: dict[str, object] = {
            "name": cookie.name,
            "value": cookie.value or "",
            "domain": cookie.domain,
            "domain_specified": bool(cookie.domain_specified),
            "domain_initial_dot": bool(cookie.domain_initial_dot),
            "path": cookie.path,
            "path_specified": bool(cookie.path_specified),
            "secure": bool(cookie.secure),
            "discard": bool(cookie.discard),
            "http_only": bool(
                cookie.has_nonstandard_attr("HttpOnly")
                or cookie.has_nonstandard_attr("httponly")
            ),
        }
        if cookie.expires is not None:
            value["expires"] = int(cookie.expires)
        result.append(value)
    return tuple(result)


def decode_cookie_jar(values: Iterable[Mapping[str, object]]) -> CookieJar:
    jar = CookieJar(
        policy=DefaultCookiePolicy(
            strict_ns_domain=DefaultCookiePolicy.DomainStrict,
        )
    )
    for value in values:
        if not isinstance(value, Mapping):
            raise TypeError("HTTP cookie wire value must be an object")
        keys = set(value)
        if not _REQUIRED_KEYS <= keys or not keys <= _REQUIRED_KEYS | _OPTIONAL_KEYS:
            raise TypeError("HTTP cookie wire fields are invalid")
        name = _text(value["name"], "name", non_empty=True)
        content = _text(value["value"], "value")
        domain = _text(value["domain"], "domain", non_empty=True)
        path = _text(value["path"], "path", non_empty=True)
        if not path.startswith("/"):
            raise TypeError("HTTP cookie path is invalid")
        domain_specified = _boolean(value["domain_specified"], "domain_specified")
        domain_initial_dot = _boolean(
            value["domain_initial_dot"],
            "domain_initial_dot",
        )
        path_specified = _boolean(value["path_specified"], "path_specified")
        secure = _boolean(value["secure"], "secure")
        discard = _boolean(value["discard"], "discard")
        http_only = _boolean(value["http_only"], "http_only")
        expires = value.get("expires")
        if expires is not None and (
            isinstance(expires, bool) or not isinstance(expires, int)
        ):
            raise TypeError("HTTP cookie expires is invalid")
        if domain_initial_dot and not domain.startswith("."):
            raise TypeError("HTTP cookie domain metadata is inconsistent")
        jar.set_cookie(
            Cookie(
                version=0,
                name=name,
                value=content,
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=domain_specified,
                domain_initial_dot=domain_initial_dot,
                path=path,
                path_specified=path_specified,
                secure=secure,
                expires=expires,
                discard=discard,
                comment=None,
                comment_url=None,
                rest={"HttpOnly": None} if http_only else {},
                rfc2109=False,
            )
        )
    return jar


def _text(value: object, label: str, *, non_empty: bool = False) -> str:
    if not isinstance(value, str) or (non_empty and not value):
        raise TypeError(f"HTTP cookie {label} is invalid")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in value):
        raise TypeError(f"HTTP cookie {label} is invalid")
    return value


def _boolean(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"HTTP cookie {label} is invalid")
    return value


__all__ = ["decode_cookie_jar", "encode_cookie_jar"]
