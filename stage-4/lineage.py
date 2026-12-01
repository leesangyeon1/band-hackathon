"""Resolve registrants and original publishers from gathered provider text."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from evidence import split_page
from state import ApiError, normalize_domain


MAX_ORIGINALS = 3


def domain_header(value):
    if value is not None:
        try:
            return normalize_domain(value)
        except ApiError:
            pass
    return None


def url_domain(value):
    try:
        url = urlsplit(value)
        if url.scheme in ("http", "https"):
            return domain_header(url.hostname)
    except ValueError:
        pass
    return None


@dataclass(frozen=True)
class Lineage:
    host: str
    registrant: str
    original: str | None
    first: str | None
    lookalike: bool


def page_lineage(url, text, kind):
    headers, _ = split_page(text)
    parts = (line.split(": ", 1) for line in headers)
    values = {part[0]: part[1].strip() for part in parts if len(part) == 2}
    host = url_domain(url)
    registrant = domain_header(values.get("Registrant")) or host
    first = domain_header(values.get("First-Published-By"))
    original = values.get("Canonical", "")
    if first is not None or original == url or url_domain(original) is None:
        original = None
    return Lineage(host, registrant, original, first, kind == "own" and registrant != host)


def page_origin(domain, url, pages, remaining=MAX_ORIGINALS):
    page = pages.get(url)
    if page is None:
        return url_domain(url)
    if page.first is not None:
        return page.first
    if page.original is not None:
        if remaining:
            return page_origin(domain, page.original, pages, remaining - 1)
        return url_domain(page.original)
    return domain if page.lookalike else page.registrant


def wanted_originals(roots, pages, requested):
    needed = {}
    for root in roots:
        url = root
        for _ in range(MAX_ORIGINALS):
            page = pages.get(url)
            if page is None or page.original is None:
                break
            url = page.original
            if url not in pages:
                if url not in requested:
                    needed[url] = None
                break
    return list(needed.items())
