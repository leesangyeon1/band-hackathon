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
from lineage import page_origin, url_host

UNIT_LIMIT = 80
LITE_SEARCH = 1
RENDERED_EXTRACT = 3
RESEARCH = 25
LIVE_REQUEST_SECONDS = 32
LIVE_BUILD_SECONDS = 292
MOCK_EXACT_SECONDS = 12
MOCK_REQUEST_SECONDS = 3
RENDER_CONCURRENCY = 8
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

    def __init__(self, charge, live, reserve=None, release=None, available_units=None):
        self.charge = charge
        self.reserve = reserve
        self.release = release
        self.available_units = available_units
        self.live = live
        self.end = time.monotonic() + LIVE_BUILD_SECONDS
        self.spent = 0
        self.reserved = 0
        self.succeeded = False
        self.issued = False
        self.denied = False

    @property
    def available(self):
        local = UNIT_LIMIT - self.spent - self.reserved
        return local if self.available_units is None else min(local, self.available_units())

    def _record(self, units, answered):
        self.reserved -= units
        self.spent += units
        self.charge(units)
        self.succeeded |= answered

    async def call(self, units, operation, *, rendered=False):
        for attempt in range(MAX_RATE_ATTEMPTS):
            if self.live and time.monotonic() + LIVE_REQUEST_SECONDS > self.end:
                return None, Outcome.SKIPPED
            if units > self.available or (self.reserve is not None and not self.reserve(units)):
                self.denied = True
                return None, Outcome.SKIPPED
            self.reserved += units
            self.issued = True
            charged = False
            try:
                try:
                    value = await operation()
                except ProviderError as error:
                    status = _http_status(error)
                    if status == 429 and attempt + 1 < MAX_RATE_ATTEMPTS:
                        pass
                    elif rendered and (status == 404 or (status is None and error.original is None)):
                        # A single-URL extract with a reported missing page still costs units.
                        self._record(units, answered=True)
                        charged = True
                        return None, Outcome.ANSWERED
                    elif status is not None:
                        return None, Outcome.REFUSED
                    else:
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
                else:
                    self._record(units, answered=True)
                    charged = True
                    return value, Outcome.ANSWERED
            finally:
                if not charged:
                    self.reserved -= units
                    if self.release is not None:
                        self.release(units)
            await asyncio.sleep(1.05)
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


async def _render(router, budget, url, seconds):
    response, _ = await budget.call(
        RENDERED_EXTRACT,
        lambda: router.extract(
            url, provider_options={"render": True}, budget=Budget(time_limit_s=seconds),
        ),
        rendered=True,
    )
    return response.documents if response is not None else []


async def _gather_pages(router, budget, domain, urls, seconds):
    documents = {}
    lineage = {}
    attempted = set()

    async def load(targets):
        for offset in range(0, len(targets), RENDER_CONCURRENCY):
            if budget.available < RENDERED_EXTRACT:
                break
            chunk = targets[offset:offset + RENDER_CONCURRENCY]
            result = await asyncio.gather(*(_render(router, budget, url, seconds) for url in chunk))
            for url, returned in zip(chunk, result):
                attempted.add(url)
                for page in returned:
                    if not url_host(page.url):
                        continue
                    metadata = page_metadata(domain, page.url, page.content)
                    documents.setdefault(page.url, (page, metadata))
                    lineage.setdefault(page.url, metadata["lineage"])
                    lineage.setdefault(url, metadata["lineage"])

    index = 0
    while index < len(urls) and budget.available >= RENDERED_EXTRACT:
        count = min(RENDER_CONCURRENCY, budget.available // RENDERED_EXTRACT)
        roots = urls[index:index + count]
        index += count
        await load([url for url in roots if url not in attempted and url not in lineage])
        following = roots
        for _ in range(3):
            following = list(dict.fromkeys(
                lineage[url].original for url in following
                if url in lineage and lineage[url].original
            ))
            if not following:
                break
            await load([url for url in following if url not in attempted and url not in lineage])
    return documents, lineage


async def _build(domain, charge, retrieved_at, reserve, release, available_units):
    live = _live_provider()
    budget = ResearchBudget(charge, live, reserve, release, available_units)
    exact_seconds = LIVE_REQUEST_SECONDS if live else MOCK_EXACT_SECONDS
    seconds = LIVE_REQUEST_SECONDS if live else MOCK_REQUEST_SECONDS
    by_field = defaultdict(list)

    async with AsyncWebRouter(
        Provider.NIMBLE,
        provider_config={"nimble": {"timeout": exact_seconds, "max_retries": 0}},
    ) as router:
        searches = [
            _search(router, budget, domain, exact_seconds, exact=True),
            *(_search(router, budget, f"{domain} {terms}", seconds) for terms in QUERY_TERMS),
        ]
        # Small budgets are more useful with enough room to render the discovered pages.
        include_research = budget.available >= RESEARCH + len(searches) * LITE_SEARCH + 2 * RENDERED_EXTRACT
        if include_research:
            searches.append(_research_urls(router, budget, domain))
        exact, *additional = await asyncio.gather(*searches)
        research = additional.pop() if include_research else []
        urls = list(dict.fromkeys(url for url in (
            *research, *exact, *(url for result in additional for url in result),
        ) if url_host(url)))
        documents, lineage = await _gather_pages(router, budget, domain, urls, seconds)

    versions = {}
    for url, (page, metadata) in documents.items():
        versions[url] = metadata["true_from"]
        origin = page_origin(domain, url, lineage)
        for field, candidate in page_candidates(
            domain, url, page.content, "nimble", retrieved_at, metadata, origin,
        ):
            by_field[field].append(candidate)
    if budget.succeeded or (budget.denied and not budget.issued):
        return select_fields(by_field), versions
    return None


def build(domain, charge, retrieved_at, *, reserve=None, release=None, available_units=None):
    """Build one dossier with its candidate set, or fail when no provider answered."""
    if (reserve is None) != (release is None):
        raise ValueError("A durable reservation requires both callbacks.")
    return asyncio.run(_build(domain, charge, retrieved_at, reserve, release, available_units))
