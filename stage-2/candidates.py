"""Collect, deduplicate and rank Stage 2 candidates."""

from collections import defaultdict
from urllib.parse import urlsplit

from evidence import FIELD_NAMES, _is_header, page_evidence, supported_value

AUTHORITY = {"own": 3, "filing": 3, "news": 2, "aggregator": 1, None: 1}
PROVIDER_ORDER = {"nimble": 0, "tavily": 1, "kernel": 2, "browserbase": 3}


def empty_fields():
    return {
        field: {"value": None, "status": "unknown", "citations": [], "candidates": []}
        for field in FIELD_NAMES
    }


def _header(text):
    lines = text.splitlines()
    if not lines or not _is_header(lines[0]):
        return {}
    headers = {}
    for line in lines:
        if not line.strip():
            break
        if _is_header(line):
            name, _, value = line.partition(": ")
            headers.setdefault(name, value.strip())
    return headers


def _instant(timestamp):
    from state import Instant

    try:
        return Instant.parse(timestamp) if isinstance(timestamp, str) else None
    except ValueError:
        return None


def _kind(domain, url, header):
    from state import normalize_domain

    value = header.get("Kind")
    if value in ("own", "filing", "news", "aggregator"):
        return value
    try:
        host = urlsplit(url).hostname
        if host and normalize_domain(host) == domain:
            return "own"
    except ValueError:
        pass
    return "aggregator"


def page_candidates(domain, url, text, provider, retrieved_at):
    """Yield one candidate per distinct value supported on a rendered page."""
    header = _header(text)
    kind = _kind(domain, url, header)
    published = _instant(header.get("Published"))
    seen = set()
    for field, value, excerpt in page_evidence(domain, text):
        identity = field, value
        if identity in seen:
            continue
        seen.add(identity)
        yield field, {
            "value": value,
            "url": url,
            "excerpt": excerpt,
            "provider": provider,
            "kind": kind,
            "published_at": published.text if published else None,
            "retrieved_at": retrieved_at,
            "selected": False,
        }


def _rank(entries):
    by_page_and_value = {}
    for entry in entries:
        key = entry["url"], entry["value"]
        old = by_page_and_value.get(key)
        if old is None or PROVIDER_ORDER[entry["provider"]] < PROVIDER_ORDER[old["provider"]]:
            by_page_and_value[key] = entry

    ordered = sorted(by_page_and_value.values(), key=lambda entry: (
        entry["url"], PROVIDER_ORDER[entry["provider"]], entry["value"],
    ))

    def authority_and_time(entry):
        stamp = _instant(entry["published_at"])
        return AUTHORITY[entry["kind"]], stamp is not None, stamp

    return sorted(ordered, key=authority_and_time, reverse=True)


def select_fields(candidates):
    fields = empty_fields()
    for field in FIELD_NAMES:
        ranked = _rank(candidates.get(field, ()))
        if not ranked:
            continue
        selected = ranked[0]["value"]
        fields[field] = {
            "value": selected,
            "status": "contested" if any(c["value"] != selected for c in ranked) else "known",
            "citations": [
                {key: c[key] for key in ("url", "excerpt", "provider")}
                for c in ranked if c["value"] == selected
            ],
            "candidates": [dict(c, selected=index == 0) for index, c in enumerate(ranked)],
        }
    return fields


def upgrade_legacy_fields(fields, retrieved_at, domain=None):
    """Recover candidates from the served excerpts carried by the legacy export."""
    candidates = defaultdict(list)
    stored_excerpts = {}
    for field, record in fields.items():
        for citation in record["citations"]:
            candidate = {
                "value": record["value"],
                "url": citation["url"],
                "excerpt": citation["excerpt"],
                "provider": citation["provider"],
                "kind": citation.get("kind"),
                "published_at": citation.get("published_at"),
                "retrieved_at": retrieved_at,
                "selected": False,
            }
            candidates[field].append(candidate)
            identity = citation["url"], citation["excerpt"], citation["provider"]
            stored_excerpts.setdefault(identity, candidate)
    if domain:
        for candidate in stored_excerpts.values():
            for field in FIELD_NAMES:
                value = supported_value(domain, field, candidate["excerpt"])
                if value is not None:
                    candidates[field].append(dict(candidate, value=value))
    return select_fields(candidates)
