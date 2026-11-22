"""Index-friendly exact identities; substring search is an explicit choice."""

import re
from typing import Literal

import sqlalchemy as sa

from aichiver.db.models import ApexDomain, FullDomain
from aichiver.db.url_persistence import url_identity_predicates
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN, SIGNED_INT64_MAX
from aichiver.url_identity import url_identity

SearchMode = Literal["exact", "contains"]


def numeric_id(value: str, *, wide: bool = False) -> int | None:
    if not re.fullmatch(r"-?[0-9]+", value):
        return None
    number = int(value)
    return number if SIGNED_INT32_MIN <= number <= (SIGNED_INT64_MAX if wide else SIGNED_INT32_MAX) else None


def hostname_predicate(value: str, *, full: bool = False):
    try:
        identity = url_identity(value if "://" in value else f"https://{value}/")
    except ValueError:
        return sa.false()
    return sa.and_(
        ApexDomain.apex_hostname == identity.apex_hostname,
        FullDomain.subdomain == identity.subdomain,
    ) if full else ApexDomain.apex_hostname == identity.apex_hostname


def domain_search(model, value: str, mode: SearchMode):
    if mode == "contains":
        host = sa.func.concat_ws(".", FullDomain.subdomain, ApexDomain.apex_hostname) if model is FullDomain else ApexDomain.apex_hostname
        return host.icontains(value, autoescape=True)
    identity = numeric_id(value)
    if identity is not None:
        return model.id == identity
    return hostname_predicate(value, full=model is FullDomain)


def url_search(model, value: str, mode: SearchMode):
    if mode == "contains":
        host = sa.func.concat_ws(".", FullDomain.subdomain, ApexDomain.apex_hostname)
        return sa.func.concat(host, model.path).icontains(value, autoescape=True)
    identity = numeric_id(value)
    if identity is not None:
        return model.id == identity
    if "://" not in value:
        if any(character in value for character in "/?#"):
            return sa.false()
        return hostname_predicate(value, full=True)
    try:
        return sa.and_(*url_identity_predicates(model, url_identity(value)))
    except ValueError:
        return sa.false()
