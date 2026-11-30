"""Dossier build history and effective page versions."""

from collections import defaultdict

from candidates import (OUTPUT_FIELDS, PROVIDER_ORDER, candidate_member, check_date, effective_date,
                        empty_fields, investor_dates, member_origins, select_fields, stage3_projection)
from evidence import EXECUTIVE_TITLES, supports
from lineage import url_host


def _instant(text):
    from state import Instant

    if not isinstance(text, str):
        raise ValueError("Expected a build time.")
    return Instant.parse(text)


def _identity(field, candidate):
    return (field, candidate.get("title"), candidate["value"],
            candidate["url"], candidate["provider"])


def _member_dates(record):
    return {candidate["title"]: (candidate["value"], candidate["true_from"])
            for candidate in record["candidates"] if candidate["selected"]}


def _correction(field, old, new):
    if field == "investors":
        previous, current = set(old["value"] or ()), set(new["value"] or ())
        baseline = old["true_from"]
        dates = investor_dates(new["candidates"])
        return (baseline is not None and previous < current
                and all(name in dates and dates[name] <= baseline for name in current - previous))
    if field != "executives":
        return (old["true_from"] is not None and new["true_from"] is not None
                and new["true_from"] <= old["true_from"])
    previous, current = _member_dates(old), _member_dates(new)
    for title in previous.keys() | current.keys():
        earlier, later = previous.get(title), current.get(title)
        if earlier is None or later is None:
            return False
        if earlier[0] != later[0] and (
            earlier[1] is None or later[1] is None or later[1] > earlier[1]
        ):
            return False
    return True


def _projection(fields):
    return {field: {key: record[key] for key in (
        "value", "true_from", "citations", "origins", "corroborated", "corroborated_since",
    )}
            for field, record in fields.items()}


def _corroborated_at(members):
    firsts = [since for _, since in members.values()]
    return max(firsts)[1] if firsts and all(firsts) else None


def _past_corroboration(field, builds, record):
    wanted = member_origins(field, record)
    if not wanted:
        return None
    standing = {}
    previous = set()
    for index, build in enumerate(builds):
        row = build["fields"][field]
        current = set(member_origins(field, row)) & wanted.keys()
        for member in current - previous:
            standing[member] = set(), None
        previous = current
        for candidate in row["candidates"]:
            member = candidate_member(field, candidate)
            if member not in standing or not (origin := candidate.get("origin")):
                continue
            origins, since = standing[member]
            origins.add(origin)
            if since is None and len(origins) >= 2:
                standing[member] = origins, (index, build["time"])
    return _corroborated_at(standing) if standing.keys() == wanted.keys() else None


class Timeline:
    def __init__(self):
        self._builds = []
        self._first_seen = {}
        self._standing = {field: {} for field in OUTPUT_FIELDS}
        self.latest = empty_fields()
        self.history = {field: [] for field in OUTPUT_FIELDS}
        self._has_ready = False

    def commit(self, when, units, fields, pages=None):
        """Append a completed build and return its new feed entries."""
        if fields is None:
            self._builds.append({"time": when, "spent_units": units, "fields": None, "pages": {}})
            return []

        candidates = defaultdict(list)
        for field, record in fields.items():
            for candidate in record["candidates"]:
                learned = self._first_seen.setdefault(_identity(field, candidate), when)
                item = dict(candidate, learned_at=learned)
                if "origin" not in item:
                    item["origin"] = url_host(item["url"])
                candidates[field].append(item)
        current = select_fields(candidates)
        changes = []
        for field in OUTPUT_FIELDS:
            before, after = self.latest[field], current[field]
            self._corroborate(field, after, when)
            if before["value"] == after["value"]:
                after["learned_at"] = before["learned_at"]
                continue
            after["learned_at"] = when if after["value"] is not None else None
            if not self._has_ready:
                kind = "initial"
            else:
                kind = "correction" if _correction(field, before, after) else "change"
            entry = {
                "type": kind, "value": after["value"], "true_from": after["true_from"],
                "learned_at": when, "citations": after["citations"],
            }
            self.history[field].append(entry)
            if kind != "initial":
                changes.append({
                    "field": field, "type": kind, "from": before["value"], "to": after["value"],
                    "true_from": after["true_from"], "learned_at": when,
                })

        self._builds.append({
            "time": when, "spent_units": units, "fields": current, "pages": dict(pages or {}),
        })
        self._has_ready = True
        self.latest = current
        return changes

    def _corroborate(self, field, record, when):
        prior = self._standing[field]
        next_members = {}
        for member, current_origins in member_origins(field, record).items():
            origins, since = prior.get(member, (set(), None))
            origins.update(current_origins)
            if since is None and len(origins) >= 2:
                since = (len(self._builds), when)
            next_members[member] = origins, since
        self._standing[field] = next_members
        record["corroborated_since"] = _corroborated_at(next_members)

    def as_of(self, at):
        newest = None
        newest_time = None
        spent = 0
        for build in self._builds:
            when = _instant(build["time"])
            if when <= at:
                spent += build["spent_units"]
                if build["fields"] is not None and (newest_time is None or when >= newest_time):
                    newest = build
                    newest_time = when
        if newest is None:
            return None
        return {"fields": newest["fields"], "researched_at": newest["time"], "spent_units": spent}

    def values(self, at, true_at):
        versions = defaultdict(list)
        ready_builds = []
        for build in self._builds:
            if build["fields"] is None or _instant(build["time"]) > at:
                continue
            ready_builds.append(build)
            by_url = defaultdict(list)
            for field, record in build["fields"].items():
                for candidate in record["candidates"]:
                    by_url[candidate["url"]].append((field, candidate))
            for url, start in build["pages"].items():
                if start is None:
                    versions[url].clear()
                else:
                    past = versions[url]
                    while past and past[-1][0] >= start:
                        past.pop()
                    past.append((start, by_url[url]))
        if not ready_builds:
            return None

        candidates = defaultdict(list)
        for versions_of_url in versions.values():
            for start, entries in reversed(versions_of_url):
                if start <= true_at:
                    for field, candidate in entries:
                        candidates[field].append(candidate)
                    break
        fields = select_fields(candidates)
        for field, record in fields.items():
            record["corroborated_since"] = _past_corroboration(field, ready_builds, record)
        return _projection(fields)

    def export(self):
        return {"builds": self._builds}

    @classmethod
    def from_export(cls, data, domain=None, *, source_stage=4):
        if not isinstance(data, dict) or not isinstance(data.get("builds"), list):
            raise ValueError("Invalid dossier timeline.")
        timeline = cls()
        for record in data["builds"]:
            try:
                when, units, fields, pages = (record[key] for key in ("time", "spent_units", "fields", "pages"))
                _instant(when)
                if type(units) is not int or units < 0 or not isinstance(pages, dict):
                    raise ValueError("Invalid build.")
                for url, start in pages.items():
                    if not isinstance(url, str) or not url:
                        raise ValueError("Invalid page URL.")
                    if start is not None:
                        check_date(start)
                if fields is not None:
                    _validate_fields(fields, pages, when, domain, source_stage)
                elif pages:
                    raise ValueError("A failed build cannot carry page versions.")
                timeline.commit(when, units, fields, pages)
                restored = timeline._builds[-1]["fields"]
                if source_stage == 3 and restored is not None:
                    restored = stage3_projection(restored)
                if fields != restored:
                    raise ValueError("Build fields disagree with the timeline.")
            except (TypeError, AttributeError, KeyError, ValueError) as error:
                raise ValueError("Invalid dossier timeline.") from error
        return timeline

    @classmethod
    def from_legacy(cls, fields, researched_at, spent_units, *, source_stage=2):
        timeline = cls()
        if researched_at is None:
            return timeline
        candidates = defaultdict(list)
        pages = {}
        for field, record in fields.items():
            if field == "executives":
                continue
            for candidate in record["candidates"]:
                start = (effective_date(candidate.get("true_from"), candidate.get("published_at"))
                         if source_stage == 2 else candidate.get("true_from"))
                pages.setdefault(candidate["url"], start)
                candidate = dict(candidate, true_from=pages[candidate["url"]],
                                 learned_at=candidate["retrieved_at"])
                candidates[field].append(candidate)
        timeline.commit(researched_at, spent_units, select_fields(candidates), pages)
        return timeline


def _validate_fields(fields, pages, when, domain, source_stage):
    from state import validate_hostname

    required = OUTPUT_FIELDS[:-1] if source_stage == 3 else OUTPUT_FIELDS
    if not isinstance(fields, dict) or set(fields) != set(required):
        raise ValueError("Invalid build fields.")
    for field, record in fields.items():
        if not isinstance(record, dict) or not isinstance(record.get("candidates"), list):
            raise ValueError("Invalid candidate list.")
        for candidate in record["candidates"]:
            title = candidate.get("title")
            if (field == "executives") != (title in EXECUTIVE_TITLES):
                raise ValueError("Invalid candidate title.")
            url = candidate["url"]
            excerpt = candidate["excerpt"]
            if (url not in pages or candidate["true_from"] != pages[url]
                    or candidate["provider"] not in PROVIDER_ORDER
                    or not isinstance(excerpt, str) or not 1 <= len(excerpt) <= 500
                    or type(candidate["selected"]) is not bool
                    or _instant(candidate["retrieved_at"]) != _instant(when)):
                raise ValueError("Invalid candidate.")
            if candidate["published_at"] is not None:
                _instant(candidate["published_at"])
            _instant(candidate["learned_at"])
            if source_stage == 4:
                if candidate["origin"] is not None:
                    validate_hostname(candidate["origin"])
            if domain is not None and not supports(domain, title or field, excerpt, candidate["value"]):
                raise ValueError("Candidate excerpt does not support its value.")
