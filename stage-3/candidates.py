"""Collect, date, and rank scalar facts and executive candidates."""

from collections import defaultdict
from datetime import date
import re
from urllib.parse import urlsplit

from evidence import EXECUTIVE_TITLES, FIELD_NAMES, _is_header, page_evidence, supported_value

AUTHORITY = {"own": 3, "filing": 3, "news": 2, "aggregator": 1, None: 1}
PROVIDER_ORDER = {"nimble": 0, "tavily": 1, "kernel": 2, "browserbase": 3}
OUTPUT_FIELDS = (*FIELD_NAMES, "executives")


def empty_fields():
    return {
        field: {"value": None, "status": "unknown", "citations": [], "candidates": [],
                "true_from": None, "learned_at": None}
        for field in OUTPUT_FIELDS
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
            value = value.strip()
            if name == "Effective":
                try:
                    value = check_date(value)
                except ValueError:
                    continue
            headers.setdefault(name, value)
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


def check_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Expected a date in YYYY-MM-DD format.")
    return date.fromisoformat(value).isoformat()


def effective_date(effective, published_at):
    try:
        return check_date(effective)
    except ValueError:
        published = _instant(published_at)
        return published.seconds.date().isoformat() if published else None


def page_metadata(domain, url, text):
    header = _header(text)
    published = _instant(header.get("Published"))
    return {"kind": _kind(domain, url, header),
            "published_at": published.text if published else None,
            "true_from": effective_date(header.get("Effective"), header.get("Published"))}


def page_candidates(domain, url, text, provider, retrieved_at, metadata=None):
    """Yield one candidate per distinct value supported on a rendered page."""
    if metadata is None:
        metadata = page_metadata(domain, url, text)
    seen = set()
    for field, value, excerpt in page_evidence(domain, text):
        identity = field, value
        if identity in seen:
            continue
        seen.add(identity)
        candidate = {
            "value": value,
            "url": url,
            "excerpt": excerpt,
            "provider": provider,
            **metadata,
            "retrieved_at": retrieved_at,
            "learned_at": retrieved_at,
            "selected": False,
        }
        if field in EXECUTIVE_TITLES:
            yield "executives", dict(candidate, title=field)
        else:
            yield field, candidate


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


def _selection(entries):
    ranked = _rank(entries)
    if not ranked:
        return None
    first = ranked[0]
    value = first["value"]
    return {
        "value": value,
        "status": "contested" if any(c["value"] != value for c in ranked) else "known",
        "true_from": first.get("true_from"),
        "learned_at": first.get("retrieved_at"),
        "citations": [
            {key: c[key] for key in ("url", "excerpt", "provider")}
            for c in ranked if c["value"] == value
        ],
        "candidates": [dict(c, selected=index == 0) for index, c in enumerate(ranked)],
    }


def _executives(entries):
    by_title = defaultdict(list)
    for candidate in entries:
        by_title[candidate["title"]].append(candidate)
    selected = [(title, _selection(by_title[title])) for title in EXECUTIVE_TITLES if by_title[title]]
    if not selected:
        return None
    dates = [member["true_from"] for _, member in selected]
    return {
        "value": [{"title": title, "name": member["value"]} for title, member in selected],
        "status": "contested" if any(v["status"] == "contested" for _, v in selected) else "known",
        "true_from": max(dates) if all(dates) else None,
        "learned_at": selected[0][1]["learned_at"],
        "citations": [citation for _, v in selected for citation in v["citations"]],
        "candidates": [candidate for _, v in selected for candidate in v["candidates"]],
    }


def select_fields(candidates):
    fields = empty_fields()
    for field in FIELD_NAMES:
        if result := _selection(candidates.get(field, ())):
            fields[field] = result
    if result := _executives(candidates.get("executives", ())):
        fields["executives"] = result
    return fields


def select_legacy_fields(candidates):
    return {name: {key: record[key] for key in ("value", "status", "citations", "candidates")}
            for name, record in select_fields(candidates).items() if name in FIELD_NAMES}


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
    return select_legacy_fields(candidates)
