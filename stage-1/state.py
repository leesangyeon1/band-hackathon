"""State and transport validation for the single-process Dossier service."""

import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
import re
import secrets
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from evidence import FIELDS, supported_values, unknown_fields


LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+")
TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
HASH_WORKERS = asyncio.Semaphore(4)
HEX_DIGEST = r"^[0-9a-f]{64}$"
OpaqueId = Annotated[str, StringConstraints(min_length=1, max_length=64)]
Digest = Annotated[str, StringConstraints(pattern=HEX_DIGEST)]
Salt = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
BuildState = Literal["failed", "ready", "building"]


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
    url: Annotated[str, StringConstraints(min_length=1)]
    excerpt: Annotated[str, StringConstraints(min_length=1, max_length=500)]
    provider: Literal["nimble", "tavily"]


class DossierField(Data):
    value: str | int | None
    status: Literal["unknown", "known"]
    citations: list[Citation]


class Dossier(Data):
    dossier_id: OpaqueId
    domain: str
    state: Literal["ready", "failed"] = "failed"
    researched_at: str | None = None
    spent_units: Annotated[int, Field(ge=0)] = 0
    fields: dict[str, DossierField] = Field(
        default_factory=lambda: {
            name: DossierField.model_validate(value) for name, value in unknown_fields().items()
        }
    )

    def summary(self, state=None):
        return {"dossier_id": self.dossier_id, "domain": self.domain, "state": state or self.state}


class ReceiptBody(Data):
    dossier_id: OpaqueId
    domain: str
    state: BuildState


class Receipt(Data):
    user_id: OpaqueId
    path: str
    key: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    body: dict[str, str]
    response: ReceiptBody

    def scope(self):
        return self.user_id, self.path, self.key


class Store(Data):
    users: dict[str, User] = Field(default_factory=dict)
    tokens: dict[Digest, OpaqueId] = Field(default_factory=dict)
    dossiers: dict[str, Dossier] = Field(default_factory=dict)
    receipts: list[Receipt] = Field(default_factory=list)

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
            dossier = self.dossiers.get(response.domain)
            if receipt.user_id not in user_ids or dossier is None or dossier.dossier_id != response.dossier_id:
                raise ValueError("Invalid request receipt")
        for domain, dossier in self.dossiers.items():
            if dossier.domain != domain or not valid_host(domain):
                raise ValueError("Invalid dossier domain")
            if dossier.researched_at is not None:
                timestamp(dossier.researched_at)
            elif dossier.state == "ready":
                raise ValueError("Ready dossier lacks a research time")
            validate_fields(dossier)
        return self


def validate_fields(dossier):
    if set(dossier.fields) != set(FIELDS):
        raise ValueError("Incomplete dossier fields")
    for name, field in dossier.fields.items():
        if field.status == "unknown":
            if field.value is not None or field.citations:
                raise ValueError("Invalid unknown field")
            continue
        if dossier.researched_at is None or field.value is None or not field.citations:
            raise ValueError("Missing evidence")
        if any(supported_values(dossier.domain, citation.excerpt).get(name) != field.value
               for citation in field.citations):
            raise ValueError("Unsupported citation")


class Snapshot(Data):
    track: Literal["dossier"]
    format_version: Annotated[int, Field(ge=1, le=1)]
    state: Store

    @model_validator(mode="before")
    @classmethod
    def complete_state(cls, data):
        if isinstance(data, dict) and isinstance(state := data.get("state"), dict):
            if {"users", "tokens", "dossiers", "receipts"} <= state.keys():
                dossiers = state["dossiers"]
                if isinstance(dossiers, dict) and all(
                    isinstance(dossier, dict) and Dossier.model_fields.keys() <= dossier.keys()
                    for dossier in dossiers.values()
                ):
                    return data
        raise ValueError("Missing snapshot state")


class Runtime:
    """All mutations happen on the event loop with no await inside a transaction."""

    def __init__(self):
        self.clock = None
        self.replace(Store())

    def now(self):
        return self.clock or datetime.now(timezone.utc).isoformat()

    def replace(self, store):
        for job in getattr(self, "jobs", {}).values():
            job.cancel()
        self.store = store
        self.receipts = {receipt.scope(): receipt for receipt in store.receipts}
        self.jobs = {}

    def snapshot(self):
        return {"track": "dossier", "format_version": 1,
                "state": self.store.model_dump(mode="json")}

    def login_token(self, user):
        token = secrets.token_urlsafe(32)
        self.store.tokens[digest(token)] = user.id
        return {"user_id": user.id, "display_name": user.display_name, "token": token}
