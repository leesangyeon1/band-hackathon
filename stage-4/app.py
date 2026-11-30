"""Dossier HTTP API and browser entry points."""

from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
from threading import RLock

from flask import Flask, Response, jsonify, render_template, request
from werkzeug.exceptions import HTTPException
from werkzeug.routing import PathConverter

from candidates import check_date, empty_fields
from state import (
    MAX_BATCH_DOMAINS, MAX_BATCH_UNITS, MAX_BUILD_UNITS, Batch, Build, Dossier,
    DurableState, EMAIL, Instant, State, User, hash_password, normalize_domain, password_matches,
    valid_id,
)


BEARER = re.compile(r"Bearer +([^\s,]+)", re.IGNORECASE)
DECIMAL_DIGITS = re.compile(r"[0-9]+")
app = Flask(__name__, static_folder="assets", static_url_path="/assets")
app.json.sort_keys = False
app.config["PROVIDE_AUTOMATIC_OPTIONS"] = False
app.url_map.merge_slashes = False


class DomainPath(PathConverter):
    regex = r"(?s:.*?)"
    part_isolating = False


app.url_map.converters["domain"] = DomainPath


class APIError(Exception):
    def __init__(self, status, code, message):
        self.status = status
        self.code = code
        super().__init__(message)


def invalid(message):
    return APIError(422, "validation_failed", message)


def malformed(message):
    return APIError(400, "malformed_request", message)


def unauthenticated():
    return APIError(401, "unauthenticated", "Valid credentials are required.")


def not_found(resource="Dossier"):
    return APIError(404, "not_found", f"{resource} not found.")


@app.errorhandler(APIError)
def api_error_response(error):
    return jsonify(error={"code": error.code, "message": str(error)}), error.status


@app.errorhandler(HTTPException)
def http_error_response(error):
    codes = {400: "malformed_request", 404: "not_found", 405: "method_not_allowed"}
    response = jsonify(error={"code": codes.get(error.code, "http_error"), "message": error.name})
    response.status_code = error.code
    if error.code == 405 and error.valid_methods:
        response.headers["Allow"] = ", ".join(error.valid_methods)
    return response


@app.after_request
def json_charset(response):
    if response.mimetype == "application/json":
        response.content_type = "application/json; charset=utf-8"
    if request.endpoint == "dossier_details":
        response.vary.add("Accept")
    return response


def reject_json_constant(_value):
    raise ValueError("Invalid JSON constant")


def body_object():
    try:
        value = json.loads(request.get_data().decode("utf-8"), parse_constant=reject_json_constant)
    except (ValueError, RecursionError):
        raise malformed("Expected a JSON object.") from None
    if not isinstance(value, dict):
        raise malformed("Expected a JSON object.")
    return value


def string_field(body, name):
    if name not in body:
        raise invalid(f"{name} is required.")
    value = body[name]
    if not isinstance(value, str):
        raise malformed(f"{name} must be a string.")
    return value


def request_domain(value):
    try:
        return normalize_domain(value)
    except ValueError as error:
        raise invalid(str(error)) from None


def request_instant(body):
    value = string_field(body, "now")
    try:
        return Instant.parse(value)
    except ValueError as error:
        raise invalid(str(error)) from None


def as_of_parameter():
    value = request.args.get("as_of")
    if value is None:
        return None
    return request_instant({"now": value})


def credentials(body):
    email = string_field(body, "email")
    password = string_field(body, "password")
    if EMAIL.fullmatch(email) is None:
        raise invalid("Email must have the form local@domain.")
    return email, password


def new_id(prefix):
    return prefix + secrets.token_urlsafe(18)


class Service:
    def __init__(self):
        self.lock = RLock()
        default_path = Path.home() / ".local/state/dossier/state.json"
        self.store = DurableState(os.environ.get("DOSSIER_STATE_PATH", default_path))
        self.state, self.clock, recovered = self.store.load()
        self.observed_clock = None
        if recovered:
            self.persist()
        self.workers = ThreadPoolExecutor(max_workers=64, thread_name_prefix="dossier")

    def persist(self):
        # A wall-clock observation becomes a held instant only after restart.
        self.store.save(self.state, self.clock or self.observed_clock)

    def replace(self, state, clock):
        self.store.save(state, clock or self.observed_clock)
        self.state = state
        self.clock = clock
        if clock is not None:
            self.observed_clock = None

    def now(self, *, observe=False):
        if self.clock is not None:
            return self.clock
        instant = Instant.parse(datetime.now(timezone.utc).isoformat())
        if observe:
            self.observed_clock = instant
        return instant

    def authenticate(self):
        match = BEARER.fullmatch(request.headers.get("Authorization", ""))
        if match is None or match[1] not in self.state.tokens:
            raise unauthenticated()
        return self.state.tokens[match[1]]

    def open_session(self, user):
        token = secrets.token_urlsafe(32)
        self.state.tokens[token] = user.id
        self.persist()
        return {"user_id": user.id, "token": token, "display_name": user.display_name}

    def dispatch_build(self, dossier):
        self.workers.submit(self.run_build, self.state, dossier, dossier.build)

    def run_build(self, state, dossier, build):
        batch = state.batches.get(build.batch_id)

        def available_units():
            with self.lock:
                if state is not self.state or dossier.build is not build:
                    return 0
                return batch.available_units(state.dossiers)

        def reserve(units):
            with self.lock:
                if state is not self.state or dossier.build is not build:
                    return False
                if type(units) is not int or units <= 0:
                    raise ValueError("Invalid provider reservation.")
                if build.spent_units + build.reserved_units + units > MAX_BUILD_UNITS:
                    return False
                if batch is not None and units > batch.available_units(state.dossiers):
                    # Another worker's pending call can still be refused and return its units.
                    if units > batch.available_units(state.dossiers, include_reservations=False):
                        batch.exhausted = True
                    return False
                build.reserved_units += units
                self.persist()
                return True

        def settle(units, *, billed):
            with self.lock:
                if state is not self.state or dossier.build is not build:
                    return
                if type(units) is not int or not 0 <= units <= build.reserved_units:
                    raise ValueError("Provider debit does not match a reservation.")
                build.reserved_units -= units
                if billed:
                    build.spent_units += units
                self.persist()

        with self.lock:
            if state is not self.state or dossier.build is not build:
                return
            exhausted = batch is not None and batch.available_units(state.dossiers) == 0

        if exhausted:
            result = empty_fields(), {}
        else:
            result = None
            try:
                from research import build as research_build

                result = research_build(
                    dossier.domain, lambda units: settle(units, billed=True), build.started_at,
                    reserve=reserve, release=lambda units: settle(units, billed=False),
                    available_units=available_units if batch is not None else None,
                )
            except Exception as error:
                app.logger.error("Dossier research failed with %s", type(error).__name__)

        with self.lock:
            if state is not self.state or dossier.build is not build:
                return
            fields, pages = result if result is not None else (None, {})
            build.spent_units += build.reserved_units
            build.reserved_units = 0
            state.finish_build(dossier, build, fields, pages)
            self.persist()


service = Service()


@app.get("/health")
def health():
    return jsonify(status="ok")


def browser(screen, domain="", request_host=""):
    response = app.make_response(render_template(
        "workspace.html", screen=screen, domain=domain, request_host=request_host,
    ))
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'"
    )
    return response


@app.get("/")
def workspace():
    return browser("list")


@app.get("/signup")
def browser_signup():
    return browser("signup")


@app.get("/login")
def browser_login():
    return browser("login")


@app.get("/contested")
def contested():
    return browser("contested")


@app.post("/_test/reset")
def reset():
    body = body_object()
    instant = request_instant(body)
    users = body.get("users", [])
    if not isinstance(users, list):
        raise malformed("users must be an array.")

    identities = set()
    emails = set()
    seed_users = []
    for item in users:
        if not isinstance(item, dict):
            raise malformed("Each seeded user must be an object.")
        user_id = string_field(item, "id")
        display_name = string_field(item, "display_name")
        email, password = credentials(item)
        if not valid_id(user_id) or user_id in identities or email in emails:
            raise invalid("Seeded users must have unique IDs and emails.")
        identities.add(user_id)
        emails.add(email)
        seed_users.append((user_id, display_name, email, password))

    state = State(users={
        email: User(user_id, email, name, hash_password(password))
        for user_id, name, email, password in seed_users
    })
    with service.lock:
        service.replace(state, instant)
    return Response(status=204)


@app.post("/_test/clock")
def clock():
    instant = request_instant(body_object())
    with service.lock:
        if instant < service.now():
            raise invalid("Clock cannot move backwards.")
        service.replace(service.state, instant)
    return Response(status=204)


@app.get("/_test/export")
def export_state():
    with service.lock:
        return jsonify(service.state.export())


@app.post("/_test/import")
def import_state():
    body = body_object()
    try:
        state = State.from_export(body)
    except (KeyError, TypeError, ValueError) as error:
        raise invalid(str(error)) from None
    with service.lock:
        service.replace(state, service.clock)
    return Response(status=204)


@app.post("/auth/signup")
def signup():
    body = body_object()
    email, password = credentials(body)
    name = string_field(body, "display_name")
    if len(password) < 8:
        raise invalid("Password must contain at least 8 characters.")
    if not 1 <= len(name) <= 100:
        raise invalid("Display name must contain 1 to 100 characters.")

    password_hash = hash_password(password)
    with service.lock:
        if email in service.state.users:
            raise APIError(409, "email_taken", "Email is already registered.")
        user = User(new_id("u_"), email, name, password_hash)
        service.state.users[email] = user
        return jsonify(service.open_session(user)), 201


@app.post("/auth/login")
def login():
    email, password = credentials(body_object())
    while True:
        with service.lock:
            user = service.state.users.get(email)
            if user is None:
                raise unauthenticated()
        matches = password_matches(password, user.password_hash)
        with service.lock:
            if service.state.users.get(email) is not user:
                continue
            if not matches:
                raise unauthenticated()
            return jsonify(service.open_session(user))


def idempotency_scope(user_id):
    key = request.headers.get("Idempotency-Key", "")
    if not key.strip():
        raise APIError(400, "missing_idempotency_key", "Idempotency-Key is required.")
    if len(key) > 255:
        raise invalid("Idempotency-Key must contain at most 255 characters.")
    raw_path = request.environ.get("RAW_URI", request.path).partition("?")[0]
    return user_id, raw_path, key


def replay(scope, body, *, integer_field=None):
    prior = service.state.replays.get(scope)
    if prior is None:
        return None
    prior_body, response = prior
    if (prior_body != body
            or (integer_field is not None and type(body.get(integer_field)) is not int)):
        raise APIError(409, "idempotency_key_reuse", "This key was used with a different body.")
    return jsonify(response), 200


def batch_parameters(body):
    if "domains" not in body:
        raise invalid("domains is required.")
    raw_domains = body["domains"]
    if not isinstance(raw_domains, list):
        raise malformed("domains must be an array.")
    if not 1 <= len(raw_domains) <= MAX_BATCH_DOMAINS:
        raise invalid(f"domains must contain 1 to {MAX_BATCH_DOMAINS} entries.")
    if any(not isinstance(domain, str) for domain in raw_domains):
        raise malformed("Each domain must be a string.")
    domains = [request_domain(domain) for domain in raw_domains]
    if len(set(domains)) != len(domains):
        raise invalid("Each domain must be unique after normalization.")
    budget = body.get("budget_units")
    if type(budget) is not int or not 1 <= budget <= MAX_BATCH_UNITS:
        raise invalid(f"budget_units must be an integer from 1 to {MAX_BATCH_UNITS}.")
    return domains, budget


@app.post("/batches")
def create_batch():
    request.get_data()
    with service.lock:
        user_id = service.authenticate()
        scope = idempotency_scope(user_id)
        body = body_object()
        relevant_body = {key: body[key] for key in ("domains", "budget_units") if key in body}
        prior = replay(scope, relevant_body, integer_field="budget_units")
        if prior is not None:
            return prior

        domains, budget = batch_parameters(body)
        state = service.state
        batch = Batch(new_id("b_"), user_id, domains, budget)
        state.batches[batch.id] = batch
        new_domains = [domain for domain in domains if domain not in state.dossiers]
        jobs = []
        if new_domains:
            started_at = service.now(observe=True).text
            for domain in new_domains:
                build = Build(started_at, batch_id=batch.id)
                dossier = Dossier(new_id("d_"), domain, build=build)
                state.dossiers[domain] = dossier
                jobs.append(dossier)
        response = batch.view(state.dossiers)
        state.replays[scope] = relevant_body, response
        service.persist()
        for dossier in jobs:
            service.dispatch_build(dossier)
        return jsonify(response), 202


@app.get("/batches/<batch_id>")
def batch_details(batch_id):
    with service.lock:
        user_id = service.authenticate()
        batch = service.state.batches.get(batch_id)
        if batch is None or batch.owner != user_id:
            raise not_found("Batch")
        return jsonify(batch.view(service.state.dossiers))


@app.post("/dossiers")
def create_dossier():
    request.get_data()  # Read the body before taking the state lock.
    with service.lock:
        scope = idempotency_scope(service.authenticate())
        body = body_object()
        relevant_body = {"domain": body["domain"]} if "domain" in body else {}
        prior = replay(scope, relevant_body)
        if prior is not None:
            return prior

        domain = request_domain(string_field(body, "domain"))
        dossier = service.state.dossiers.get(domain)
        start = dossier is None
        if start:
            dossier = Dossier(new_id("d_"), domain, build=Build(service.now(observe=True).text))
            service.state.dossiers[domain] = dossier

        response = dossier.build_response()
        service.state.replays[scope] = relevant_body, response
        service.persist()
        if start:
            service.dispatch_build(dossier)
        return jsonify(response), 202 if start else 200


def find_dossier(domain):
    dossier = service.state.dossiers.get(request_domain(domain))
    if dossier is None:
        raise not_found()
    return dossier


@app.get("/dossiers/<domain:domain>/evidence")
def browser_evidence(domain):
    return browser("evidence", request_domain(domain), domain)


@app.get("/dossiers/<domain:domain>/values")
def dossier_values(domain):
    with service.lock:
        service.authenticate()
        try:
            true_at = check_date(request.args.get("true_at"))
        except ValueError:
            raise invalid("true_at must be a valid YYYY-MM-DD date.") from None
        requested_as_of = as_of_parameter()
        instant = requested_as_of or service.now()
        dossier = find_dossier(domain)
        values = dossier.timeline.values(instant, true_at)
        if values is None:
            raise not_found()
        if requested_as_of is None and service.clock is None:
            service.observed_clock = instant
            service.persist()
        return jsonify(domain=dossier.domain, true_at=true_at, as_of=instant.text, fields=values)


@app.get("/dossiers/<domain:domain>/history")
def dossier_history(domain):
    with service.lock:
        service.authenticate()
        dossier = find_dossier(domain)
        return jsonify(domain=dossier.domain, fields=dossier.timeline.history)


@app.get("/dossiers/<domain:domain>")
def dossier_details(domain):
    if any(media.lower() == "text/html" and quality > 0 for media, quality in request.accept_mimetypes):
        return browser("detail", request_domain(domain), domain)
    with service.lock:
        service.authenticate()
        instant = as_of_parameter()
        dossier = find_dossier(domain)
        if instant is None:
            return jsonify(dossier.view())
        snapshot = dossier.timeline.as_of(instant)
        if snapshot is None:
            raise not_found()
        active = dossier.build
        if active is not None and Instant.parse(active.started_at) <= instant:
            snapshot["spent_units"] += active.spent_units
        return jsonify(dossier_id=dossier.dossier_id, domain=dossier.domain, state="ready", **snapshot)


@app.post("/dossiers/<domain:domain>/refresh")
def refresh_dossier(domain):
    with service.lock:
        scope = idempotency_scope(service.authenticate())
        prior = replay(scope, {})
        if prior is not None:
            return prior

        dossier = find_dossier(domain)
        start = dossier.build is None
        if start:
            dossier.build = Build(service.now(observe=True).text)
        response = dossier.build_response()
        service.state.replays[scope] = {}, response
        service.persist()
        if start:
            service.dispatch_build(dossier)
        return jsonify(response), 202


def list_parameter(name, default, maximum=None):
    value = request.args.get(name)
    if value is None:
        return default
    if DECIMAL_DIGITS.fullmatch(value) is None:
        raise invalid(f"{name} must use decimal digits.")
    digits = value.lstrip("0") or "0"
    if maximum is not None:
        if len(digits) > len(str(maximum)) or not 1 <= int(digits) <= maximum:
            raise invalid(f"{name} must be between 1 and {maximum}.")
        return int(digits)
    # A larger offset can only select an empty page.
    return int(digits[:20])


@app.get("/changes")
def change_feed():
    with service.lock:
        service.authenticate()
        since = list_parameter("since", 0)
        limit = list_parameter("limit", 50, 200)
        changes = service.state.changes
        start = bisect_right(changes, since, key=lambda entry: entry["seq"])
        return jsonify(changes=changes[start:start + limit], has_more=start + limit < len(changes))


@app.get("/dossiers")
def list_dossiers():
    with service.lock:
        service.authenticate()
        limit = list_parameter("limit", 50, 200)
        offset = list_parameter("offset", 0)
        query = request.args.get("q", "").casefold()
        summaries = []
        for domain, dossier in sorted(service.state.dossiers.items()):
            name = dossier.fields["legal_name"]["value"]
            if query not in domain.casefold() and (name is None or query not in name.casefold()):
                continue
            summary = dossier.build_response()
            summary["legal_name"] = name
            summary["researched_at"] = dossier.researched_at
            summary["spent_units"] = dossier.current_spend
            summaries.append(summary)

        page = summaries[offset:offset + limit]
        has_more = offset + limit < len(summaries)
    return jsonify(dossiers=page, has_more=has_more)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
