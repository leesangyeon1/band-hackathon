"""Discover evidence and render its pages through Nimble via WebRouter."""

import asyncio
import os
import time
from collections import defaultdict
from enum import Enum, auto
from urllib.parse import urlsplit

from web_router import AsyncWebRouter, Budget, Provider
from web_router.exceptions import DeadlineExceededError, ProviderError, WebRouterError

from candidates import page_candidates, page_metadata, select_fields
from evidence import FIELD_NAMES

UNIT_LIMIT = 80
LITE_SEARCH = 1
RENDERED_EXTRACT = 3
RESEARCH = 25
LIVE_REQUEST_SECONDS = 32
LIVE_BUILD_SECONDS = 292
MOCK_EXACT_SECONDS = 12
MOCK_REQUEST_SECONDS = 3
RENDER_CONCURRENCY = 16
MAX_RATE_ATTEMPTS = 4
FIELD_TYPES = {"founded_year": "integer", "funding_total": "integer"}
QUERY_TERMS = (
    "official company legal registration headquarters CEO founded",
    "company employee headcount equity funding registry press coverage",
    "executive leadership chief financial officer CFO COO CTO company management team",
)


class Outcome(Enum):
    ANSWERED = auto()
    REFUSED = auto()
    UNANSWERED = auto()
    SKIPPED = auto()


def _http_status(error):
    original = error.original
    return getattr(original, "status_code", None) or getattr(
        getattr(original, "response", None), "status_code", None,
    )


def _live_provider():
    base = os.environ.get("NIMBLE_BASE_URL")
    return base is None or urlsplit(base).hostname == "sdk.nimbleway.com"


class ResearchBudget:
    """Reserve the maximum charge before concurrent provider attempts start."""

    def __init__(self, charge, live):
        self.charge = charge
        self.live = live
        self.end = time.monotonic() + LIVE_BUILD_SECONDS
        self.spent = 0
        self.reserved = 0
        self.succeeded = False

    @property
    def available(self):
        return UNIT_LIMIT - self.spent - self.reserved

    def _record(self, units, answered):
        self.reserved -= units
        self.spent += units
        self.charge(units)
        self.succeeded |= answered

    async def call(self, units, operation, *, rendered=False):
        if units > self.available:
            return None, Outcome.SKIPPED
        if self.live and time.monotonic() + LIVE_REQUEST_SECONDS > self.end:
            return None, Outcome.SKIPPED
        self.reserved += units
        charged = False
        try:
            for attempt in range(MAX_RATE_ATTEMPTS):
                if self.live and time.monotonic() + LIVE_REQUEST_SECONDS > self.end:
                    return None, Outcome.SKIPPED
                try:
                    value = await operation()
                except ProviderError as error:
                    status = _http_status(error)
                    if status == 429 and attempt + 1 < MAX_RATE_ATTEMPTS:
                        await asyncio.sleep(1.05)
                        continue
                    if rendered and (status == 404 or (status is None and error.original is None)):
                        # A single-URL extract with a reported missing page still costs units.
                        self._record(units, answered=True)
                        charged = True
                        return None, Outcome.ANSWERED
                    if status is not None:
                        return None, Outcome.REFUSED
                    self._record(units, answered=False)
                    charged = True
                    return None, Outcome.UNANSWERED
                except DeadlineExceededError as error:
                    if error.__cause__ is None:
                        return None, Outcome.SKIPPED
                    self._record(units, answered=False)
                    charged = True
                    return None, Outcome.UNANSWERED
                except WebRouterError:
                    return None, Outcome.SKIPPED
                self._record(units, answered=True)
                charged = True
                return value, Outcome.ANSWERED
        finally:
            if not charged:
                self.reserved -= units
        return None, Outcome.REFUSED


async def _search(router, budget, query, seconds, *, exact=False):
    async def request():
        return await router.search(
            query, search_depth="lite", max_results=10,
            budget=Budget(time_limit_s=seconds),
        )

    results, outcome = await budget.call(LITE_SEARCH, request)
    if exact and outcome in (Outcome.UNANSWERED, Outcome.REFUSED):
        results, _ = await budget.call(LITE_SEARCH, request)
    return results.urls if results is not None else []


def _research_schema():
    return {
        "type": "object",
        "properties": {
            name: {"type": [FIELD_TYPES.get(name, "string"), "null"]}
            for name in FIELD_NAMES
        },
        "required": list(FIELD_NAMES),
        "additionalProperties": False,
    }


async def _read_job(job, budget):
    if not budget.live:
        return await job.aresult(timeout=5)
    while time.monotonic() + 2 * LIVE_REQUEST_SECONDS < budget.end:
        progress = await job.astatus()
        if progress.is_terminal:
            return progress.response
        await asyncio.sleep(2)
    return None


async def _research_urls(router, budget, domain):
    job, _ = await budget.call(RESEARCH, lambda: router.submit_research(
        f"Research the registered name, headquarters, chief executive, founding year, "
        f"headcount and total equity funding for {domain}. Cite each claim's page.",
        output_schema=_research_schema(),
    ))
    if job is None:
        return []
    try:
        answer = await _read_job(job, budget)
    except WebRouterError:
        return []
    if answer is None:
        return []
    # A research claim is discovery evidence. Its page is read even when the claim is unsupported.
    return [citation.url for citation in answer.citations if citation.field and citation.url]


def _valid_url(url):
    try:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


async def _render(router, budget, url, seconds):
    response, _ = await budget.call(
        RENDERED_EXTRACT,
        lambda: router.extract(
            url, provider_options={"render": True}, budget=Budget(time_limit_s=seconds),
        ),
        rendered=True,
    )
    return response.documents if response is not None else []


async def _build(domain, charge, retrieved_at):
    live = _live_provider()
    budget = ResearchBudget(charge, live)
    exact_seconds = LIVE_REQUEST_SECONDS if live else MOCK_EXACT_SECONDS
    seconds = LIVE_REQUEST_SECONDS if live else MOCK_REQUEST_SECONDS
    by_field = defaultdict(list)
    versions = {}

    async with AsyncWebRouter(
        Provider.NIMBLE,
        provider_config={"nimble": {"timeout": exact_seconds, "max_retries": 0}},
    ) as router:
        exact, research, *additional = await asyncio.gather(
            _search(router, budget, domain, exact_seconds, exact=True),
            _research_urls(router, budget, domain),
            *(_search(router, budget, f"{domain} {terms}", seconds) for terms in QUERY_TERMS),
        )
        urls = list(dict.fromkeys(url for url in (
            *research, *exact, *(url for result in additional for url in result),
        ) if _valid_url(url)))
        rendered_at = 0
        while rendered_at < len(urls) and budget.available >= RENDERED_EXTRACT:
            count = min(RENDER_CONCURRENCY, budget.available // RENDERED_EXTRACT)
            pages = await asyncio.gather(*(
                _render(router, budget, url, seconds)
                for url in urls[rendered_at:rendered_at + count]
            ))
            rendered_at += count
            for page in (doc for result in pages for doc in result):
                metadata = page_metadata(domain, page.url, page.content)
                versions[page.url] = metadata["true_from"]
                for field, candidate in page_candidates(
                    domain, page.url, page.content, "nimble", retrieved_at, metadata,
                ):
                    by_field[field].append(candidate)

    return (select_fields(by_field), versions) if budget.succeeded else None


def build(domain, charge, retrieved_at):
    """Build one dossier with its candidate set, or fail when no provider answered."""
    return asyncio.run(_build(domain, charge, retrieved_at))
