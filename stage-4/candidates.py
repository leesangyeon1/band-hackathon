"""Page-backed candidates, ranking, and reconstruction from stored Stage 1 evidence."""

from datetime import UTC, datetime
import re
from urllib.parse import urlsplit

from lineage import url_host
from state import day, instant, normalized_domain, unknown_fields
from support import FIELDS, TITLES, Support, prose, sentences, squeeze


AUTHORITY = {"own": 2, "filing": 2, "news": 1, "aggregator": 0, None: 0}
PROVIDER_ORDER = {"nimble": 0, "tavily": 1, "kernel": 2, "browserbase": 3}
NO_PUBLICATION = datetime.min.replace(tzinfo=UTC), ""


def object_value(value):
    return value if isinstance(value, dict) else {}


def items(value):
    if isinstance(value, dict):
        return [value]
    return value if isinstance(value, list) else []


def valid_publication(value):
    if isinstance(value, str):
        try:
            _, display = instant(value)
            return display
        except ValueError:
            pass
    return None


def header_values(text):
    lines = text.splitlines()
    remainder = prose(text)
    header = lines[:len(lines) - len(remainder)]
    values = {}
    for line in header:
        key, _, value = line.partition(":")
        values.setdefault(key, value.strip())
    return values


def effective_date(effective, published):
    if effective is not None:
        try:
            return day(effective).isoformat()
        except ValueError:
            pass
    if published is not None:
        try:
            return instant(published)[0][0].astimezone(UTC).date().isoformat()
        except (ValueError, OverflowError):
            pass
    return None


def page_metadata(domain, url, text, *, legacy, recorded):
    values = header_values(text)

    kind = values.get("Kind")
    published = valid_publication(values.get("Published"))
    if legacy:
        if kind not in AUTHORITY:
            kind = None
        kind = kind or recorded.get("kind")
        published = published or valid_publication(recorded.get("published_at") or recorded.get("published_date"))
        return (kind if isinstance(kind, str) and kind in AUTHORITY else None), published, effective_date(values.get("Effective"), published)

    if kind not in AUTHORITY or kind is None:
        try:
            own = normalized_domain(urlsplit(url).hostname or "") == domain
        except ValueError:
            own = False
        kind = "own" if own else "aggregator"
    return kind, published, effective_date(values.get("Effective"), published)


def rank(candidates):
    ordered = sorted(
        candidates,
        key=lambda row: (
            row["url"], PROVIDER_ORDER[row["provider"]],
            row["value"].strip() if isinstance(row["value"], str) else row["value"]
        ),
    )

    def authority_and_time(row):
        published = row["published_at"]
        return AUTHORITY[row["kind"]], published is not None, instant(published)[0] if published else NO_PUBLICATION

    return sorted(ordered, key=authority_and_time, reverse=True)


def citation(row):
    return {key: row[key] for key in ("url", "excerpt", "provider")}


def candidate_member(row):
    return row.get("title"), row["value"]


def member_origins(field):
    value = field["value"]
    if value is None:
        return {}
    if isinstance(value, list):
        identities = [
            (member["title"], member["name"]) if isinstance(member, dict) else (None, member)
            for member in value
        ]
    else:
        identities = [(None, value)]
    origins = {identity: set() for identity in identities}
    for row in field.get("candidates", ()):
        member = candidate_member(row)
        if member in origins and row.get("origin"):
            origins[member].add(row["origin"])
    return origins


def current_origins(field):
    members = member_origins(field)
    return {
        "origins": sorted({origin for origins in members.values() for origin in origins}),
        "corroborated": bool(members) and all(len(origins) >= 2 for origins in members.values()),
    }


def investor_dates(rows):
    dates = {}
    for row in rows:
        if row["selected"]:
            date = row.get("true_from")
            name = row["value"]
            current = dates.setdefault(name, date)
            if date is not None and (current is None or date < current):
                dates[name] = date
    return dates


def choose_investors(rows):
    ordered = rank(rows)
    supported = {}
    authoritative = set()
    for row in ordered:
        origins = supported.setdefault(row["value"], set())
        if row.get("origin"):
            origins.add(row["origin"])
        if row["kind"] in ("own", "filing"):
            authoritative.add(row["value"])
    members = sorted(name for name, origins in supported.items() if name in authoritative or len(origins) >= 2)
    candidates = [{**row, "selected": row["value"] in members} for row in ordered]
    dates = investor_dates(candidates)
    return {
        "value": members or None,
        "status": "known" if members else "unknown",
        "candidates": candidates,
        "citations": [citation(row) for name in members for row in candidates if row["value"] == name],
        "true_from": max(dates.values()) if dates and all(dates.values()) else None,
        "learned_at": next((row["retrieved_at"] for row in candidates if row["selected"]), None),
    }


def select_profile(options):
    fields = unknown_fields()
    for field in FIELDS:
        ordered = rank(options.get(field, ()))
        if not ordered:
            continue
        first = ordered[0]
        fields[field] = {
            "value": first["value"],
            "status": "contested" if any(row["value"] != first["value"] for row in ordered) else "known",
            "citations": [citation(row) for row in ordered if row["value"] == first["value"]],
            "candidates": [{**row, "selected": index == 0} for index, row in enumerate(ordered)],
            "true_from": first["true_from"],
            "learned_at": first["retrieved_at"],
        }
    titles = [rank(options.get(title, ())) for title in TITLES]
    groups = [rows for rows in titles if rows]
    if groups:
        fields["executives"] = {
            "value": [{"title": rows[0]["title"], "name": rows[0]["value"]} for rows in groups],
            "status": "contested" if any(row["value"] != rows[0]["value"] for rows in groups for row in rows) else "known",
            "citations": [citation(row) for rows in groups for row in rows if row["value"] == rows[0]["value"]],
            "candidates": [{**row, "selected": index == 0} for rows in groups for index, row in enumerate(rows)],
            "true_from": max(rows[0]["true_from"] for rows in groups) if all(rows[0]["true_from"] for rows in groups) else None,
            "learned_at": groups[0][0]["retrieved_at"],
        }
    fields["investors"] = choose_investors(options.get("investors", ()))
    for field in fields.values():
        field.update(current_origins(field))
        field["corroborated_since"] = None
    return fields


def named_claims(payload, structured=None):
    """Yield the field, asserted value, and exact referenced text from WebRouter's result."""
    payloads = items(payload)
    outputs = [object_value(entry.get("output")) for entry in payloads if isinstance(entry, dict)]
    content = object_value(structured)
    if not content:
        content = next((item["content"] for item in outputs if isinstance(item.get("content"), dict)), {})
    content = object_value(content.get("fields")) or content

    for field, entry in content.items():
        if field not in FIELDS or not isinstance(entry, dict):
            continue
        for cited in items(entry.get("citation")) + items(entry.get("citations")):
            if isinstance(cited, dict):
                yield field, entry.get("value"), cited.get("url"), cited.get("excerpt")
        if "url" in entry:
            yield field, entry.get("value"), entry.get("url"), entry.get("excerpt")

    for output in outputs:
        for claim in items(object_value(output.get("trust")).get("claims")):
            if not isinstance(claim, dict):
                continue
            path = claim.get("path")
            field = next((part for part in re.findall(r"[a-z_]+", path) if part in FIELDS), None) if isinstance(path, str) else None
            value = content.get(field)
            if isinstance(value, dict):
                value = value.get("value")
            for cited in items(claim.get("citations")):
                if isinstance(cited, dict):
                    excerpts = cited.get("excerpts")
                    for excerpt in excerpts if isinstance(excerpts, list) and excerpts else [cited.get("excerpt")]:
                        yield field, value, cited.get("url"), excerpt


class PageEvidence:
    def __init__(self, domain, timestamp):
        self.domain = domain
        self.timestamp = timestamp
        self.support = Support(domain)
        self.by_field = {field: {} for field in (*FIELDS, *TITLES, "investors")}
        self.pages = {}

    def add(self, field, value, url, excerpt, provider, kind, published_at, true_from=None, origin=None):
        key = url, value
        by_value = self.by_field[field]
        candidate = {
            "value": value,
            "url": url,
            "excerpt": excerpt,
            "provider": provider,
            "kind": kind,
            "published_at": published_at,
            "retrieved_at": self.timestamp,
            "learned_at": self.timestamp,
            "true_from": true_from,
            "origin": origin or url_host(url),
            "selected": False,
        }
        if field in TITLES:
            candidate["title"] = field
        previous = by_value.get(key)
        by_value[key] = rank((previous, candidate))[0] if previous is not None else candidate

    def page(self, url, text, provider, *, legacy=False, recorded=None, lineage=None, origins=None):
        if not isinstance(url, str) or not url or not isinstance(text, str):
            return
        kind, published, effective = page_metadata(self.domain, url, text, legacy=legacy, recorded=recorded or {})
        origin = lineage.origin(self.domain, origins) if lineage else url_host(url)
        if lineage:
            kind = lineage.authority_kind(self.domain, kind)
        self.pages[url] = effective
        for line in prose(text):
            for sentence in sentences(line):
                excerpt = squeeze(sentence)
                for field, value in self.support.statements(excerpt).items():
                    if not legacy or field in FIELDS:
                        values = value if field == "investors" else (value,)
                        for supported in values:
                            self.add(field, supported, url, excerpt, provider, kind, published, effective, origin)

    def claim(self, field, value, url, text, provider):
        if field not in FIELDS or not isinstance(url, str) or not url or not isinstance(text, str):
            return
        excerpt = squeeze(text)
        supported = self.support.statements(excerpt).get(field)
        if supported is not None and type(value) is type(supported) and value == supported:
            self.add(field, value, url, excerpt, provider, None, None)

    def missing(self):
        return [field for field in FIELDS if not self.by_field[field]]

    def needs_leadership(self):
        return any(not self.by_field[title] for title in TITLES)

    def has_investors(self):
        return bool(choose_investors(self.by_field["investors"].values())["value"])

    def has_disagreement(self):
        return any(len({value for _, value in self.by_field[name]}) > 1 for name in FIELDS)

    def fields(self):
        return select_profile({field: list(rows.values()) for field, rows in self.by_field.items()})

    def versions(self, fields):
        versions = {url: {"url": url, "true_from": effective, "candidates": {}} for url, effective in self.pages.items()}
        for field, result in fields.items():
            for row in result["candidates"]:
                url = row["url"]
                version = versions.setdefault(url, {"url": url, "true_from": row["true_from"], "candidates": {}})
                version["candidates"].setdefault(field, []).append(row)
        return list(versions.values())


def extracted_pages(build):
    for call in build.calls:
        if call.operation != "extract" or call.status != "answered":
            continue
        payload = call.response
        for page in items(payload) if not isinstance(payload, dict) else items(payload.get("documents")):
            if not isinstance(page, dict) or not isinstance(page.get("url"), str):
                continue
            data = object_value(page.get("data"))
            body = next((value for value in (data.get("markdown"), data.get("text"), page.get("content")) if isinstance(value, str)), "")
            recorded = object_value(page.get("metadata")) | object_value(page.get("extra"))
            yield page["url"], body, call.provider, recorded


def legacy_evidence(dossier, build):
    evidence = PageEvidence(dossier.domain, build.time)
    for call in build.calls:
        payload = call.response
        if call.operation == "search":
            for page in items(object_value(payload).get("results")):
                if isinstance(page, dict):
                    recorded = object_value(page.get("metadata")) | object_value(page.get("additional_data"))
                    for body in (page.get("content"), page.get("description")):
                        evidence.page(page.get("url"), body, call.provider, legacy=True, recorded=recorded)
        elif call.operation == "research":
            result = object_value(payload).get("result")
            for field, value, url, excerpt in named_claims(result):
                evidence.claim(field, value, url, excerpt, call.provider)
    for url, body, provider, recorded in extracted_pages(build):
        evidence.page(url, body, provider, legacy=True, recorded=recorded)
    for name, field in build.fields.items():
        for note in field.citations:
            evidence.claim(name, field.value, note.url, note.excerpt, note.provider)
    return evidence
