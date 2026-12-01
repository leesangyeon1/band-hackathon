"""Stage 1 HTTP API."""

import asyncio
from contextlib import asynccontextmanager
from html import escape
import json
import logging
from pathlib import Path
import re

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from research import Build, Research
from state import (
    ApiError, BuildEvidence, BuildHistory, CompletedBuild, Dossier, EMAIL, Receipt, Snapshot, Store, Runtime,
    check_credentials, clock_time, digest, invalid, malformed, new_id, normalize_domain,
    password_digest, prepare_user, rank_evidence, string, timestamp, unauthenticated,
)


logger = logging.getLogger(__name__)
AUTH_DUMMY_SALT = "0" * 32
BEARER = re.compile(r"Bearer ([A-Za-z0-9._~+/-]+=*)", re.I)
JSON_TYPE = "application/json; charset=utf-8"
ASSETS = Path(__file__).resolve().parent / "static"


def json_response(data, status=200):
    return JSONResponse(data, status_code=status, media_type=JSON_TYPE)


async def api_error(request, error):
    return json_response({"error": {"code": error.code, "message": error.message}}, error.status)


async def http_error(request, error):
    code = "not_found" if error.status_code == 404 else "method_not_allowed"
    return json_response({"error": {"code": code, "message": str(error.detail)}}, error.status_code)


def reject_constant(value):
    raise ValueError("Non-JSON numeric literal")


async def object_body(request):
    try:
        parsed = json.loads(await request.body(), parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise malformed("Expected a JSON object.") from None
    if not isinstance(parsed, dict):
        raise malformed("Expected a JSON object.")
    return parsed


async def health(request):
    return json_response({"status": "ok"})


async def reset(request):
    body = await object_body(request)
    now, _ = clock_time(body)
    fixture_users = body.get("users", [])
    if not isinstance(fixture_users, list):
        raise malformed("users must be an array.")
    seeds = {}
    user_ids = set()
    for seed in fixture_users:
        if not isinstance(seed, dict):
            raise malformed("Each user must be an object.")
        user_id = string(seed, "id")
        email = string(seed, "email")
        password = string(seed, "password")
        display_name = string(seed, "display_name")
        if email in seeds:
            raise invalid("Seeded emails must be unique.")
        if not 1 <= len(user_id) <= 64 or user_id in user_ids:
            raise invalid("Seeded user IDs must be distinct strings of 1 to 64 characters.")
        seeds[email] = (user_id, email, display_name, password)
        user_ids.add(user_id)

    users = await asyncio.gather(*(prepare_user(*seed) for seed in seeds.values()))
    runtime = request.app.state.runtime
    runtime.replace(Store(users={user.email: user for user in users}))
    runtime.clock = now
    return Response(status_code=204)


async def clock(request):
    now, instant = clock_time(await object_body(request))
    runtime = request.app.state.runtime
    if instant < timestamp(runtime.now()):
        raise invalid("now cannot move backwards.")
    runtime.clock = now
    return Response(status_code=204)


async def export_state(request):
    return json_response(request.app.state.runtime.snapshot())


async def import_state(request):
    body = await object_body(request)
    try:
        snapshot = Snapshot.model_validate(body)
        # Validate encoding before installing a snapshot that will later be returned as JSON.
        json.dumps(snapshot.model_dump(mode="json"), ensure_ascii=False).encode("utf-8")
    except (ValidationError, ApiError, ValueError, RecursionError):
        raise invalid("Expected a valid Dossier version 1 snapshot.") from None
    request.app.state.runtime.replace(snapshot.state)
    return Response(status_code=204)


async def signup(request):
    body = await object_body(request)
    email, password, display_name = (string(body, key) for key in ("email", "password", "display_name"))
    if not EMAIL.fullmatch(email):
        raise invalid("email must be of the form local@domain.")
    if len(password) < 8:
        raise invalid("password must be at least eight characters.")
    if not 1 <= len(display_name) <= 100 or not display_name.strip():
        raise invalid("display_name must have 1 to 100 characters.")
    runtime = request.app.state.runtime
    if email in runtime.store.users:
        raise ApiError(409, "email_taken", "Email is already registered.")
    user = await prepare_user(new_id("u"), email, display_name, password)
    if email in runtime.store.users:
        raise ApiError(409, "email_taken", "Email is already registered.")
    runtime.store.users[email] = user
    return json_response(runtime.login_token(user), 201)


async def login(request):
    body = await object_body(request)
    email, password = (string(body, key) for key in ("email", "password"))
    runtime = request.app.state.runtime
    while True:
        store = runtime.store
        user = store.users.get(email)
        candidate = await password_digest(password, user.salt if user else AUTH_DUMMY_SALT)
        # Reset/import may replace the store while a password is being checked.
        if store is runtime.store and user is store.users.get(email):
            if not check_credentials(user, candidate):
                raise unauthenticated()
            return json_response(runtime.login_token(user))


def authenticate(request, runtime):
    match = BEARER.fullmatch(request.headers.get("Authorization", ""))
    user_id = runtime.store.tokens.get(digest(match[1])) if match else None
    if user_id is None:
        raise unauthenticated()
    return user_id


def idempotency_key(request):
    key = request.headers.get("Idempotency-Key")
    if key is None or not key.strip():
        raise ApiError(400, "missing_idempotency_key", "Idempotency-Key is required.")
    if len(key) > 255:
        raise invalid("Idempotency-Key cannot exceed 255 characters.")
    return key


def replay(runtime, scope, body):
    receipt = runtime.receipts.get(scope)
    if receipt is not None:
        if receipt.body != body:
            raise ApiError(409, "idempotency_key_reuse", "This key was used with a different body.")
        return json_response(receipt.response.model_dump(mode="json"))
    return None


def save_receipt(runtime, scope, body, response):
    user_id, path, key = scope
    receipt = Receipt(user_id=user_id, path=path, key=key, body=body, response=response)
    runtime.receipts[scope] = receipt
    runtime.store.receipts.append(receipt)


async def finish_build(runtime, research, build, dossier):
    try:
        await research.run(build)
    except Exception as error:
        logger.warning("Build ended early (%s).", type(error).__name__)
    if runtime.jobs.get(build.domain) is not build:
        return
    history = dossier.build_history
    evidence = BuildEvidence.capture(build.evidence) if build.succeeded else None
    record = CompletedBuild(
        order=len(history.builds) + 1,
        started_at=build.started_at,
        outcome="ready" if build.succeeded else "failed",
        spent_units=build.spent,
        evidence=evidence,
    )
    changes = {
        "spent_units": dossier.spent_units + record.spent_units,
        "state": record.outcome,
        "build_history": history.model_copy(update={"builds": [*history.builds, record]}),
    }
    if evidence is not None:
        changes["fields"] = rank_evidence(build.domain, evidence, build.started_at)
        changes["researched_at"] = build.started_at
        changes["evidence"] = evidence
    runtime.store.dossiers[build.domain] = dossier.model_copy(update=changes)
    del runtime.jobs[build.domain]


def launch(request, runtime, dossier, received_at):
    build = Build(dossier.domain, received_at)
    runtime.jobs[dossier.domain] = build
    build.task = asyncio.create_task(finish_build(runtime, request.app.state.research, build, dossier))


async def create_dossier(request):
    runtime = request.app.state.runtime
    received_at = runtime.now()
    authenticate(request, runtime)
    key = idempotency_key(request)
    raw = await object_body(request)
    user_id = authenticate(request, runtime)
    scope = (user_id, request.url.path, key)
    body = {"domain": raw["domain"]} if "domain" in raw else {}
    cached = replay(runtime, scope, body)
    if cached is not None:
        return cached
    domain = normalize_domain(string(raw, "domain"))
    dossier = runtime.store.dossiers.get(domain)
    status = 200
    if dossier is None:
        dossier = Dossier(dossier_id=new_id("d"), domain=domain, build_history=BuildHistory())
        runtime.store.dossiers[domain] = dossier
        launch(request, runtime, dossier, received_at)
        status = 202
    response = dossier.summary("building" if domain in runtime.jobs else None)
    save_receipt(runtime, scope, body, response)
    return json_response(response, status)


def find_dossier(request, runtime):
    domain = normalize_domain(request.path_params["domain"])
    dossier = runtime.store.dossiers.get(domain)
    if dossier is None:
        raise ApiError(404, "not_found", "Dossier not found.")
    return dossier


async def refresh_dossier(request):
    runtime = request.app.state.runtime
    received_at = runtime.now()
    user_id = authenticate(request, runtime)
    scope = (user_id, request.url.path, idempotency_key(request))
    cached = replay(runtime, scope, {})
    if cached is not None:
        return cached
    dossier = find_dossier(request, runtime)
    if dossier.domain not in runtime.jobs:
        launch(request, runtime, dossier, received_at)
    response = dossier.summary("building")
    save_receipt(runtime, scope, {}, response)
    return json_response(response, 202)


def dossier_state(runtime, dossier):
    build = runtime.jobs.get(dossier.domain)
    if build is not None:
        return {"state": "building", "spent_units": dossier.spent_units + build.spent}
    return {"state": dossier.state, "spent_units": dossier.spent_units}


async def get_dossier(request):
    if accepts_html(request):
        return render_screen("dossier", normalize_domain(request.path_params["domain"]))
    runtime = request.app.state.runtime
    authenticate(request, runtime)
    dossier = find_dossier(request, runtime)
    return json_response({"dossier_id": dossier.dossier_id, "domain": dossier.domain,
                          **dossier.model_dump(mode="json", exclude={
                              "dossier_id", "domain", "evidence", "build_history",
                          }),
                          **dossier_state(runtime, dossier)})


def decimal_parameter(request, name, default, maximum=None):
    raw = request.query_params.get(name)
    if raw is None:
        return default
    if not re.fullmatch(r"[0-9]+", raw):
        raise invalid(f"{name} must contain only decimal digits.")
    digits = raw.lstrip("0") or "0"
    # Saturating huge offsets still returns the correct empty page.
    value = int(digits) if len(digits) < 20 else 10**20
    if maximum is not None and not 1 <= value <= maximum:
        raise invalid(f"{name} must be between 1 and {maximum}.")
    return value


async def list_dossiers(request):
    runtime = request.app.state.runtime
    authenticate(request, runtime)
    limit = decimal_parameter(request, "limit", 50, 200)
    offset = decimal_parameter(request, "offset", 0)
    query = request.query_params.get("q", "").casefold()
    rows = []
    for domain, dossier in sorted(runtime.store.dossiers.items()):
        legal_name = dossier.fields["legal_name"].value
        if query in domain or query in (legal_name or "").casefold():
            rows.append({"dossier_id": dossier.dossier_id, "domain": domain, "legal_name": legal_name,
                         "researched_at": dossier.researched_at, **dossier_state(runtime, dossier)})
    return json_response({"dossiers": rows[offset:offset + limit], "has_more": len(rows) > offset + limit})


def accepts_html(request):
    for media in request.headers.get("Accept", "").split(","):
        name, *params = media.lower().split(";")
        if name.strip() == "text/html" and not any(param.strip() in ("q=0", "q=0.0") for param in params):
            return True
    return False


def render_screen(screen, domain=""):
    shell = (ASSETS / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(
        shell.replace("__SCREEN__", screen).replace("__DOMAIN__", escape(domain, quote=True)),
        headers={"Cache-Control": "no-store"},
    )


async def root_screen(request):
    return render_screen("home")


async def login_screen(request):
    return render_screen("login")


async def signup_screen(request):
    return render_screen("signup")


async def contested_screen(request):
    return render_screen("contested")


async def evidence_screen(request):
    return render_screen("evidence", normalize_domain(request.path_params["domain"]))


@asynccontextmanager
async def lifespan(app):
    app.state.runtime = Runtime()
    app.state.research = Research()
    yield
    jobs = list(app.state.runtime.jobs.values())
    for job in jobs:
        job.cancel()
    await asyncio.gather(*(job.task for job in jobs), return_exceptions=True)
    await app.state.research.close()


app = Starlette(
    lifespan=lifespan,
    routes=[
        Mount("/assets", app=StaticFiles(directory=ASSETS)),
        Route("/", root_screen, methods=["GET"]),
        Route("/login", login_screen, methods=["GET"]),
        Route("/signup", signup_screen, methods=["GET"]),
        Route("/contested", contested_screen, methods=["GET"]),
        Route("/health", health, methods=["GET"]),
        Route("/_test/reset", reset, methods=["POST"]),
        Route("/_test/clock", clock, methods=["POST"]),
        Route("/_test/export", export_state, methods=["GET"]),
        Route("/_test/import", import_state, methods=["POST"]),
        Route("/auth/signup", signup, methods=["POST"]),
        Route("/auth/login", login, methods=["POST"]),
        Route("/dossiers", list_dossiers, methods=["GET"]),
        Route("/dossiers", create_dossier, methods=["POST"]),
        Route("/dossiers/{domain:path}/refresh", refresh_dossier, methods=["POST"]),
        Route("/dossiers/{domain:path}/evidence", evidence_screen, methods=["GET"]),
        Route("/dossiers/{domain:path}", get_dossier, methods=["GET"]),
    ],
    exception_handlers={ApiError: api_error, HTTPException: http_error},
)
