"""Gather provider-served evidence for one dossier build."""

import os
import time
from collections.abc import Callable
from enum import Enum, auto
from urllib.parse import urlsplit

from web_router import Budget, Provider, WebRouter
from web_router.exceptions import DeadlineExceededError, ProviderError, WebRouterError

from evidence import FIELD_NAMES, empty_fields, page_evidence, supported_value


UNIT_LIMIT = 80
LITE_SEARCH = 1
DEEP_SEARCH = 15
EXTRACT = 1
RESEARCH = 25
LIVE_REQUEST_SECONDS = 32
MOCK_REQUEST_SECONDS = 3
MOCK_EXACT_SEARCH_SECONDS = 12
LIVE_BUILD_SECONDS = 292
FIELD_TYPES = {"founded_year": "integer", "funding_total": "integer"}
QUERY_TERMS = (
    "registered name headquarters chief executive",
    "founding year employee headcount total equity funding",
)


class CallOutcome(Enum):
    ANSWERED = auto()
    REFUSED = auto()
    THROTTLED = auto()
    NO_ANSWER = auto()
    SKIPPED = auto()


def _is_live() -> bool:
    base = os.environ.get("NIMBLE_BASE_URL")
    return base is None or urlsplit(base).hostname == "sdk.nimbleway.com"


def _http_status(error: ProviderError) -> int | None:
    original = error.original
    return getattr(original, "status_code", None) or getattr(
        getattr(original, "response", None), "status_code", None
    )


def _add(fields: dict, field: str, value: str | int, excerpt: str, url: str) -> None:
    entry = fields[field]
    if not url or (entry["value"] is not None and entry["value"] != value):
        return
    citation = {"url": url, "excerpt": excerpt, "provider": "nimble"}
    if citation not in entry["citations"]:
        entry["citations"].append(citation)
    entry["value"] = value
    entry["status"] = "known"


def _complete(fields: dict) -> bool:
    return all(entry["status"] == "known" for entry in fields.values())


def _collect_page(fields: dict, domain: str, url: str, text: str) -> None:
    if url and text:
        for field, value, excerpt in page_evidence(domain, text):
            _add(fields, field, value, excerpt, url)


def _collect_research(fields: dict, domain: str, response) -> None:
    if not isinstance(response.structured, dict):
        return
    for citation in response.citations:
        field = (citation.field or "").removeprefix("$.")
        if field not in fields:
            continue
        excerpt = " ".join(citation.snippet.split())
        if not 1 <= len(excerpt) <= 500:
            continue
        value = supported_value(domain, field, excerpt)
        claimed = response.structured.get(field)
        if value is not None and type(claimed) is type(value) and claimed == value:
            _add(fields, field, value, excerpt, citation.url)


def _research_answer(job, live: bool, end: float):
    if not live:
        return job.result(timeout=5)
    # A terminal status can be followed by a separate call to retrieve its answer.
    while time.monotonic() + 2 * LIVE_REQUEST_SECONDS < end:
        progress = job.status()
        if progress.is_terminal:
            return progress.response
        time.sleep(2)
    return None


def build(domain: str, charge: Callable[[int], None]) -> dict | None:
    """Return supported fields, or None when every provider call failed."""
    live = _is_live()
    end = time.monotonic() + LIVE_BUILD_SECONDS
    request_seconds = LIVE_REQUEST_SECONDS if live else MOCK_REQUEST_SECONDS
    exact_search_seconds = LIVE_REQUEST_SECONDS if live else MOCK_EXACT_SEARCH_SECONDS
    fields = empty_fields()
    spent = 0
    succeeded = False
    scanned: set[str] = set()
    missing_text: list[str] = []

    def record(units: int) -> None:
        nonlocal spent
        spent += units
        charge(units)

    def call(units: int, operation, *, missing_page_costs: bool = False):
        nonlocal succeeded
        if spent + units > UNIT_LIMIT or (live and time.monotonic() + request_seconds > end):
            return None, CallOutcome.SKIPPED
        try:
            response = operation()
        except ProviderError as error:
            status = _http_status(error)
            if missing_page_costs and status == 404:
                record(units)
                succeeded = True
                return None, CallOutcome.ANSWERED
            if status is None:
                record(units)
                return None, CallOutcome.NO_ANSWER
            return None, CallOutcome.THROTTLED if status == 429 else CallOutcome.REFUSED
        except DeadlineExceededError as error:
            # WebRouter attaches a cause for an in-flight timeout, but none
            # when its deadline prevents the provider call from starting.
            if error.__cause__ is not None:
                record(units)
                return None, CallOutcome.NO_ANSWER
            return None, CallOutcome.SKIPPED
        except WebRouterError:
            return None, CallOutcome.SKIPPED
        record(units)
        succeeded = True
        return response, CallOutcome.ANSWERED

    with WebRouter(
        Provider.NIMBLE,
        provider_config={"nimble": {"timeout": exact_search_seconds, "max_retries": 0}},
    ) as router:
        def search(query: str, *, seconds: int = request_seconds, lite: bool = False) -> CallOutcome:
            response, outcome = call(
                LITE_SEARCH if lite else DEEP_SEARCH,
                lambda: router.search(
                    query, search_depth="lite" if lite else "deep", max_results=10,
                    budget=Budget(time_limit_s=seconds),
                ),
            )
            if response is not None:
                bodies = {
                    item["url"]: item.get("content")
                    for item in (response.raw or {}).get("results", [])
                    if item.get("url")
                }
                for result in response.results:
                    if result.url in scanned:
                        continue
                    body = None if lite else bodies.get(result.url)
                    if body:
                        _collect_page(fields, domain, result.url, body)
                        scanned.add(result.url)
                    elif result.url and result.url not in missing_text:
                        missing_text.append(result.url)
            return outcome

        exact_outcome = search(domain, seconds=exact_search_seconds)
        if exact_outcome in (CallOutcome.REFUSED, CallOutcome.THROTTLED, CallOutcome.NO_ANSWER):
            if exact_outcome is CallOutcome.THROTTLED:
                time.sleep(1.05)
            # A paid retry uses lite search to leave room for full-page searches and research.
            search(domain, seconds=exact_search_seconds, lite=exact_outcome is CallOutcome.NO_ANSWER)
        for terms in QUERY_TERMS:
            if _complete(fields):
                break
            search(f"{domain} {terms}")

        if not _complete(fields):
            schema = {
                "type": "object",
                "properties": {
                    name: {"type": [FIELD_TYPES.get(name, "string"), "null"]}
                    for name in FIELD_NAMES
                },
                "required": list(FIELD_NAMES),
                "additionalProperties": False,
            }
            job, _ = call(
                RESEARCH,
                lambda: router.submit_research(
                    f"Find supported company facts for {domain}. Include a verbatim "
                    "single-sentence excerpt and its source URL for each claimed value.",
                    output_schema=schema,
                ),
            )
            if job is not None:
                try:
                    response = _research_answer(job, live, end)
                except WebRouterError:
                    response = None
                if response is not None:
                    _collect_research(fields, domain, response)

        url = next((url for url in missing_text if url not in scanned), None)
        if url and not _complete(fields):
            response, _ = call(
                EXTRACT,
                lambda: router.extract(url, budget=Budget(time_limit_s=request_seconds)),
                missing_page_costs=True,
            )
            if response is not None:
                for document in response.documents:
                    _collect_page(fields, domain, document.url, document.content)

    return fields if succeeded else None
