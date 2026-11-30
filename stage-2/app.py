"""Dossier HTTP API and browser entry points."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
import re
import secrets
from threading import RLock

from flask import Flask, Response, jsonify, render_template, request
from werkzeug.exceptions import HTTPException
from werkzeug.routing import PathConverter

from state import (
    Build, Dossier, EMAIL, Instant, State, User, hash_password, normalize_domain,
    password_matches, valid_id,
)


MAX_BUILD_UNITS = 80
BEARER = re.compile(r"Bearer +([^\s,]+)", re.IGNORECASE)
DECIMAL_DIGITS = re.compile(r"[0-9]+")
app = Flask(__name__, static_folder="assets", static_url_path="/assets")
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


def not_found():
    return APIError(404, "not_found", "Dossier not found.")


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
        self.state = State()
        self.clock = None
        self.workers = ThreadPoolExecutor(max_workers=64, thread_name_prefix="dossier")

    def now(self):
        if self.clock is not None:
            return self.clock
        return Instant.parse(datetime.now(timezone.utc).isoformat())

    def authenticate(self):
        match = BEARER.fullmatch(request.headers.get("Authorization", ""))
        if match is None or match[1] not in self.state.tokens:
            raise unauthenticated()
        return self.state.tokens[match[1]]

    def open_session(self, user):
        token = secrets.token_urlsafe(32)
        self.state.tokens[token] = user.id
        return {"user_id": user.id, "token": token, "display_name": user.display_name}

    def start_build(self, dossier):
        if dossier.build is None:
            dossier.build = Build(self.now().text)
            self.workers.submit(self.run_build, self.state, dossier, dossier.build)

    def run_build(self, state, dossier, build):
        def charge(units):
            with self.lock:
                if type(units) is not int or not 0 <= units <= MAX_BUILD_UNITS - build.spent_units:
                    raise ValueError("Invalid provider budget debit.")
                build.spent_units += units

        with self.lock:
            if state is not self.state:
                return

        fields = None
        try:
            from research import build as research_build

            fields = research_build(dossier.domain, charge, build.started_at)
        except Exception as error:
            app.logger.error("Dossier research failed with %s", type(error).__name__)

        with self.lock:
            if state is not self.state:
                return
            dossier.build = None
            dossier.spent_units += build.spent_units
            if fields is None:
                dossier.state = "failed"
            else:
                dossier.state = "ready"
                dossier.fields = fields
                dossier.researched_at = build.started_at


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
        service.state = state
        service.clock = instant
    return Response(status=204)


@app.post("/_test/clock")
def clock():
    instant = request_instant(body_object())
    with service.lock:
        if instant < service.now():
            raise invalid("Clock cannot move backwards.")
        service.clock = instant
    return Response(status=204)


@app.get("/_test/export")
def export_state():
    with service.lock:
        snapshot = service.state.export()
    return jsonify(snapshot)


@app.post("/_test/import")
def import_state():
    body = body_object()
    try:
        state = State.from_export(body)
    except ValueError as error:
        raise invalid(str(error)) from None
    with service.lock:
        service.state = state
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


def replay(scope, body):
    prior = service.state.replays.get(scope)
    if prior is None:
        return None
    prior_body, response = prior
    if prior_body != body:
        raise APIError(409, "idempotency_key_reuse", "This key was used with a different body.")
    return jsonify(response), 200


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
        status = 200
        if dossier is None:
            dossier = Dossier(new_id("d_"), domain)
            service.state.dossiers[domain] = dossier
            service.start_build(dossier)
            status = 202

        response = dossier.build_response()
        service.state.replays[scope] = relevant_body, response
        return jsonify(response), status


@app.get("/dossiers/<domain:domain>/evidence")
def browser_evidence(domain):
    return browser("evidence", request_domain(domain), domain)


@app.get("/dossiers/<domain:domain>")
def dossier_details(domain):
    if any(media.lower() == "text/html" and quality > 0 for media, quality in request.accept_mimetypes):
        return browser("detail", request_domain(domain), domain)
    with service.lock:
        service.authenticate()
        dossier = service.state.dossiers.get(request_domain(domain))
        if dossier is None:
            raise not_found()
        details = dossier.view()
    return jsonify(details)


@app.post("/dossiers/<domain:domain>/refresh")
def refresh_dossier(domain):
    with service.lock:
        scope = idempotency_scope(service.authenticate())
        prior = replay(scope, {})
        if prior is not None:
            return prior

        dossier = service.state.dossiers.get(request_domain(domain))
        if dossier is None:
            raise not_found()
        service.start_build(dossier)
        response = dossier.build_response()
        service.state.replays[scope] = {}, response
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
