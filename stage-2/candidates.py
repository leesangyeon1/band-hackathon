"""Page-backed candidates, ranking, and reconstruction from stored Stage 1 evidence."""

from datetime import UTC, datetime
import re
from urllib.parse import urlsplit

from state import DossierField, instant, normalized_domain, unknown_fields
from support import FIELDS, Support, prose, sentences, squeeze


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


def page_metadata(domain, url, text, *, legacy, recorded):
    lines = text.splitlines()
    remainder = prose(text)
    header = lines[:len(lines) - len(remainder)]
    values = {}
    for line in header:
        key, _, value = line.partition(":")
        values.setdefault(key, value.strip())

    kind = values.get("Kind")
    published = valid_publication(values.get("Published"))
    if legacy:
        if kind not in AUTHORITY:
            kind = None
        kind = kind or recorded.get("kind")
        published = published or valid_publication(recorded.get("published_at") or recorded.get("published_date"))
        return (kind if isinstance(kind, str) and kind in AUTHORITY else None), published

    if kind not in AUTHORITY or kind is None:
        try:
            own = normalized_domain(urlsplit(url).hostname or "") == domain
        except ValueError:
            own = False
        kind = "own" if own else "aggregator"
    return kind, published


def rank(candidates):
    ordered = sorted(
        candidates,
        key=lambda row: (row["url"], PROVIDER_ORDER[row["provider"]], row["value"]),
    )

    def authority_and_time(row):
        published = row["published_at"]
        return AUTHORITY[row["kind"]], published is not None, instant(published)[0] if published else NO_PUBLICATION

    return sorted(ordered, key=authority_and_time, reverse=True)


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
        self.by_field = {field: {} for field in FIELDS}

    def add(self, field, value, url, excerpt, provider, kind, published_at):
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
            "selected": False,
        }
        previous = by_value.get(key)
        by_value[key] = rank((previous, candidate))[0] if previous is not None else candidate

    def page(self, url, text, provider, *, legacy=False, recorded=None):
        if not isinstance(url, str) or not url or not isinstance(text, str) or not text:
            return
        kind, published = page_metadata(self.domain, url, text, legacy=legacy, recorded=recorded or {})
        for line in prose(text):
            for sentence in sentences(line):
                excerpt = squeeze(sentence)
                for field, value in self.support.statements(excerpt).items():
                    self.add(field, value, url, excerpt, provider, kind, published)

    def claim(self, field, value, url, text, provider):
        if field not in self.by_field or not isinstance(url, str) or not url or not isinstance(text, str):
            return
        excerpt = squeeze(text)
        supported = self.support.statements(excerpt).get(field)
        if supported is not None and type(value) is type(supported) and value == supported:
            self.add(field, value, url, excerpt, provider, None, None)

    def missing(self):
        return [field for field, values in self.by_field.items() if not values]

    def fields(self):
        fields = unknown_fields()
        for field, candidates in self.by_field.items():
            if not candidates:
                continue
            ordered = rank(candidates.values())
            selected = ordered[0]["value"]
            distinct = {row["value"] for row in ordered}
            fields[field] = {
                "value": selected,
                "status": "contested" if len(distinct) > 1 else "known",
                "citations": [
                    {key: row[key] for key in ("url", "excerpt", "provider")}
                    for row in ordered if row["value"] == selected
                ],
                "candidates": [{**row, "selected": index == 0} for index, row in enumerate(ordered)],
            }
        return fields


def migrate_snapshot(snapshot):
    """Recover every legacy candidate from provider payloads, with no network access."""
    for dossier in snapshot.dossiers.values():
        for build in dossier.builds:
            if build.fields is None:
                continue
            if all(field.candidates is not None for field in build.fields.values()):
                for field in build.fields.values():
                    rows = [item.model_dump() for item in field.candidates]
                    if rows != rank(rows):
                        raise ValueError("Candidates are out of rank order.")
                    citations = [{key: row[key] for key in ("url", "excerpt", "provider")} for row in rows if row["value"] == field.value]
                    if citations != [citation.model_dump() for citation in field.citations]:
                        raise ValueError("Citations do not match selected candidate value.")
                continue
            evidence = PageEvidence(dossier.domain, build.time)
            for call in build.calls:
                payload = call.response
                if call.operation == "search":
                    for page in items(object_value(payload).get("results")):
                        if not isinstance(page, dict):
                            continue
                        recorded = object_value(page.get("metadata")) | object_value(page.get("additional_data"))
                        for body in (page.get("content"), page.get("description")):
                            evidence.page(page.get("url"), body, call.provider, legacy=True, recorded=recorded)
                elif call.operation == "extract":
                    for page in items(payload) if not isinstance(payload, dict) else items(payload.get("documents")):
                        if not isinstance(page, dict):
                            continue
                        data = object_value(page.get("data"))
                        recorded = object_value(page.get("metadata")) | object_value(page.get("extra"))
                        body = data.get("markdown") or data.get("text") or page.get("content")
                        evidence.page(page.get("url"), body, call.provider, legacy=True, recorded=recorded)
                else:
                    result = object_value(payload).get("result")
                    for field, value, url, excerpt in named_claims(result):
                        evidence.claim(field, value, url, excerpt, call.provider)

            # A legacy citation is itself provider-served text documented by the older stage.
            for name, field in build.fields.items():
                for citation in field.citations:
                    evidence.claim(name, field.value, citation.url, citation.excerpt, citation.provider)
            build.fields = {name: DossierField.model_validate(value) for name, value in evidence.fields().items()}
