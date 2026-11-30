"""Normalize page ownership and resolve bounded chains of original material."""

from dataclasses import dataclass
from urllib.parse import urlsplit


def normalized_domain(value):
    from state import normalize_domain

    if not isinstance(value, str):
        return None
    try:
        return normalize_domain(value)
    except ValueError:
        return None


def url_host(url):
    try:
        parts = urlsplit(url)
        return normalized_domain(parts.hostname) if parts.scheme in ("http", "https") else None
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class Lineage:
    registrant: str
    first: str | None
    original: str | None
    lookalike: bool


def page_lineage(url, headers):
    host = url_host(url)
    registrant = normalized_domain(headers.get("Registrant")) or host
    first = normalized_domain(headers.get("First-Published-By"))
    canonical = headers.get("Canonical")
    original = canonical if not first and canonical != url and url_host(canonical) else None
    lookalike = headers.get("Kind") == "own" and registrant != host
    return Lineage(registrant, first, original, lookalike)


def page_origin(company, url, pages, remaining=3):
    lineage = pages.get(url)
    if lineage is None:
        return url_host(url)
    if lineage.first:
        return lineage.first
    if lineage.original:
        if remaining:
            return page_origin(company, lineage.original, pages, remaining - 1)
        return url_host(lineage.original)
    return company if lineage.lookalike else lineage.registrant
