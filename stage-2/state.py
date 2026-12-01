"""State that survives a snapshot, separate from active tasks and the test clock."""

from datetime import UTC, datetime
from hashlib import scrypt
from hmac import compare_digest
from secrets import token_bytes
from typing import Annotated, Literal
import re

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, model_validator

from support import FIELDS, HEADCOUNTS


LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
EMAIL = re.compile(r"[^\s@]+@[^\s@]+")
RFC3339 = re.compile(
    r"(?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2})[Tt]"
    r"(?P<time>[0-9]{2}:[0-9]{2}:[0-9]{2})"
    r"(?P<fraction>\.[0-9]+)?(?P<offset>[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
IDENTIFIER = Annotated[str, StringConstraints(min_length=1, max_length=64)]
TOKEN = re.compile(r"[A-Za-z0-9_-]+")
PASSWORD_HASH = re.compile(r"[0-9a-f]{32}:[0-9a-f]{64}")
COUNTS = {name for _, name in HEADCOUNTS} | {"10001+"}


def unknown_fields():
    return {
        name: {"value": None, "status": "unknown", "citations": [], "candidates": []}
        for name in FIELDS
    }


def valid_hostname(domain):
    labels = domain.split(".")
    return len(domain) <= 253 and len(labels) >= 2 and all(LABEL.fullmatch(label) for label in labels)


def normalized_domain(value):
    domain = value.strip().lower().removesuffix(".").removeprefix("www.")
    if not valid_hostname(domain):
        raise ValueError("Domain must be a host name.")
    return domain


def instant(value):
    match = RFC3339.fullmatch(value)
    if not match:
        raise ValueError("Use an RFC 3339 timestamp with an offset.")
    date, time, fraction, offset = match.groups()
    canonical = f"{date}T{time}"
    offset = "+00:00" if offset.upper() == "Z" else offset
    stamp = datetime.fromisoformat(canonical + offset)
    fraction = fraction or ""
    return (stamp, fraction[1:].rstrip("0")), canonical + fraction + offset


class Clock:
    def __init__(self):
        self.fixed = None

    def now(self):
        return self.fixed or datetime.now(UTC).isoformat()

    def advance(self, timestamp):
        target, display = instant(timestamp)
        current, _ = instant(self.now())
        if target < current:
            raise ValueError("Clock cannot move backwards.")
        self.fixed = display


def hash_password(password, salt=None):
    salt = salt if salt is not None else token_bytes(16)
    digest = scrypt(password.encode("utf-8", "surrogatepass"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"{salt.hex()}:{digest.hex()}"


def verify_password(password, stored):
    salt = bytes.fromhex(stored.split(":")[0])
    return compare_digest(hash_password(password, salt), stored)


class SnapshotModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", revalidate_instances="never")


class User(SnapshotModel):
    id: IDENTIFIER
    email: str
    password_hash: str
    display_name: str

    @model_validator(mode="after")
    def credentials_are_valid(self):
        if not EMAIL.fullmatch(self.email) or not PASSWORD_HASH.fullmatch(self.password_hash):
            raise ValueError("Invalid stored user credentials.")
        if not 1 <= len(self.display_name) <= 100:
            raise ValueError("Invalid stored display name.")
        return self


class Citation(SnapshotModel):
    url: Annotated[str, StringConstraints(min_length=1)]
    excerpt: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    provider: Literal["nimble", "tavily", "kernel", "browserbase"]


class Candidate(Citation):
    value: str | int
    kind: Literal["own", "filing", "news", "aggregator"] | None
    published_at: str | None
    retrieved_at: str
    selected: bool

    @model_validator(mode="after")
    def check_dates(self):
        instant(self.retrieved_at)
        if self.published_at is not None:
            instant(self.published_at)
        return self


class ResearchCall(SnapshotModel):
    operation: Literal["search", "extract", "research"]
    provider: Literal["nimble", "tavily"]
    input: str
    depth: Literal["lite", "fast", "deep"] | None = None
    status: Literal["pending", "answered", "no_page", "refused", "unanswered", "unavailable", "run_started"]
    units: Annotated[int, Field(ge=0, le=80)] = 0
    http_status: int | None = None
    response: JsonValue = None
    attempts: list[int | None] = Field(default_factory=list)


class DossierField(SnapshotModel):
    value: str | int | None
    status: Literal["known", "contested", "unknown"]
    citations: list[Citation]
    candidates: list[Candidate] | None = None

    @model_validator(mode="after")
    def consistent_answer(self):
        if self.value is None:
            if self.status != "unknown" or self.citations or self.candidates:
                raise ValueError("Invalid unknown field.")
        elif self.status == "unknown" or not self.citations:
            raise ValueError("Known field requires evidence.")
        if self.candidates is None and self.status == "contested":
            raise ValueError("Contested field requires candidates.")
        if self.candidates is not None and self.value is not None:
            selected = [item for item in self.candidates if item.selected]
            distinct = {item.value for item in self.candidates}
            state = "contested" if len(distinct) > 1 else "known"
            if len(selected) != 1 or selected[0] != self.candidates[0] or selected[0].value != self.value or state != self.status:
                raise ValueError("Candidate selection is inconsistent.")
        return self


class BuildRecord(SnapshotModel):
    time: str
    outcome: Literal["ready", "failed"]
    spent_units: Annotated[int, Field(ge=0, le=80)]
    calls: list[ResearchCall]
    fields: dict[str, DossierField] | None

    @model_validator(mode="after")
    def consistent_build(self):
        instant(self.time)
        if any(call.status == "pending" for call in self.calls):
            raise ValueError("A completed build contains a pending call.")
        if sum(call.units for call in self.calls) != self.spent_units:
            raise ValueError("Build cost does not match its calls.")
        if self.outcome == "failed":
            if self.fields is not None:
                raise ValueError("Failed build contains fields.")
            return self
        if self.fields is None or set(self.fields) != set(FIELDS):
            raise ValueError("Ready build requires all fields.")
        for name, field in self.fields.items():
            if field.value is None:
                continue
            expected = int if name in ("founded_year", "funding_total") else str
            if type(field.value) is not expected:
                raise ValueError("Invalid field value type.")
            if name == "headcount_range" and field.value not in COUNTS:
                raise ValueError("Invalid staff range.")
            if name == "founded_year" and not 1800 <= field.value <= 2099:
                raise ValueError("Invalid founding year.")
            if name == "funding_total" and field.value < 0:
                raise ValueError("Invalid funding total.")
        return self


class Dossier(SnapshotModel):
    id: IDENTIFIER
    domain: str
    builds: list[BuildRecord] = Field(default_factory=list)

    def summary(self, active=None):
        state = "building" if active else self.builds[-1].outcome if self.builds else "failed"
        return {"dossier_id": self.id, "domain": self.domain, "state": state}

    def current(self, active=None, *, detail):
        ready = next((build for build in reversed(self.builds) if build.outcome == "ready"), None)
        response = self.summary(active)
        response["researched_at"] = ready.time if ready else None
        response["spent_units"] = sum(build.spent_units for build in self.builds) + (active.spent if active else 0)
        if detail:
            response["fields"] = (
                {name: field.model_dump() for name, field in ready.fields.items()}
                if ready else unknown_fields()
            )
        else:
            response["legal_name"] = ready.fields["legal_name"].value if ready else None
        return response


class WriteResponse(SnapshotModel):
    dossier_id: IDENTIFIER
    domain: str
    state: Literal["building", "ready", "failed"]


class Replay(SnapshotModel):
    body: dict[str, str]
    response: WriteResponse


class Snapshot(SnapshotModel):
    users: dict[str, User]
    tokens: dict[str, IDENTIFIER]
    dossiers: dict[str, Dossier]
    replays: dict[str, dict[str, dict[str, Replay]]]

    @classmethod
    def empty(cls, users=None):
        return cls(users=users or {}, tokens={}, dossiers={}, replays={})

    @model_validator(mode="after")
    def check_references(self):
        user_ids = {user.id for user in self.users.values()}
        if len(user_ids) != len(self.users) or any(email != user.email for email, user in self.users.items()):
            raise ValueError("Invalid user index.")
        if any(not TOKEN.fullmatch(token) or user_id not in user_ids for token, user_id in self.tokens.items()):
            raise ValueError("Invalid session reference.")
        if len({dossier.id for dossier in self.dossiers.values()}) != len(self.dossiers):
            raise ValueError("Duplicate dossier identifier.")
        if any(domain != dossier.domain or not valid_hostname(domain) for domain, dossier in self.dossiers.items()):
            raise ValueError("Invalid dossier index.")
        for user_id, paths in self.replays.items():
            if user_id not in user_ids:
                raise ValueError("Invalid replay owner.")
            for path, replays in paths.items():
                if path != "/dossiers" and not (path.startswith("/dossiers/") and path.endswith("/refresh")):
                    raise ValueError("Invalid replay path.")
                for key, replay in replays.items():
                    dossier = self.dossiers.get(replay.response.domain)
                    if not 1 <= len(key) <= 255 or not dossier or replay.response.dossier_id != dossier.id:
                        raise ValueError("Invalid replay reference.")
                    if path == "/dossiers":
                        if set(replay.body) != {"domain"} or normalized_domain(replay.body["domain"]) != dossier.domain:
                            raise ValueError("Invalid create replay body.")
                    elif replay.body or replay.response.state != "building":
                        raise ValueError("Invalid refresh replay.")
        return self


class Export(SnapshotModel):
    model_config = ConfigDict(extra="ignore")

    track: Literal["dossier"]
    format_version: Literal[1]
    state: Snapshot
