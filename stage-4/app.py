"""The Dossier Stage 1 HTTP API."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
import json
import logging
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import sys
from uuid import uuid4

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ledger import Ledger
from research import Build, web_router
from state import Batch, Clock, Dossier, EMAIL, Export, PendingBuild, Replay, Snapshot, User, day, hash_password, instant, normalized_domain, verify_password
from storage import Storage
from timeline import effective_values, historical_dossier, migrate_snapshot, ready_at, record_completed
from support import PROFILE_FIELDS


BEARER = re.compile(r"Bearer +([A-Za-z0-9_-]+)", re.IGNORECASE | re.ASCII)
DECIMAL = re.compile(r"[0-9]+")
ASSETS = Path(__file__).with_name("assets")
LOGGER = logging.getLogger(__name__)


class Json(JSONResponse):
    media_type = "application/json; charset=utf-8"

    def render(self, content):
        return json.dumps(content, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("utf-8")


class ApiError(Exception):
    def __init__(self, status, code, message):
        self.status = status
        self.code = code
        self.message = message


def invalid(message):
    return ApiError(422, "validation_failed", message)


def malformed(message):
    return ApiError(400, "malformed_request", message)


def unauthenticated():
    return ApiError(401, "unauthenticated", "Valid account credentials are required.")


def not_found():
    return ApiError(404, "not_found", "Resource was not found.")


async def api_error(request, error):
    return Json({"error": {"code": error.code, "message": error.message}}, status_code=error.status)


async def http_error(request, error):
    if error.status_code == 404:
        return await api_error(request, not_found())
    return Json(
        {"error": {"code": "method_not_allowed", "message": str(error.detail)}},
        status_code=error.status_code, headers=error.headers,
    )


def no_constant(token):
    raise ValueError(f"Invalid JSON constant: {token}")


async def body_object(request):
    try:
        data = json.loads((await request.body()).decode("utf-8"), parse_constant=no_constant)
    except (ValueError, RecursionError):
        raise malformed("Expected a JSON object.") from None
    if not isinstance(data, dict):
        raise malformed("Expected a JSON object.")
    return data


def get_string(body, key):
    if key not in body:
        raise invalid(f"{key} is required.")
    value = body[key]
    if not isinstance(value, str):
        raise malformed(f"{key} must be a string.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise invalid(f"{key} must be valid Unicode.") from None
    return value


def domain_value(value):
    try:
        return normalized_domain(value)
    except ValueError as error:
        raise invalid(str(error)) from None


def email_value(body):
    email = get_string(body, "email")
    if not EMAIL.fullmatch(email):
        raise invalid("A local@domain email is required.")
    return email


def name_value(body):
    name = get_string(body, "display_name")
    if not 1 <= len(name) <= 100:
        raise invalid("Display name must contain 1 to 100 characters.")
    return name


def query_integer(request, key, default, minimum, maximum=None):
    raw = request.query_params.get(key)
    if raw is None:
        return default
    if not DECIMAL.fullmatch(raw):
        raise invalid(f"{key} must be an integer written in decimal digits.")
    digits = raw.lstrip("0")
    # An offset beyond any representable list length always yields an empty page.
    value = int(digits or "0") if len(digits) <= 20 else sys.maxsize
    if value < minimum or (maximum is not None and value > maximum):
        raise invalid(f"{key} is out of range.")
    return value


def idempotency(request):
    key = request.headers.get("Idempotency-Key")
    if not key:
        raise ApiError(400, "missing_idempotency_key", "Idempotency-Key is required.")
    if len(key) > 255:
        raise invalid("Idempotency-Key may contain at most 255 characters.")
    return key


class Service:
    def __init__(self):
        self.storage = Storage()
        self.data, clock = self.storage.load()
        self.clock = Clock()
        self.clock.fixed = clock
        self.active = {}
        self.passwords = ThreadPoolExecutor(max_workers=4, thread_name_prefix="password")
        self.router = web_router() if os.environ.get("NIMBLE_API_KEY") else None
        self.ledger = Ledger(lambda: self.data, self.save)
        if self.data.schema_stage != 4:
            migrate_snapshot(self.data)
            self.save()
        self.ledger.recover()

    async def password_work(self, operation, *args):
        return await asyncio.get_running_loop().run_in_executor(self.passwords, operation, *args)

    def save(self):
        self.storage.save(self.data, self.clock.fixed)

    def cancel_builds(self):
        # Request transactions have no await points once they start mutating state.
        tasks = [task for _, task in self.active.values()]
        self.active.clear()
        for task in tasks:
            task.cancel()
        return tasks

    def replace(self, data, clock):
        self.storage.save(data, clock)
        self.cancel_builds()
        self.data = data
        self.clock.fixed = clock
        self.ledger.notify()

    def owner(self, request):
        bearer = BEARER.fullmatch(request.headers.get("Authorization", ""))
        owner = self.data.tokens.get(bearer[1]) if bearer else None
        if owner is None:
            raise unauthenticated()
        return owner

    def session(self, user, status):
        token = token_urlsafe(32)
        self.data.tokens[token] = user.id
        self.save()
        return Json({"user_id": user.id, "display_name": user.display_name, "token": token}, status_code=status)

    def existing_replay(self, owner, path, key, body):
        replay = self.data.replays.get(owner, {}).get(path, {}).get(key)
        if replay is None:
            return None
        if json.dumps(replay.body, sort_keys=True) != json.dumps(body, sort_keys=True):
            raise ApiError(409, "idempotency_key_reuse", "This key already belongs to a different request.")
        return Json(replay.response.model_dump())

    def remember(self, owner, path, key, body, response):
        by_path = self.data.replays.setdefault(owner, {}).setdefault(path, {})
        by_path[key] = Replay(body=body, response=response)
        self.save()

    def active_build(self, domain):
        entry = self.active.get(domain)
        return entry[0] if entry else None

    def start_build(self, request, dossier, *, batch_id=None):
        if dossier.domain not in self.active:
            timestamp, received = request.scope["received"]
            job = PendingBuild(time=timestamp, batch_id=batch_id)
            self.data.pending[dossier.domain] = job
            build = Build(self.router, dossier.domain, job, received, self.ledger)
            task = asyncio.create_task(self.complete(dossier, build))
            self.active[dossier.domain] = build, task

    async def complete(self, dossier, build):
        try:
            record = await build.run()
        except Exception as error:
            LOGGER.error("Build aborted with %s.", type(error).__name__)
            record = self.ledger.interrupted(build.job)
        # A reset/import may replace the dossier while a provider call is waiting.
        if self.active_build(dossier.domain) is build:
            record_completed(self.data, dossier, record)
            self.ledger.finish(dossier.domain, build.job, record)
            self.save()
            self.active.pop(dossier.domain)

    def batch_view(self, batch):
        jobs = [job for job in self.data.pending.values() if job.batch_id == batch.id]
        return {
            "batch_id": batch.id, "state": "running" if jobs else "done", "budget_units": batch.budget_units,
            "spent_units": batch.spent_units + sum(job.spent for job in jobs),
            "dossiers": [
                {"domain": domain, "state": self.data.dossiers[domain].summary(self.active_build(domain))["state"]}
                for domain in batch.domains
            ],
        }

    async def close(self):
        tasks = self.cancel_builds()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.router is not None:
            await self.router.aclose()
        self.passwords.shutdown(wait=True)
        self.storage.close()


class RequestTime:
    def __init__(self, app, service):
        self.app = app
        self.service = service

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            scope["received"] = self.service.clock.now(), asyncio.get_running_loop().time()
        await self.app(scope, receive, send)


async def health(request):
    return Json({"status": "ok"})


async def signup(request):
    service = request.app.state.service
    data = await body_object(request)
    email = email_value(data)
    password = get_string(data, "password")
    display_name = name_value(data)
    if len(password) < 8:
        raise invalid("Password must contain at least 8 characters.")
    if email in service.data.users:
        raise ApiError(409, "email_taken", "This email is already registered.")
    password_hash = await service.password_work(hash_password, password)
    if email in service.data.users:
        raise ApiError(409, "email_taken", "This email is already registered.")
    user = User(id=uuid4().hex, email=email, password_hash=password_hash, display_name=display_name)
    service.data.users[email] = user
    return service.session(user, 201)


async def login(request):
    service = request.app.state.service
    data = await body_object(request)
    email = email_value(data)
    password = get_string(data, "password")
    while True:
        user = service.data.users.get(email)
        if user is None:
            raise unauthenticated()
        correct = await service.password_work(verify_password, password, user.password_hash)
        current = service.data.users.get(email)
        if current is None:
            raise unauthenticated()
        if current.password_hash == user.password_hash:
            if not correct:
                raise unauthenticated()
            return service.session(current, 200)


async def reset(request):
    service = request.app.state.service
    data = await body_object(request)
    timestamp = get_string(data, "now")
    try:
        _, timestamp = instant(timestamp)
    except ValueError as error:
        raise invalid(str(error)) from None
    users = data.get("users", [])
    if not isinstance(users, list):
        raise malformed("users must be an array.")
    seeds = {}
    ids = set()
    for entry in users:
        if not isinstance(entry, dict):
            raise malformed("Each user must be an object.")
        user_id = get_string(entry, "id")
        email = email_value(entry)
        password = get_string(entry, "password")
        display_name = name_value(entry)
        if email in seeds or user_id in ids or not 1 <= len(user_id) <= 64:
            raise invalid("Seed user email and identifier must be unique and valid.")
        ids.add(user_id)
        seeds[email] = user_id, password, display_name

    hashes = await asyncio.gather(*(
        service.password_work(hash_password, password) for _, password, _ in seeds.values()
    ))
    data = Snapshot.empty({
        email: User(id=user_id, email=email, password_hash=digest, display_name=display_name)
        for (email, (user_id, _, display_name)), digest in zip(seeds.items(), hashes, strict=True)
    })
    service.replace(data, timestamp)
    return Response(status_code=204)


async def advance_clock(request):
    service = request.app.state.service
    data = await body_object(request)
    timestamp = get_string(data, "now")
    try:
        service.clock.advance(timestamp)
    except ValueError as error:
        raise invalid(str(error)) from None
    service.save()
    return Response(status_code=204)


async def export_state(request):
    service = request.app.state.service
    state = service.data.model_dump(mode="json", by_alias=True, exclude={"pending"})
    snapshot = {"track": "dossier", "format_version": 1, "state": state}
    return Json(snapshot, headers={"Cache-Control": "no-store"})


async def import_state(request):
    service = request.app.state.service
    data = await body_object(request)
    if type(data.get("format_version")) is not int:
        raise invalid("Unrecognized dossier snapshot.")
    try:
        snapshot = Export.model_validate(data)
        if snapshot.state.pending:
            raise ValueError("Transfer snapshots do not contain running builds.")
        migrate_snapshot(snapshot.state)
    except (ValidationError, RecursionError, ValueError):
        raise invalid("Unrecognized or invalid dossier snapshot.") from None
    service.replace(snapshot.state, service.clock.fixed)
    return Response(status_code=204)


async def create_dossier(request):
    service = request.app.state.service
    service.owner(request)
    key = idempotency(request)
    data = await body_object(request)
    owner = service.owner(request)
    path = "/dossiers"
    body = {"domain": data["domain"]} if "domain" in data else {}
    replay = service.existing_replay(owner, path, key, body)
    if replay is not None:
        return replay
    domain = domain_value(get_string(body, "domain"))
    dossier = service.data.dossiers.get(domain)
    status = 200
    if dossier is None:
        dossier = Dossier(id=uuid4().hex, domain=domain)
        service.data.dossiers[domain] = dossier
        service.start_build(request, dossier)
        status = 202
    response = dossier.summary(service.active_build(domain))
    service.remember(owner, path, key, body, response)
    return Json(response, status_code=status)


async def create_batch(request):
    service = request.app.state.service
    service.owner(request)
    key = idempotency(request)
    data = await body_object(request)
    owner = service.owner(request)
    path = "/batches"
    body = {name: data[name] for name in ("domains", "budget_units") if name in data}
    replay = service.existing_replay(owner, path, key, body)
    if replay is not None:
        return replay
    domains = body.get("domains")
    if "domains" not in body:
        raise invalid("domains is required.")
    if not isinstance(domains, list):
        raise malformed("domains must be an array.")
    if not 1 <= len(domains) <= 50 or any(not isinstance(domain, str) for domain in domains):
        raise invalid("Provide 1 to 50 valid domain names.")
    normalized = [domain_value(domain) for domain in domains]
    if len(set(normalized)) != len(normalized):
        raise invalid("Batch domains must be distinct.")
    budget = body.get("budget_units")
    if type(budget) is not int or not 1 <= budget <= 100000:
        raise invalid("budget_units must be an integer from 1 to 100000.")

    batch = Batch(id=uuid4().hex, owner=owner, domains=normalized, budget_units=budget)
    service.data.batches[batch.id] = batch
    for domain in normalized:
        if domain not in service.data.dossiers:
            dossier = Dossier(id=uuid4().hex, domain=domain)
            service.data.dossiers[domain] = dossier
            service.start_build(request, dossier, batch_id=batch.id)
    response = service.batch_view(batch)
    service.remember(owner, path, key, body, response)
    return Json(response, status_code=202)


async def detail_batch(request):
    service = request.app.state.service
    owner = service.owner(request)
    batch = service.data.batches.get(request.path_params["batch_id"])
    if batch is None or batch.owner != owner:
        raise not_found()
    return Json(service.batch_view(batch))


def get_dossier(service, path_domain):
    domain = domain_value(path_domain)
    dossier = service.data.dossiers.get(domain)
    if dossier is None:
        raise not_found()
    return dossier


def route_domain(request, *, suffix=""):
    domain = request.path_params["domain"]
    if "/" in domain:
        raw = request.scope.get("raw_path", b"").removeprefix(b"/dossiers/")
        if suffix:
            raw = raw.removesuffix(suffix.encode("ascii"))
        if not raw or b"/" in raw:
            raise not_found()
    return domain


async def detail_dossier(request):
    service = request.app.state.service
    domain = route_domain(request)
    if wants_html(request):
        domain_value(domain)
        return await screen(request)
    service.owner(request)
    as_of = request.query_params.get("as_of")
    at = query_time(as_of)[0] if as_of is not None else None
    dossier = get_dossier(service, domain)
    if at is not None:
        record = ready_at(dossier, at)
        if record is None:
            raise not_found()
        return Json(historical_dossier(dossier, record, at), headers={"Vary": "Accept"})
    return Json(
        dossier.current(service.active_build(dossier.domain), detail=True),
        headers={"Vary": "Accept"},
    )


async def refresh_dossier(request):
    service = request.app.state.service
    domain = route_domain(request, suffix="/refresh")
    owner = service.owner(request)
    key = idempotency(request)
    # The decoded path preserves domain spelling before domain normalization.
    path = request.scope["path"]
    replay = service.existing_replay(owner, path, key, {})
    if replay is not None:
        return replay
    dossier = get_dossier(service, domain)
    service.start_build(request, dossier)
    response = dossier.summary(service.active_build(dossier.domain))
    service.remember(owner, path, key, {}, response)
    return Json(response, status_code=202)


def query_time(value):
    try:
        return instant(value)
    except ValueError as error:
        raise invalid(str(error)) from None


async def dossier_values(request):
    service = request.app.state.service
    domain = route_domain(request, suffix="/values")
    service.owner(request)
    try:
        date = day(request.query_params.get("true_at")).isoformat()
    except ValueError as error:
        raise invalid(str(error)) from None
    at, label = query_time(request.query_params.get("as_of", service.clock.now()))
    dossier = get_dossier(service, domain)
    if ready_at(dossier, at) is None:
        raise not_found()
    return Json({"domain": dossier.domain, "true_at": date, "as_of": label, "fields": effective_values(dossier, date, at)})


async def dossier_history(request):
    service = request.app.state.service
    domain = route_domain(request, suffix="/history")
    service.owner(request)
    dossier = get_dossier(service, domain)
    return Json({"domain": dossier.domain, "fields": {
        field: [entry.model_dump() for entry in dossier.history[field]] for field in PROFILE_FIELDS
    }})


async def changes_feed(request):
    service = request.app.state.service
    service.owner(request)
    since = query_integer(request, "since", 0, 0)
    limit = query_integer(request, "limit", 50, 1, 200)
    page = service.data.changes[since:since + limit]
    return Json({
        "changes": [entry.model_dump(by_alias=True) for entry in page],
        "has_more": since + limit < len(service.data.changes),
    })


async def list_dossiers(request):
    service = request.app.state.service
    service.owner(request)
    limit = query_integer(request, "limit", 50, 1, 200)
    offset = query_integer(request, "offset", 0, 0)
    query = request.query_params.get("q", "").casefold()
    rows = []
    for domain, dossier in sorted(service.data.dossiers.items()):
        row = dossier.current(service.active_build(domain), detail=False)
        if query in domain.casefold() or query in (row["legal_name"] or "").casefold():
            rows.append(row)
    return Json({"dossiers": rows[offset:offset + limit], "has_more": offset + limit < len(rows)})


def wants_html(request):
    for entry in request.headers.get("Accept", "").split(","):
        media, *parameters = entry.split(";")
        if media.strip().lower() != "text/html":
            continue
        for param in parameters:
            key, _, value = param.partition("=")
            if key.strip().lower() == "q":
                try:
                    return float(value) > 0
                except ValueError:
                    return False
        return True
    return False


async def screen(request):
    return FileResponse(ASSETS / "index.html", media_type="text/html; charset=utf-8", headers={"Vary": "Accept"})


async def evidence_screen(request):
    domain = request.path_params["domain"]
    if "/" in domain:
        raw = request.scope.get("raw_path", b"").removeprefix(b"/dossiers/").removesuffix(b"/evidence")
        if not raw or b"/" in raw:
            raise not_found()
    domain_value(domain)
    return await screen(request)


def create_app():
    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await app.state.service.close()

    app = Starlette(
        routes=[
            Route("/", screen),
            Route("/login", screen),
            Route("/signup", screen),
            Route("/contested", screen),
            Route("/health", health),
            Route("/_test/reset", reset, methods=["POST"]),
            Route("/_test/clock", advance_clock, methods=["POST"]),
            Route("/_test/export", export_state),
            Route("/_test/import", import_state, methods=["POST"]),
            Route("/auth/signup", signup, methods=["POST"]),
            Route("/auth/login", login, methods=["POST"]),
            Route("/changes", changes_feed),
            Route("/batches", create_batch, methods=["POST"]),
            Route("/batches/{batch_id}", detail_batch),
            Route("/dossiers", list_dossiers),
            Route("/dossiers", create_dossier, methods=["POST"]),
            Route("/dossiers/{domain:path}/refresh", refresh_dossier, methods=["POST"]),
            Route("/dossiers/{domain:path}/evidence", evidence_screen),
            Route("/dossiers/{domain:path}/history", dossier_history),
            Route("/dossiers/{domain:path}/values", dossier_values),
            Route("/dossiers/{domain:path}", detail_dossier),
            Mount("/assets", app=StaticFiles(directory=ASSETS)),
        ],
        exception_handlers={ApiError: api_error, HTTPException: http_error},
        lifespan=lifespan,
    )
    app.router.redirect_slashes = False
    app.state.service = Service()
    app.add_middleware(RequestTime, service=app.state.service)
    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(create_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=False)
