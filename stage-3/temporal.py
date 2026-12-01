"""Temporal projections of the durable build records."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timezone
import re

from pydantic import Field

from evidence import FIELDS, TITLES, prose_sentences, split_page, supported_values
from state import Candidate, inferred_kind, publication_order, rank_evidence, rank_field, timestamp


PUBLIC_FIELDS = (*FIELDS, "executives")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def calendar_date(raw):
    if not DATE.fullmatch(raw):
        raise ValueError("Expected a calendar date")
    return date.fromisoformat(raw).isoformat()


def instant(raw):
    _, seconds, fraction = publication_order(raw)
    return -seconds, fraction.copy_negate()


def effective_date(text, published_at):
    header, _ = split_page(text)
    for line in header:
        if line.startswith("Effective: "):
            try:
                return calendar_date(line.removeprefix("Effective: ").strip())
            except ValueError:
                break
    if published_at is not None:
        try:
            return timestamp(published_at).astimezone(timezone.utc).date().isoformat()
        except OverflowError:
            pass
    return None


class DatedCandidate(Candidate):
    true_from: str | None
    learned_at: str | None = None
    title: str | None = Field(default=None, exclude_if=lambda title: title is None)


@dataclass(frozen=True)
class Facts:
    rows: dict
    dates: dict


@dataclass(frozen=True)
class Attempt:
    started_at: str
    time: tuple
    spent_units: int
    facts: Facts | None
    commit_order: int | None


def gather_facts(domain, fields, evidence, started_at, *, executives=False):
    rows = {field: [] for field in (*FIELDS, *TITLES)}
    dates = {}
    # Candidate excerpts use collapsed whitespace, but the durable source text is untouched.
    relevant = {
        (candidate.url, candidate.provider, candidate.published_at, candidate.excerpt)
        for field in fields.values() for candidate in field.candidates
    }
    excerpt_dates = {}
    for page in evidence.pages if evidence is not None else ():
        true_from = effective_date(page.text, page.published_at)
        dates.setdefault(page.url, true_from)
        kind = page.kind or inferred_kind(domain, page.url)
        for excerpt in prose_sentences(page.text):
            key = (page.url, page.provider, page.published_at, excerpt)
            if key in relevant:
                excerpt_dates.setdefault(key, true_from)
            if executives:
                for title, name in supported_values(domain, excerpt, TITLES).items():
                    rows[title].append(DatedCandidate(
                        title=title, value=name, url=page.url, excerpt=excerpt, provider=page.provider,
                        kind=kind, published_at=page.published_at, retrieved_at=started_at, true_from=true_from,
                    ))
    for field, projection in fields.items():
        for candidate in projection.candidates:
            key = (candidate.url, candidate.provider, candidate.published_at, candidate.excerpt)
            true_from = excerpt_dates.get(key, effective_date("", candidate.published_at))
            dates.setdefault(candidate.url, true_from)
            rows[field].append(DatedCandidate(**candidate.model_dump(), true_from=true_from))
    for title in TITLES:
        rows[title] = rank_field(rows[title]).candidates
    return Facts(rows=rows, dates=dates)


def attempt_from_build(domain, record, fields=None):
    facts = None
    if record.evidence is not None:
        if fields is None:
            fields = rank_evidence(domain, record.evidence, record.started_at)
        facts = gather_facts(
            domain, fields, record.evidence, record.started_at, executives=record.commit_order is not None,
        )
    return Attempt(record.started_at, instant(record.started_at), record.spent_units, facts, record.commit_order)


def project(rows):
    """Apply the Stage 2 rank to six fields and to each executive title independently."""
    results = {}
    for field, candidates in rows.items():
        ranked = rank_field(candidates)
        results[field] = {
            **ranked.model_dump(mode="json", exclude={"candidates"}),
            "candidates": [row.model_dump(mode="json") for row in ranked.candidates],
            "true_from": ranked.candidates[0].true_from if ranked.candidates else None,
            "learned_at": None,
        }
    roles = [results.pop(title) for title in TITLES]
    members = [
        {"title": title, "name": role["value"]}
        for title, role in zip(TITLES, roles) if role["value"] is not None
    ]
    dates = [role["true_from"] for role in roles if role["value"] is not None]
    results["executives"] = {
        "value": members or None,
        "status": ("contested" if any(role["status"] == "contested" for role in roles) else "known")
        if members else "unknown",
        "citations": [citation for role in roles for citation in role["citations"]],
        "candidates": [candidate for role in roles for candidate in role["candidates"]],
        "true_from": max(dates) if dates and all(dates) else None,
        "learned_at": None,
    }
    return results


def empty_fields():
    return project({field: [] for field in (*FIELDS, *TITLES)})


def read_ready(attempt, learned, previous):
    rows = {}
    for field, candidates in attempt.facts.rows.items():
        rows[field] = []
        for row in candidates:
            key = (field, row.value, row.url, row.provider)
            first_seen = learned.setdefault(key, attempt.started_at)
            rows[field].append(row.model_copy(update={"learned_at": first_seen}))
    fields = project(rows)
    for name, field in fields.items():
        if field["value"] is not None:
            old = previous[name]
            field["learned_at"] = old["learned_at"] if old["value"] == field["value"] else attempt.started_at
    return fields


def imported_dates(fields, started_at):
    return {
        name: {**field, "learned_at": started_at if field["value"] is not None else None}
        for name, field in fields.items()
    }


def history_entry(kind, field, learned_at):
    return {"type": kind, "value": field["value"], "true_from": field["true_from"],
            "learned_at": learned_at, "citations": field["citations"]}


def correction(old, new):
    return (
        old["value"] is not None and new["value"] is not None
        and old["true_from"] is not None and new["true_from"] is not None
        and new["true_from"] <= old["true_from"]
    )


def executive_correction(old, new):
    before = {row["title"]: row for row in old["candidates"] if row["selected"]}
    after = {row["title"]: row for row in new["candidates"] if row["selected"]}
    for title in TITLES:
        a, b = before.get(title), after.get(title)
        if a is None or b is None:
            if a is not b:
                return False
        elif a["value"] != b["value"] and not correction(a, b):
            return False
    return True


class Timeline:
    """Per-dossier build order and derived views. Predecessor records seed history once."""

    def __init__(self, dossier):
        self.attempts = []
        self.history = {field: [] for field in PUBLIC_FIELDS}
        self.learned = {}
        self.current = empty_fields()
        self.latest_ready = None
        self.last_imported_ready = None
        self.events = []
        journal = dossier.build_history
        baseline = journal.baseline
        if baseline is not None and baseline.researched_at is not None:
            started_at = baseline.researched_at
            facts = gather_facts(dossier.domain, baseline.fields, baseline.evidence, started_at)
            self.append(Attempt(started_at, instant(started_at), baseline.spent_units, facts, None))
        self.domain = dossier.domain
        for record in journal.builds:
            self.append(attempt_from_build(dossier.domain, record))
        self.seed_history()

    def seed_history(self):
        if self.last_imported_ready is None or self.latest_ready is not self.last_imported_ready:
            return
        started_at = self.last_imported_ready.started_at
        self.current = imported_dates(self.current, started_at)
        for name, field in self.current.items():
            if field["value"] is not None and not self.history[name]:
                self.history[name].append(history_entry("initial", field, started_at))

    def append(self, attempt):
        if attempt.commit_order is not None:
            self.seed_history()
        self.attempts.append(attempt)
        if attempt.facts is None:
            return []
        previous = self.current
        fields = read_ready(attempt, self.learned, previous)
        events = []
        if attempt.commit_order is None:
            self.last_imported_ready = attempt
        else:
            for name, new in fields.items():
                old = previous[name]
                if new["value"] == old["value"]:
                    continue
                if self.latest_ready is None:
                    kind = "initial"
                else:
                    corrects = executive_correction(old, new) if name == "executives" else correction(old, new)
                    kind = "correction" if corrects else "change"
                self.history[name].append(history_entry(kind, new, attempt.started_at))
                if kind != "initial":
                    events.append({
                        "domain": self.domain, "field": name, "type": kind, "from": old["value"],
                        "to": new["value"], "true_from": new["true_from"], "learned_at": attempt.started_at,
                    })
            if events:
                self.events.append((attempt.commit_order, events))
        self.current = fields
        self.latest_ready = attempt
        return events

    def as_of(self, cutoff):
        eligible = [attempt for attempt in self.attempts if attempt.time <= cutoff]
        ready = max(
            (i for i, attempt in enumerate(eligible) if attempt.facts is not None),
            key=lambda i: (eligible[i].time, i), default=None,
        )
        if ready is None:
            return None
        fields = empty_fields()
        learned = {}
        for attempt in eligible[:ready + 1]:
            if attempt.facts is not None:
                fields = read_ready(attempt, learned, fields)
                if attempt is self.last_imported_ready:
                    fields = imported_dates(fields, attempt.started_at)
        return fields, eligible[ready].started_at, sum(attempt.spent_units for attempt in eligible)

    def values(self, true_at, cutoff):
        versions = defaultdict(list)
        saw_ready = False
        for attempt in self.attempts:
            if attempt.time > cutoff or attempt.facts is None:
                continue
            saw_ready = True
            for url, start in attempt.facts.dates.items():
                if start is None:
                    versions[url].clear()
                else:
                    versions[url] = [(d, facts) for d, facts in versions[url] if d < start]
                    versions[url].append((start, attempt.facts))
        if not saw_ready:
            return None
        rows = {field: [] for field in (*FIELDS, *TITLES)}
        for url, history in versions.items():
            facts = next((facts for start, facts in reversed(history) if start <= true_at), None)
            if facts is not None:
                for field, candidates in facts.rows.items():
                    rows[field].extend(candidate for candidate in candidates if candidate.url == url)
        return {
            name: {k: field[k] for k in ("value", "true_from", "citations")}
            for name, field in project(rows).items()
        }
