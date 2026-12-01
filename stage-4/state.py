"""State and transport validation for the single-process Dossier service."""

import asyncio
from datetime import datetime
from decimal import Decimal
import hashlib
import hmac
import re
import secrets
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from evidence import Evidence, FIELDS, Source, prose_sentences, split_page, supported_values, unknown_fields


LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+")
TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
HASH_WORKERS = asyncio.Semaphore(4)
BUILD_BUDGET = 80
HEX_DIGEST = r"^[0-9a-f]{64}$"
OpaqueId = Annotated[str, StringConstraints(min_length=1, max_length=64)]
Digest = Annotated[str, StringConstraints(pattern=HEX_DIGEST)]
Salt = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
BuildState = Literal["failed", "ready", "building"]
Provider = Literal["nimble", "tavily", "kernel", "browserbase"]
PageKind = Literal["own", "filing", "news", "aggregator"]
SourceUrl = Annotated[str, StringConstraints(min_length=1)]
AUTHORITIES = {"own": 0, "filing": 0, "news": 1, "aggregator": 2, None: 2}
PROVIDER_ORDER = {"nimble": 0, "tavily": 1, "kernel": 2, "browserbase": 3}


class ApiError(Exception):
    def __init__(self, status, code, message):
        self.status = status
        self.code = code
        self.message = message


def malformed(message):
    return ApiError(400, "malformed_request", message)


def invalid(message):
    return ApiError(422, "validation_failed", message)


def unauthenticated():
    return ApiError(401, "unauthenticated", "Valid credentials or a bearer token are required.")


def string(body, key):
    if key not in body:
        raise invalid(f"{key} is required.")
    if not isinstance(body[key], str):
        raise malformed(f"{key} must be a string.")
    try:
        body[key].encode("utf-8")
    except UnicodeEncodeError:
        raise invalid(f"{key} must contain valid Unicode.") from None
    return body[key]


def timestamp(value):
    if not TIMESTAMP.fullmatch(value):
        raise ValueError("Invalid RFC 3339 date and offset")
    return datetime.fromisoformat(value.upper())


def clock_time(body):
    now = string(body, "now")
    try:
        return now, timestamp(now)
    except ValueError:
        raise invalid("now must be an RFC 3339 timestamp with an explicit offset.") from None


def normalize_domain(raw):
    domain = raw.strip().lower().removesuffix(".").removeprefix("www.")
    if not valid_host(domain):
        raise invalid("domain must be a valid host name.")
    return domain


def valid_host(domain):
    parts = domain.split(".")
    return len(domain) <= 253 and len(parts) >= 2 and all(map(LABEL.fullmatch, parts))


def new_id(prefix):
    return f"{prefix}_{secrets.token_hex(16)}"


def digest(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def hash_password(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt),
                          n=2**15, r=8, p=1, maxmem=64 * 1024**2, dklen=32).hex()


async def password_digest(password, salt):
    async with HASH_WORKERS:
        return await asyncio.to_thread(hash_password, password, salt)


async def prepare_user(user_id, email, display_name, password):
    salt = secrets.token_hex(16)
    return User(id=user_id, email=email, display_name=display_name, salt=salt,
                password_hash=await password_digest(password, salt))


def check_credentials(user, candidate):
    return user is not None and hmac.compare_digest(user.password_hash, candidate)


class Data(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)


class User(Data):
    id: OpaqueId
    email: str
    display_name: str
    salt: Salt
    password_hash: Digest


class Citation(Data):
    url: SourceUrl
    excerpt: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    provider: Provider


def page_metadata(text):
    header, _ = split_page(text)
    lines = (line.split(": ", 1) for line in header)
    values = {entry[0]: entry[1].strip() for entry in lines if len(entry) == 2}
    kind = values.get("Kind")
    if kind not in ("own", "filing", "news", "aggregator"):
        kind = None
    published_at = values.get("Published")
    if published_at is not None:
        try:
            timestamp(published_at)
        except ValueError:
            published_at = None
    return kind, published_at


class ServedPage(Data):
    url: SourceUrl
    provider: Provider
    operation: Literal["search", "extract"]
    title: str | None
    text: str
    kind: PageKind | None
    published_at: str | None
    requested_url: SourceUrl | None = Field(default=None, exclude_if=lambda url: url is None)

    @model_validator(mode="after")
    def metadata_matches_text(self):
        if page_metadata(self.text) != (self.kind, self.published_at):
            raise ValueError("Page metadata does not match the served header")
        return self

    def source(self):
        return Source(self.url, self.text, self.provider, self.title, self.operation, self.requested_url)


class ResearchClaim(Data):
    field: Literal["legal_name", "hq_city", "ceo", "founded_year", "headcount_range", "funding_total"]
    value: str | int
    url: SourceUrl
    excerpt: str
    provider: Literal["nimble"]
    title: str | None

    def source(self):
        return Source(self.url, self.excerpt, self.provider, self.title)


class BuildEvidence(Data):
    pages: list[ServedPage]
    research_claims: list[ResearchClaim]

    @classmethod
    def capture(cls, evidence):
        pages = []
        for source in sorted(evidence.pages, key=source_order):
            kind, published_at = page_metadata(source.text)
            pages.append(ServedPage(
                url=source.url, provider=source.provider, operation=source.operation,
                title=source.title, text=source.text, kind=kind, published_at=published_at,
                requested_url=source.requested_url,
            ))
        claims = [
            ResearchClaim(field=field, value=value, url=source.url, excerpt=source.text,
                          provider=source.provider, title=source.title)
            for field, value, source in sorted(
                evidence.claims, key=lambda claim: (claim[0], *source_order(claim[2]))
            )
        ]
        return cls(pages=pages, research_claims=claims)

    def verify_fields(self, domain, fields):
        evidence = Evidence(domain)
        for page in self.pages:
            evidence.add_page(page.source())
        for claim in self.research_claims:
            if not evidence.add_claim(claim.field, claim.value, claim.source()):
                raise ValueError("Unsupported research claim")
        if evidence.fields() != {name: field.model_dump(exclude={"candidates"}) for name, field in fields.items()}:
            raise ValueError("Dossier fields do not match the saved build evidence")

    def validate_claims(self, domain):
        for claim in self.research_claims:
            supported = supported_values(domain, claim.excerpt).get(claim.field)
            if supported != claim.value:
                raise ValueError("Unsupported research claim")


def source_order(source):
    return source.url, source.provider, source.operation, source.text, source.title or "", source.requested_url or ""


class Candidate(Citation):
    value: str | int
    kind: PageKind | None
    published_at: str | None
    retrieved_at: str
    selected: bool = False


class DossierField(Data):
    value: str | int | None
    status: Literal["unknown", "known", "contested"]
    citations: list[Citation]
    # Absence is the Stage 1 wire shape and is migrated on import.
    candidates: list[Candidate] | None = None


def publication_order(value):
    if value is None:
        return True, 0, Decimal(0)
    instant = timestamp(value)
    offset = int(instant.utcoffset().total_seconds())
    seconds = instant.toordinal() * 86400 + instant.hour * 3600 + instant.minute * 60 + instant.second - offset
    fraction = re.search(r"\.([0-9]+)", value)
    subsecond = Decimal("0." + fraction[1]).copy_negate() if fraction else Decimal(0)
    return False, -seconds, subsecond


def candidate_order(candidate):
    return (AUTHORITIES[candidate.kind], *publication_order(candidate.published_at), candidate.url,
            PROVIDER_ORDER[candidate.provider], candidate.value, candidate.excerpt)


def rank_field(entries):
    ordered = {}
    for candidate in sorted(entries, key=candidate_order):
        ordered.setdefault((candidate.url, candidate.value), candidate)
    candidates = [
        candidate.model_copy(update={"selected": index == 0})
        for index, candidate in enumerate(ordered.values())
    ]
    if not candidates:
        return DossierField(value=None, status="unknown", citations=[], candidates=[])
    chosen = candidates[0].value
    citations = [Citation(url=c.url, provider=c.provider, excerpt=c.excerpt)
                 for c in candidates if c.value == chosen]
    status = "known" if len(citations) == len(candidates) else "contested"
    return DossierField(value=chosen, status=status, citations=citations, candidates=candidates)


def inferred_kind(domain, url):
    try:
        host = urlsplit(url).hostname
        if host and normalize_domain(host) == domain:
            return "own"
    except (ApiError, ValueError):
        pass
    return "aggregator"


def rank_evidence(domain, evidence, researched_at, *, imported=False):
    entries = {field: [] for field in FIELDS}
    for page in evidence.pages:
        kind = page.kind
        if kind is None and not imported:
            kind = inferred_kind(domain, page.url)
        for excerpt in prose_sentences(page.text):
            for field, value in supported_values(domain, excerpt).items():
                entries[field].append(Candidate(
                    value=value, url=page.url, excerpt=excerpt, provider=page.provider,
                    kind=kind, published_at=page.published_at, retrieved_at=researched_at,
                ))
    if imported:
        page_values = {
            field: {(candidate.url, candidate.value) for candidate in candidates}
            for field, candidates in entries.items()
        }
        for claim in evidence.research_claims:
            if (claim.url, claim.value) in page_values[claim.field]:
                continue
            entries[claim.field].append(Candidate(
                value=claim.value, url=claim.url, excerpt=" ".join(claim.excerpt.split()),
                provider=claim.provider, kind=None, published_at=None, retrieved_at=researched_at,
            ))
    return {field: rank_field(items) for field, items in entries.items()}


def migrate_legacy(dossier):
    if dossier.evidence is not None:
        return rank_evidence(dossier.domain, dossier.evidence, dossier.researched_at, imported=True)
    return {
        name: rank_field(
            Candidate(value=field.value, url=citation.url, excerpt=citation.excerpt,
                      provider=citation.provider, kind=None, published_at=None,
                      retrieved_at=dossier.researched_at)
            for citation in field.citations
        )
        for name, field in dossier.fields.items()
    }


class DossierProjection(Data):
    state: Literal["ready", "failed"] = "failed"
    researched_at: str | None = None
    spent_units: Annotated[int, Field(ge=0)] = 0
    fields: dict[str, DossierField] = Field(
        default_factory=lambda: {
            name: DossierField.model_validate({**value, "candidates": []})
            for name, value in unknown_fields().items()
        }
    )
    # Legacy dossiers carry no last-ready evidence record.
    evidence: BuildEvidence | None = Field(default=None, exclude_if=lambda evidence: evidence is None)


class ImportedBaseline(DossierProjection):
    origin: Literal["stage1", "stage2_latest_only"]


class CompletedBuild(Data):
    order: Annotated[int, Field(ge=1)]
    started_at: str
    outcome: Literal["ready", "failed"]
    spent_units: Annotated[int, Field(ge=0, le=BUILD_BUDGET)]
    evidence: BuildEvidence | None
    commit_order: Annotated[int, Field(ge=1)] | None = Field(
        default=None, exclude_if=lambda order: order is None,
    )
    stage4: bool = Field(default=False, exclude_if=lambda native: not native)
    batch_id: OpaqueId | None = Field(default=None, exclude_if=lambda id_: id_ is None)

    @model_validator(mode="after")
    def valid_completion(self):
        timestamp(self.started_at)
        if (self.outcome == "ready") != (self.evidence is not None):
            raise ValueError("Only ready builds have gathered evidence")
        if (self.stage4 and self.commit_order is None) or (self.batch_id is not None and not self.stage4):
            raise ValueError("Invalid native build provenance")
        return self


class BuildHistory(Data):
    baseline: ImportedBaseline | None = None
    builds: list[CompletedBuild] = Field(default_factory=list)


class Dossier(DossierProjection):
    dossier_id: OpaqueId
    domain: str
    # Absence in an incoming snapshot identifies a pre-journal dossier.
    build_history: BuildHistory | None = None

    def summary(self, state=None):
        return {"dossier_id": self.dossier_id, "domain": self.domain, "state": state or self.state}


class ReceiptBody(Data):
    dossier_id: OpaqueId
    domain: str
    state: BuildState


class BatchDossier(Data):
    domain: str
    state: BuildState


class BatchView(Data):
    batch_id: OpaqueId
    state: Literal["running", "done"]
    budget_units: Annotated[int, Field(ge=1, le=100000)]
    spent_units: Annotated[int, Field(ge=0)]
    dossiers: Annotated[list[BatchDossier], Field(min_length=1, max_length=50)]


class Batch(Data):
    batch_id: OpaqueId
    user_id: OpaqueId
    domains: Annotated[list[str], Field(min_length=1, max_length=50)]
    budget_units: Annotated[int, Field(ge=1, le=100000)]
    spent_units: Annotated[int, Field(ge=0)] = 0


class ActiveBuild(Data):
    started_at: str
    batch_id: OpaqueId | None = None
    spent_units: Annotated[int, Field(ge=0)] = 0
    reserved_units: Annotated[int, Field(ge=0)] = 0


class Receipt(Data):
    user_id: OpaqueId
    path: str
    key: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    body: dict[str, str | int | list[str]]
    response: ReceiptBody | BatchView

    def scope(self):
        return self.user_id, self.path, self.key


class Store(Data):
    users: dict[str, User] = Field(default_factory=dict)
    tokens: dict[Digest, OpaqueId] = Field(default_factory=dict)
    dossiers: dict[str, Dossier] = Field(default_factory=dict)
    receipts: list[Receipt] = Field(default_factory=list)
    batches: dict[str, Batch] = Field(default_factory=dict)

    @model_validator(mode="after")
    def valid_relationships(self):
        user_ids = {user.id for user in self.users.values()}
        if len(user_ids) != len(self.users) or any(email != user.email for email, user in self.users.items()):
            raise ValueError("Invalid user identities")
        if not set(self.tokens.values()) <= user_ids:
            raise ValueError("Token without user")
        if len({d.dossier_id for d in self.dossiers.values()}) != len(self.dossiers):
            raise ValueError("Duplicate dossier identity")
        if len({receipt.scope() for receipt in self.receipts}) != len(self.receipts):
            raise ValueError("Duplicate request receipt")
        for receipt in self.receipts:
            response = receipt.response
            if isinstance(response, BatchView):
                batch = self.batches.get(response.batch_id)
                if (batch is None or receipt.path != "/batches" or receipt.user_id != batch.user_id
                        or response.budget_units != batch.budget_units
                        or response.spent_units != 0
                        or [item.domain for item in response.dossiers] != batch.domains):
                    raise ValueError("Invalid batch receipt")
                continue
            dossier = self.dossiers.get(response.domain)
            if receipt.user_id not in user_ids or dossier is None or dossier.dossier_id != response.dossier_id:
                raise ValueError("Invalid request receipt")
        for domain, dossier in self.dossiers.items():
            if dossier.domain != domain or not valid_host(domain):
                raise ValueError("Invalid dossier domain")
            if dossier.build_history is not None:
                validate_build_history(dossier)
                continue
            stage1 = validate_projection(domain, dossier)
            fields = migrate_legacy(dossier) if stage1 else dossier.fields
            baseline = ImportedBaseline(
                origin="stage1" if stage1 else "stage2_latest_only",
                state=dossier.state, researched_at=dossier.researched_at, spent_units=dossier.spent_units,
                fields=fields, evidence=dossier.evidence,
            )
            self.dossiers[domain] = dossier.model_copy(update={
                "fields": fields, "build_history": BuildHistory(baseline=baseline),
            })
        totals = dict.fromkeys(self.batches, 0)
        for domain, dossier in self.dossiers.items():
            for record in dossier.build_history.builds:
                if record.batch_id is None:
                    continue
                batch = self.batches.get(record.batch_id)
                if batch is None or domain not in batch.domains or record.order != 1:
                    raise ValueError("Invalid batch build")
                totals[record.batch_id] += record.spent_units
        for batch_id, batch in self.batches.items():
            if (batch_id != batch.batch_id or batch.user_id not in user_ids
                    or len(set(batch.domains)) != len(batch.domains)
                    or not set(batch.domains) <= self.dossiers.keys()
                    or not totals[batch_id] == batch.spent_units <= batch.budget_units):
                raise ValueError("Invalid batch state")
        return self


def validate_build_history(dossier):
    history = dossier.build_history
    baseline = history.baseline
    if baseline is not None and validate_projection(dossier.domain, baseline):
        raise ValueError("Build baseline must use Stage 2 candidates")
    previous = baseline if baseline is not None else DossierProjection()
    spent = previous.spent_units
    outcome = previous.state
    last_ready = None
    last_commit = 0
    for order, build in enumerate(history.builds, start=1):
        if build.order != order:
            raise ValueError("Build records must be in consecutive order")
        if build.commit_order is None:
            if last_commit:
                raise ValueError("Predecessor builds precede native Stage 3 builds")
        elif build.commit_order <= last_commit:
            raise ValueError("Stage 3 commit order must increase within each dossier")
        else:
            last_commit = build.commit_order
        spent += build.spent_units
        outcome = build.outcome
        if build.evidence is not None:
            build.evidence.validate_claims(dossier.domain)
            last_ready = build
    fields, evidence, researched_at = previous.fields, previous.evidence, previous.researched_at
    if last_ready is not None:
        evidence, researched_at = last_ready.evidence, last_ready.started_at
        fields = rank_evidence(dossier.domain, evidence, researched_at)
    if (dossier.state != outcome or dossier.spent_units != spent or dossier.researched_at != researched_at
            or dossier.evidence != evidence or dossier.fields != fields):
        raise ValueError("Dossier projection does not match the build history")


def validate_projection(domain, projection):
    if projection.researched_at is not None:
        timestamp(projection.researched_at)
    elif projection.state == "ready":
        raise ValueError("Ready dossier lacks a research time")
    validate_fields(domain, projection)
    stage1 = all(field.candidates is None for field in projection.fields.values())
    evidence = projection.evidence
    if evidence is not None:
        if projection.researched_at is None:
            raise ValueError("Build evidence lacks a research time")
        if stage1:
            evidence.verify_fields(domain, projection.fields)
        else:
            evidence.validate_claims(domain)
            stage1_baseline = isinstance(projection, ImportedBaseline) and projection.origin == "stage1"
            variants = (True,) if stage1_baseline else (False, True)
            if not any(
                projection.fields == rank_evidence(domain, evidence, projection.researched_at, imported=imported)
                for imported in variants
            ):
                raise ValueError("Candidate list does not match the saved evidence")
    elif any(
        candidate.kind is not None or candidate.published_at is not None
        for field in projection.fields.values() for candidate in field.candidates or []
    ):
        raise ValueError("Legacy citations lack recorded page metadata")
    return stage1


def validate_fields(domain, projection):
    if set(projection.fields) != set(FIELDS):
        raise ValueError("Incomplete dossier fields")
    if len({field.candidates is None for field in projection.fields.values()}) != 1:
        raise ValueError("Incomplete candidate state")
    for name, field in projection.fields.items():
        if field.candidates is not None:
            for candidate in field.candidates:
                supported = supported_values(domain, candidate.excerpt).get(name)
                if supported != candidate.value or candidate.retrieved_at != projection.researched_at:
                    raise ValueError("Invalid candidate evidence or retrieval time")
            if rank_field(field.candidates) != field:
                raise ValueError("Invalid candidate order or projection")
            continue
        if field.status == "contested":
            raise ValueError("Contested field without candidates")
        if field.status == "unknown":
            if field.value is not None or field.citations:
                raise ValueError("Invalid unknown field")
            continue
        if projection.researched_at is None or field.value is None or not field.citations:
            raise ValueError("Missing evidence")
        if any(supported_values(domain, citation.excerpt).get(name) != field.value
               for citation in field.citations):
            raise ValueError("Unsupported citation")


class Snapshot(Data):
    track: Literal["dossier"]
    format_version: Annotated[int, Field(ge=1, le=1)]
    stage: Literal[3, 4] | None = None
    state: Store

    @model_validator(mode="before")
    @classmethod
    def complete_state(cls, data):
        if isinstance(data, dict) and isinstance(state := data.get("state"), dict):
            if {"users", "tokens", "dossiers", "receipts"} <= state.keys():
                dossiers = state["dossiers"]
                if isinstance(dossiers, dict) and all(
                    isinstance(dossier, dict)
                    and (Dossier.model_fields.keys() - {"evidence", "build_history"}) <= dossier.keys()
                    for dossier in dossiers.values()
                ):
                    return data
        raise ValueError("Missing snapshot state")

    @model_validator(mode="after")
    def valid_native_order(self):
        native = sorted(
            build.commit_order
            for dossier in self.state.dossiers.values()
            for build in dossier.build_history.builds
            if build.commit_order is not None
        )
        if native and (self.stage not in (3, 4) or native != list(range(1, len(native) + 1))):
            raise ValueError("Invalid global commit order")
        if self.stage != 4 and (
            self.state.batches or any(build.stage4 for dossier in self.state.dossiers.values()
                                      for build in dossier.build_history.builds)
        ):
            raise ValueError("Stage 4 state requires its snapshot version")
        return self
