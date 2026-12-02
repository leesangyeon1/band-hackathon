"""State that survives a snapshot, separate from active tasks and the test clock."""

from datetime import UTC, date, datetime
from hashlib import scrypt
from hmac import compare_digest
from secrets import token_bytes
from typing import Annotated, Literal
import re

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, model_validator

from support import FIELDS, HEADCOUNTS, PROFILE_FIELDS, STAGE3_FIELDS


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
ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def unknown_fields():
    return {
        name: {"value": None, "status": "unknown", "citations": [], "candidates": [], "true_from": None,
               "learned_at": None, "origins": [], "corroborated": False, "corroborated_since": None}
        for name in PROFILE_FIELDS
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


def day(value):
    if not isinstance(value, str) or not ISO_DATE.fullmatch(value):
        raise ValueError("Use a YYYY-MM-DD date.")
    return date.fromisoformat(value)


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
    title: Literal["cfo", "coo", "cto"] | None = None
    true_from: str | None = None
    learned_at: str | None = None
    origin: str | None = None

    @model_validator(mode="after")
    def check_dates(self):
        instant(self.retrieved_at)
        if self.published_at is not None:
            instant(self.published_at)
        if self.learned_at is not None:
            instant(self.learned_at)
        if self.true_from is not None:
            day(self.true_from)
        return self


class Executive(SnapshotModel):
    title: Literal["cfo", "coo", "cto"]
    name: str


SelectedValue = str | int | list[Executive] | list[str] | None


class PageVersion(SnapshotModel):
    url: str
    true_from: str | None
    candidates: dict[str, list[Candidate]]

    @model_validator(mode="after")
    def check_version(self):
        if self.true_from is not None:
            day(self.true_from)
        if not self.url or not set(self.candidates) <= set(PROFILE_FIELDS):
            raise ValueError("Invalid page version.")
        if any(candidate.url != self.url for rows in self.candidates.values() for candidate in rows):
            raise ValueError("Candidate must belong to the page version.")
        return self


class HistoryEntry(SnapshotModel):
    type: Literal["initial", "change", "correction"]
    value: SelectedValue
    true_from: str | None
    learned_at: str
    citations: list[Citation]

    @model_validator(mode="after")
    def check_entry(self):
        instant(self.learned_at)
        if self.true_from is not None:
            day(self.true_from)
        if self.value is None and (self.true_from or self.citations or self.type == "initial"):
            raise ValueError("Invalid history entry for an unknown value.")
        return self


class Change(SnapshotModel):
    seq: Annotated[int, Field(ge=1)]
    domain: str
    field: str
    type: Literal["change", "correction"]
    previous: SelectedValue = Field(alias="from")
    to: SelectedValue
    true_from: str | None
    learned_at: str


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
    reserved_units: Annotated[int, Field(ge=0, le=80)] = 0
    in_flight: bool = False


class DossierField(SnapshotModel):
    value: SelectedValue
    status: Literal["known", "contested", "unknown"]
    citations: list[Citation]
    candidates: list[Candidate] | None = None
    true_from: str | None = None
    learned_at: str | None = None
    origins: list[str] = Field(default_factory=list)
    corroborated: bool = False
    corroborated_since: str | None = None

    @model_validator(mode="after")
    def consistent_answer(self):
        if self.true_from is not None:
            day(self.true_from)
        if self.learned_at is not None:
            instant(self.learned_at)
        if self.value is None:
            if (self.status != "unknown" or self.citations or self.true_from or self.learned_at
                    or any(row.selected for row in self.candidates or ())):
                raise ValueError("Invalid unknown field.")
        elif self.status == "unknown" or not self.citations:
            raise ValueError("Known field requires evidence.")
        if self.candidates is None and self.status == "contested":
            raise ValueError("Contested field requires candidates.")
        if self.candidates is not None and self.value is not None and not isinstance(self.value, list):
            selected = [item for item in self.candidates if item.selected]
            distinct = {item.value for item in self.candidates}
            state = "contested" if len(distinct) > 1 else "known"
            if len(selected) != 1 or selected[0] != self.candidates[0] or selected[0].value != self.value or state != self.status:
                raise ValueError("Candidate selection is inconsistent.")
        return self

    def public(self):
        omit_title = {index: {"title"} for index, item in enumerate(self.candidates or []) if item.title is None}
        return self.model_dump(exclude={"candidates": omit_title})


class BuildRecord(SnapshotModel):
    time: str
    outcome: Literal["ready", "failed"]
    spent_units: Annotated[int, Field(ge=0, le=80)]
    calls: list[ResearchCall]
    fields: dict[str, DossierField] | None
    versions: list[PageVersion] | None = None
    projected: bool = False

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
        allowed = [set(FIELDS)] if self.versions is None else [set(STAGE3_FIELDS), set(PROFILE_FIELDS)]
        if self.fields is None or set(self.fields) not in allowed:
            raise ValueError("Ready build requires all fields.")
        for name, field in self.fields.items():
            candidate_type = int if name in ("founded_year", "funding_total") else str
            if any(type(candidate.value) is not candidate_type or (candidate.title is not None) != (name == "executives")
                   for candidate in field.candidates or ()):
                raise ValueError("Invalid candidate field or value type.")
            if field.value is None:
                if name != "investors" and field.candidates:
                    raise ValueError("Unknown field has candidates.")
                continue
            expected = list if name in ("executives", "investors") else int if name in ("founded_year", "funding_total") else str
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
    legacy_builds: list[BuildRecord] = Field(default_factory=list)
    history: dict[str, list[HistoryEntry]] = Field(default_factory=lambda: {name: [] for name in PROFILE_FIELDS})
    standing_start: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def check_standing_start(self):
        if self.standing_start and (
            self.standing_start >= len(self.builds) or self.builds[self.standing_start].outcome != "ready"
        ):
            raise ValueError("Standing origins must start at a ready build.")
        return self

    def latest_ready(self):
        return next((build for build in reversed(self.builds) if build.outcome == "ready"), None)

    def summary(self, active=None):
        last = self.builds[-1] if self.builds else None
        if (last is None or last.projected) and self.legacy_builds:
            last = self.legacy_builds[-1]
        state = "building" if active else last.outcome if last else "failed"
        return {"dossier_id": self.id, "domain": self.domain, "state": state}

    def current(self, active=None, *, detail):
        ready = self.latest_ready()
        response = self.summary(active)
        response["researched_at"] = ready.time if ready else None
        response["spent_units"] = sum(build.spent_units for build in (*self.legacy_builds, *self.builds)) + (active.spent if active else 0)
        if detail:
            response["fields"] = (
                {name: ready.fields[name].public() for name in PROFILE_FIELDS}
                if ready else unknown_fields()
            )
        else:
            response["legal_name"] = ready.fields["legal_name"].value if ready else None
        return response


class WriteResponse(SnapshotModel):
    dossier_id: IDENTIFIER
    domain: str
    state: Literal["building", "ready", "failed"]


class BatchDossier(SnapshotModel):
    domain: str
    state: Literal["building", "ready", "failed"]


class BatchResponse(SnapshotModel):
    batch_id: IDENTIFIER
    state: Literal["running", "done"]
    budget_units: int
    spent_units: int
    dossiers: list[BatchDossier]


class Batch(SnapshotModel):
    id: IDENTIFIER
    owner: IDENTIFIER
    domains: list[str]
    budget_units: Annotated[int, Field(ge=1, le=100000)]
    spent_units: Annotated[int, Field(ge=0)] = 0
    exhausted: bool = False


class PendingBuild(SnapshotModel):
    time: str
    batch_id: IDENTIFIER | None = None
    calls: list[ResearchCall] = Field(default_factory=list)

    @property
    def spent(self):
        return sum(call.units for call in self.calls)

    @property
    def budgeted(self):
        return sum(max(call.reserved_units, call.units) for call in self.calls)


class Replay(SnapshotModel):
    body: dict[str, JsonValue]
    response: WriteResponse | BatchResponse


class Snapshot(SnapshotModel):
    users: dict[str, User]
    tokens: dict[str, IDENTIFIER]
    dossiers: dict[str, Dossier]
    replays: dict[str, dict[str, dict[str, Replay]]]
    schema_stage: Literal[3, 4] | None = None
    changes: list[Change] = Field(default_factory=list)
    batches: dict[str, Batch] = Field(default_factory=dict)
    pending: dict[str, PendingBuild] = Field(default_factory=dict)

    @classmethod
    def empty(cls, users=None):
        return cls(users=users or {}, tokens={}, dossiers={}, replays={}, schema_stage=4)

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
        if any(change.seq != index or change.domain not in self.dossiers or change.field not in PROFILE_FIELDS
               for index, change in enumerate(self.changes, 1)):
            raise ValueError("Invalid change feed.")
        for bid, batch in self.batches.items():
            if batch.id != bid or batch.owner not in user_ids or not 1 <= len(batch.domains) <= 50:
                raise ValueError("Invalid batch.")
            if len(set(batch.domains)) != len(batch.domains) or any(domain not in self.dossiers for domain in batch.domains):
                raise ValueError("Invalid batch dossiers.")
            reservations = sum(job.budgeted for job in self.pending.values() if job.batch_id == bid)
            if batch.spent_units + reservations > batch.budget_units:
                raise ValueError("Batch budget exceeded.")
        for domain, job in self.pending.items():
            instant(job.time)
            if domain not in self.dossiers or job.budgeted > 80 or (
                job.batch_id is not None and (job.batch_id not in self.batches or domain not in self.batches[job.batch_id].domains)
            ):
                raise ValueError("Invalid pending build.")
        for user_id, paths in self.replays.items():
            if user_id not in user_ids:
                raise ValueError("Invalid replay owner.")
            for path, replays in paths.items():
                if path not in ("/dossiers", "/batches") and not (path.startswith("/dossiers/") and path.endswith("/refresh")):
                    raise ValueError("Invalid replay path.")
                for key, replay in replays.items():
                    if not 1 <= len(key) <= 255:
                        raise ValueError("Invalid replay key.")
                    if isinstance(replay.response, BatchResponse):
                        batch = self.batches.get(replay.response.batch_id)
                        if path != "/batches" or not batch or batch.owner != user_id or set(replay.body) != {"domains", "budget_units"}:
                            raise ValueError("Invalid batch replay.")
                        body_domains = replay.body["domains"]
                        if (not isinstance(body_domains, list) or any(not isinstance(item, str) for item in body_domains)
                                or [normalized_domain(item) for item in body_domains] != batch.domains
                                or type(replay.body["budget_units"]) is not int or replay.body["budget_units"] != batch.budget_units
                                or [item.domain for item in replay.response.dossiers] != batch.domains):
                            raise ValueError("Invalid batch replay body.")
                        continue
                    if path == "/batches":
                        raise ValueError("Invalid batch replay response.")
                    dossier = self.dossiers.get(replay.response.domain)
                    if not 1 <= len(key) <= 255 or not dossier or replay.response.dossier_id != dossier.id:
                        raise ValueError("Invalid replay reference.")
                    if path == "/dossiers":
                        if (set(replay.body) != {"domain"} or not isinstance(replay.body["domain"], str)
                                or normalized_domain(replay.body["domain"]) != dossier.domain):
                            raise ValueError("Invalid create replay body.")
                    elif replay.body or replay.response.state != "building":
                        raise ValueError("Invalid refresh replay.")
        return self


class Export(SnapshotModel):
    model_config = ConfigDict(extra="ignore")

    track: Literal["dossier"]
    format_version: Literal[1]
    state: Snapshot
