"""Resolve publisher identities without changing provider URLs or citation text."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from state import normalized_domain


def domain_or_none(value):
    try:
        return normalized_domain(value)
    except (AttributeError, ValueError):
        return None


def url_key(url):
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        port = parts.port
    except (TypeError, ValueError):
        return None
    if (parts.scheme, port) in {("http", 80), ("https", 443)}:
        port = None
    return parts.scheme, parts.hostname, port, parts.path or "/", parts.query


def url_host(url):
    key = url_key(url)
    return domain_or_none(key[1]) if key else None


@dataclass(frozen=True)
class Lineage:
    url: str
    host: str | None
    registrant: str | None
    first_publisher: str | None
    original: str | None
    explicit_own: bool

    @classmethod
    def read(cls, url, header):
        host = url_host(url)
        registrant = domain_or_none(header.get("Registrant")) or host
        first = domain_or_none(header.get("First-Published-By"))
        canonical = header.get("Canonical")
        original = canonical if url_key(canonical) and url_key(canonical) != url_key(url) else None
        return cls(url, host, registrant, first, original, header.get("Kind") == "own")

    def authority_kind(self, domain, kind):
        return "aggregator" if kind == "own" and self.registrant != domain else kind

    def origin(self, domain, pages, hops=0):
        if self.first_publisher:
            return self.first_publisher
        if self.original:
            next_page = pages.get(url_key(self.original)) if hops < 3 else None
            return next_page.origin(domain, pages, hops + 1) if next_page else url_host(self.original)
        if self.explicit_own and self.registrant != self.host:
            return domain
        return self.registrant
