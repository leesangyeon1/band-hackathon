"""Stage 1 state and its process-independent snapshot format."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import re
import secrets


FIELD_NAMES = (
    "legal_name",
    "hq_city",
    "ceo",
    "founded_year",
    "headcount_range",
    "funding_total",
)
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


def unknown_fields():
    return {
        name: {"value": None, "status": "unknown", "citations": []}
        for name in FIELD_NAMES
    }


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
    fields: dict = field(default_factory=unknown_fields)
    build: Build | None = None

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

    def export(self):
        return {
            "track": "dossier",
            "format_version": 1,
            "state": {
                "users": [vars(user).copy() for user in self.users.values()],
                "tokens": self.tokens.copy(),
                "dossiers": [dossier.view(settled=True) for dossier in self.dossiers.values()],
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
            dossier = dossier_from_export(item)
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
        return state


def require(condition):
    if not condition:
        raise ValueError("Invalid state snapshot.")


def valid_id(value):
    return isinstance(value, str) and 1 <= len(value) <= 64


def dossier_from_export(item):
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
    require(isinstance(fields, dict) and set(fields) == set(FIELD_NAMES))
    for name, value in fields.items():
        validate_field(name, value)
        require(researched_at is not None or value["value"] is None)
    return Dossier(dossier_id, domain, state, researched_at, spent_units, fields)


def validate_field(name, record):
    require(isinstance(record, dict) and {"status", "value", "citations"} <= set(record))
    status, value, citations = record["status"], record["value"], record["citations"]
    require(isinstance(citations, list))
    if value is None:
        require(status == "unknown" and not citations)
        return

    require(status == "known" and citations)
    if name == "founded_year":
        require(type(value) is int and 1800 <= value <= 2099)
    elif name == "funding_total":
        require(type(value) is int and value >= 0)
    else:
        require(isinstance(value, str) and value and value == value.strip())
        require(name != "headcount_range" or value in HEADCOUNT_RANGES)

    for citation in citations:
        require(isinstance(citation, dict) and citation.get("provider") in ("nimble", "tavily"))
        url, excerpt = citation.get("url"), citation.get("excerpt")
        require(isinstance(url, str) and url and isinstance(excerpt, str) and 1 <= len(excerpt) <= 500)
