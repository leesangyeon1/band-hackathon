"""Dossier state and migration of portable snapshots."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
from tempfile import NamedTemporaryFile

from candidates import OUTPUT_FIELDS, check_date, empty_fields, select_fields, select_legacy_fields, upgrade_legacy_fields
from evidence import EXECUTIVE_TITLES, FIELD_NAMES, supported_value
from ledger import Timeline

RESULT_STATES = {"ready", "failed"}
HEADCOUNT_RANGES = {
    "1-10", "11-50", "51-200", "201-500", "501-1000", "1001-5000",
    "5001-10000", "10001+",
}
DOMAIN_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+")
PASSWORD_HASH = re.compile(r"[0-9a-f]{32}:[0-9a-f]{128}")
TIMESTAMP = re.compile(
    r"(?P<seconds>[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2})"
    r"(?:\.(?P<fraction>[0-9]+))?(?P<offset>[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)


def normalize_domain(value):
    return validate_hostname(value.strip().lower().removesuffix(".").removeprefix("www."))


def validate_hostname(domain):
    labels = domain.split(".")
    if len(domain) > 253 or len(labels) < 2 or not all(map(DOMAIN_LABEL.fullmatch, labels)):
        raise ValueError("Domain must be a valid host name.")
    return domain


@dataclass(frozen=True, order=True)
class Instant:
    seconds: datetime
    fraction: str
    text: str = field(compare=False)

    @classmethod
    def parse(cls, value):
        match = TIMESTAMP.fullmatch(value)
        if match is None:
            raise ValueError("A timestamp must use RFC 3339 with an offset.")
        seconds = match["seconds"].upper()
        offset = match["offset"].upper().replace("Z", "+00:00")
        fraction = match["fraction"] or ""
        timestamp = f"{seconds}.{fraction}{offset}" if fraction else f"{seconds}{offset}"
        try:
            dt = datetime.fromisoformat(seconds + offset)
            utc_seconds = dt.astimezone(timezone.utc)
        except (ValueError, OverflowError) as error:
            raise ValueError("A timestamp must represent a valid date and time.") from error
        return cls(utc_seconds, fraction.rstrip("0"), timestamp)


def hash_password(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8", "surrogatepass"), salt=salt, n=16384, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def password_matches(password, encoded):
    salt, expected = encoded.split(":")
    digest = hashlib.scrypt(
        password.encode("utf-8", "surrogatepass"), salt=bytes.fromhex(salt), n=16384, r=8, p=1,
    )
    return hmac.compare_digest(digest, bytes.fromhex(expected))


@dataclass
class User:
    id: str
    email: str
    display_name: str
    password_hash: str


@dataclass
class Build:
    started_at: str
    spent_units: int = 0


@dataclass
class Dossier:
    dossier_id: str
    domain: str
    state: str = "failed"
    researched_at: str | None = None
    spent_units: int = 0
    timeline: Timeline = field(default_factory=Timeline)
    build: Build | None = None

    @property
    def fields(self):
        return self.timeline.latest or empty_fields()

    def finish(self, build, fields, pages):
        changes = self.timeline.commit(build.started_at, build.spent_units, fields, pages)
        self.build = None
        self.spent_units += build.spent_units
        self.state = "failed" if fields is None else "ready"
        if fields is not None:
            self.researched_at = build.started_at
        return changes

    @property
    def current_spend(self):
        return self.spent_units + (self.build.spent_units if self.build is not None else 0)

    def view(self, *, settled=False):
        build = None if settled else self.build
        return {
            "dossier_id": self.dossier_id,
            "domain": self.domain,
            "state": "building" if build is not None else self.state,
            "researched_at": self.researched_at,
            "spent_units": self.spent_units if settled else self.current_spend,
            "fields": self.fields,
        }

    def build_response(self):
        return {
            "dossier_id": self.dossier_id,
            "domain": self.domain,
            "state": "building" if self.build is not None else self.state,
        }


@dataclass
class State:
    users: dict[str, User] = field(default_factory=dict)
    tokens: dict[str, str] = field(default_factory=dict)
    dossiers: dict[str, Dossier] = field(default_factory=dict)
    replays: dict[tuple[str, str, str], tuple[dict, dict]] = field(default_factory=dict)
    changes: list[dict] = field(default_factory=list)

    def record_changes(self, domain, entries):
        seq = self.changes[-1]["seq"] if self.changes else 0
        for entry in entries:
            seq += 1
            self.changes.append({"seq": seq, "domain": domain, **entry})

    def export(self):
        return {
            "track": "dossier",
            "format_version": 1,
            "state": {
                "stage": 3,
                "users": [vars(user).copy() for user in self.users.values()],
                "tokens": self.tokens.copy(),
                "dossiers": [
                    {**dossier.view(settled=True), "timeline": dossier.timeline.export()}
                    for dossier in self.dossiers.values()
                ],
                "changes": self.changes.copy(),
                "replays": [
                    {"user_id": user_id, "path": path, "key": key, "body": body,
                     "response": response}
                    for (user_id, path, key), (body, response) in self.replays.items()
                ],
            },
        }

    @classmethod
    def from_export(cls, payload):
        if payload.get("track") != "dossier" or type(payload.get("format_version")) is not int:
            raise ValueError("Expected a Dossier v1 snapshot.")
        if payload["format_version"] != 1:
            raise ValueError("Expected a Dossier v1 snapshot.")
        data = payload.get("state")
        require(isinstance(data, dict))
        stage = data.get("stage", 1)
        require(type(stage) is int and stage in (1, 2, 3))
        require(all(isinstance(data.get(key), list) for key in ("users", "dossiers", "replays")))
        require(isinstance(data.get("tokens"), dict))

        state = cls()
        user_ids = set()
        for item in data["users"]:
            require(isinstance(item, dict))
            user_id, email = item.get("id"), item.get("email")
            name, password_hash = item.get("display_name"), item.get("password_hash")
            require(valid_id(user_id) and user_id not in user_ids)
            require(isinstance(email, str) and EMAIL.fullmatch(email) and email not in state.users)
            require(isinstance(name, str) and isinstance(password_hash, str))
            require(PASSWORD_HASH.fullmatch(password_hash))
            state.users[email] = User(user_id, email, name, password_hash)
            user_ids.add(user_id)

        for token, user_id in data["tokens"].items():
            require(valid_id(token) and isinstance(user_id, str) and user_id in user_ids)
            state.tokens[token] = user_id

        dossier_ids = set()
        for item in data["dossiers"]:
            dossier = dossier_from_export(item, stage)
            require(dossier.domain not in state.dossiers and dossier.dossier_id not in dossier_ids)
            state.dossiers[dossier.domain] = dossier
            dossier_ids.add(dossier.dossier_id)

        for item in data["replays"]:
            require(isinstance(item, dict))
            user_id, path, key = item.get("user_id"), item.get("path"), item.get("key")
            body, response = item.get("body"), item.get("response")
            require(isinstance(user_id, str) and user_id in user_ids)
            require(isinstance(path, str) and path.startswith("/"))
            require(isinstance(key, str) and 1 <= len(key) <= 255)
            require(isinstance(body, dict) and (not body or isinstance(body.get("domain"), str)))
            require(set(body) <= {"domain"})
            require(isinstance(response, dict))
            domain = response.get("domain")
            require(isinstance(domain, str) and domain in state.dossiers)
            require(response.get("dossier_id") == state.dossiers[domain].dossier_id)
            require(response.get("state") in ("ready", "failed", "building"))
            scope = user_id, path, key
            require(scope not in state.replays)
            state.replays[scope] = (body, response)
        if stage == 3:
            changes = data.get("changes")
            require(isinstance(changes, list))
            previous = 0
            for entry in changes:
                previous = validate_change(entry, previous, state.dossiers)
            state.changes = changes
        return state


def require(condition):
    if not condition:
        raise ValueError("Invalid state snapshot.")


def valid_id(value):
    return isinstance(value, str) and 1 <= len(value) <= 64


def dossier_from_export(item, stage):
    require(isinstance(item, dict))
    dossier_id, domain = item.get("dossier_id"), item.get("domain")
    state, researched_at = item.get("state"), item.get("researched_at")
    spent_units, fields = item.get("spent_units"), item.get("fields")
    require(valid_id(dossier_id) and isinstance(domain, str))
    validate_hostname(domain)
    require(isinstance(state, str) and state in RESULT_STATES)
    require("researched_at" in item and (researched_at is None or isinstance(researched_at, str)))
    if researched_at is not None:
        Instant.parse(researched_at)
    require(state != "ready" or researched_at is not None)
    require(type(spent_units) is int and spent_units >= 0)
    require(isinstance(fields, dict) and set(fields) == set(OUTPUT_FIELDS if stage == 3 else FIELD_NAMES))
    for name, record in fields.items():
        if stage == 1:
            validate_legacy_field(name, record)
        else:
            validate_field(domain, name, record, researched_at, temporal=stage == 3)
        require(researched_at is not None or record["value"] is None)
    if stage == 1:
        fields = upgrade_legacy_fields(fields, researched_at, domain)
    if stage == 3:
        require("timeline" in item)
        timeline = Timeline.from_export(item["timeline"], domain=domain)
        require((timeline.latest or empty_fields()) == fields)
    else:
        timeline = Timeline.from_legacy(fields, researched_at, spent_units, source_stage=stage)
    return Dossier(dossier_id, domain, state, researched_at, spent_units, timeline)


def validate_legacy_field(name, record):
    require(isinstance(record, dict) and {"status", "value", "citations"} <= set(record))
    require("candidates" not in record)
    status, value, citations = record["status"], record["value"], record["citations"]
    require(isinstance(citations, list))
    if value is None:
        require(status == "unknown" and not citations)
        return

    require(status == "known" and citations)
    validate_value(name, value)
    for citation in citations:
        validate_citation(citation, ("nimble", "tavily"))


def validate_value(name, value):
    if name == "executives":
        require(isinstance(value, list) and value)
        titles = []
        for member in value:
            require(isinstance(member, dict) and set(member) == {"name", "title"})
            require(member["title"] in EXECUTIVE_TITLES)
            validate_value(member["title"], member["name"])
            titles.append(member["title"])
        require(titles == [title for title in EXECUTIVE_TITLES if title in titles])
    elif name == "founded_year":
        require(type(value) is int and 1800 <= value <= 2099)
    elif name == "funding_total":
        require(type(value) is int and value >= 0)
    else:
        require(isinstance(value, str) and value and value == value.strip())
        require(name != "headcount_range" or value in HEADCOUNT_RANGES)


def validate_citation(citation, providers):
    require(isinstance(citation, dict) and citation.get("provider") in providers)
    url, excerpt = citation.get("url"), citation.get("excerpt")
    require(isinstance(url, str) and url and isinstance(excerpt, str) and 1 <= len(excerpt) <= 500)


def validate_field(domain, name, record, researched_at, *, temporal):
    require(isinstance(record, dict) and {"status", "value", "citations", "candidates"} <= set(record))
    if record["value"] is not None:
        validate_value(name, record["value"])
    candidates = record["candidates"]
    require(isinstance(candidates, list))
    pairs = set()
    researched = Instant.parse(researched_at) if researched_at is not None else None
    for candidate in candidates:
        validate_citation(candidate, ("nimble", "tavily", "kernel", "browserbase"))
        require({"value", "kind", "published_at", "retrieved_at", "selected"} <= set(candidate))
        value = candidate["value"]
        source_field = candidate.get("title") if name == "executives" else name
        require(name != "executives" or source_field in EXECUTIVE_TITLES)
        validate_value(source_field, value)
        require(supported_value(domain, source_field, candidate["excerpt"]) == value)
        require(candidate["kind"] in (None, "own", "filing", "news", "aggregator"))
        published_at = candidate["published_at"]
        require(published_at is None or isinstance(published_at, str))
        if published_at is not None:
            Instant.parse(published_at)
        retrieved_at = candidate["retrieved_at"]
        require(isinstance(retrieved_at, str) and researched is not None)
        require(Instant.parse(retrieved_at) == researched)
        if temporal:
            validate_times(candidate)
        require(type(candidate["selected"]) is bool)
        pair = source_field, candidate["url"], value
        require(pair not in pairs)
        pairs.add(pair)

    if temporal:
        validate_times(record, unknown=record["value"] is None)
        expected = select_fields({name: candidates})[name]
        require(expected == {**record, "learned_at": expected["learned_at"]})
    else:
        require(select_legacy_fields({name: candidates})[name] == record)


def validate_times(record, *, unknown=False):
    require({"true_from", "learned_at"} <= set(record))
    if unknown:
        require(record["true_from"] is None and record["learned_at"] is None)
        return
    if record["true_from"] is not None:
        check_date(record["true_from"])
    require(isinstance(record["learned_at"], str))
    Instant.parse(record["learned_at"])


def validate_change(entry, previous, dossiers):
    require(isinstance(entry, dict))
    require({"seq", "domain", "field", "type", "from", "to", "true_from", "learned_at"} <= set(entry))
    seq, domain, name = entry["seq"], entry["domain"], entry["field"]
    require(type(seq) is int and seq > previous)
    require(isinstance(domain, str) and domain in dossiers and name in OUTPUT_FIELDS)
    require(entry["type"] in ("change", "correction") and entry["from"] != entry["to"])
    require(entry["to"] is not None or entry["true_from"] is None)
    for key in ("from", "to"):
        if entry[key] is not None:
            validate_value(name, entry[key])
    if entry["true_from"] is not None:
        check_date(entry["true_from"])
    require(isinstance(entry["learned_at"], str))
    Instant.parse(entry["learned_at"])
    return seq


class DurableState:
    """Store the portable snapshot and private runtime state in one atomic record."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

    def load(self):
        try:
            with self.path.open(encoding="utf-8") as file:
                saved = json.load(file)
        except FileNotFoundError:
            return State(), None, False
        state = State.from_export(saved["snapshot"])
        clock = Instant.parse(saved["clock"]) if saved["clock"] is not None else None
        for domain, build in saved["active"].items():
            state.dossiers[domain].finish(Build(**build), None, {})
        return state, clock, bool(saved["active"])

    def save(self, state, clock):
        snapshot = {
            "snapshot": state.export(),
            "clock": clock.text if clock is not None else None,
            "active": {
                item.domain: vars(item.build) for item in state.dossiers.values() if item.build is not None
            },
        }
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False) as temp:
            try:
                json.dump(snapshot, temp, ensure_ascii=True, separators=(",", ":"))
                temp.flush()
                os.fsync(temp.fileno())
                os.replace(temp.name, self.path)
                directory = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            finally:
                Path(temp.name).unlink(missing_ok=True)
