"""Asynchronous Nimble research with a per-build ledger and budget."""

import asyncio
import os
from urllib.parse import urlsplit

from pydantic_core import to_jsonable_python
from web_router import BudgetExceededError, ConfigurationError, ExtractFailedError, WebRouterError

from candidates import PageEvidence, named_claims
from provider import NimbleRouter, track_attempts
from state import BuildRecord, ResearchCall
from support import FIELDS


PROVIDER = "nimble"
BUDGET = 80
RESEARCH_COST = 25
RENDER_COST = 3
SEARCH_COST = {"lite": 1, "fast": 5, "deep": 15}
TOPICS = {
    "legal_name": "legal name company registry registered entity",
    "hq_city": "headquarters location head office",
    "ceo": "CEO chief executive leadership team",
    "founded_year": "founded founding company history",
    "headcount_range": "employees headcount staff",
    "funding_total": "total funding equity investment raised",
    "executives": "executive leadership chief financial operating technology officer CFO COO CTO",
}
CLAIM_SCHEMA = {
    "type": "object",
    "properties": {
        name: {
            "type": "object",
            "properties": {
                "value": {"type": "integer" if name in ("founded_year", "funding_total") else "string"},
                "citation": {
                    "type": "object",
                    "properties": {"url": {"type": "string"}, "excerpt": {"type": "string"}},
                    "required": ["url", "excerpt"],
                },
            },
            "required": ["value", "citation"],
        }
        for name in FIELDS
    },
}


def is_live_provider():
    location = os.environ.get("NIMBLE_BASE_URL")
    return not location or urlsplit(location).hostname == "sdk.nimbleway.com"


def web_router():
    return NimbleRouter(live=is_live_provider())


def source_key(url):
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        port = parts.port
    except (TypeError, ValueError):
        return None
    if (parts.scheme, port) in {("http", 80), ("https", 443)}:
        port = None
    return parts.scheme, parts.hostname, port, parts.path or "/", parts.query


def round_robin(result_sets):
    return (
        responses[index]
        for index in range(max(map(len, result_sets), default=0))
        for responses in result_sets
        if index < len(responses)
    )


def response_payload(response):
    if response.raw is not None:
        return to_jsonable_python(response.raw)
    return response.model_dump(mode="json")


class Build:
    def __init__(self, router, domain, timestamp, received):
        self.router = router
        self.domain = domain
        self.timestamp = timestamp
        self.deadline = received + 292
        self.live = is_live_provider()
        self.evidence = PageEvidence(domain, timestamp)
        self.company_name = domain.split(".")[0].replace("-", " ")
        self.calls = []
        self.spent = 0
        self.reserved = 0
        self.answered = False
        self.extracted = set()

    @property
    def remaining(self):
        return BUDGET - self.spent - self.reserved

    def call_timeout(self):
        left = self.deadline - asyncio.get_running_loop().time()
        if self.live and left < 30:
            return 0
        return max(0, left)

    def begin(self, operation, target, units, depth=None):
        seconds = self.call_timeout()
        if not seconds or units > self.remaining:
            return None, seconds
        call = ResearchCall(operation=operation, provider=PROVIDER, input=target, depth=depth, status="pending")
        self.calls.append(call)
        self.reserved += units
        return call, seconds

    def end(self, call, units, status, *, charged=True, http_status=None, payload=None):
        self.reserved -= units
        call.status = status
        call.units = units if charged else 0
        call.http_status = http_status
        call.response = payload
        self.spent += call.units
        if status in ("answered", "no_page", "run_started"):
            self.answered = True

    def error(self, call, units, error):
        status = getattr(error, "status_code", None)
        if isinstance(error, ExtractFailedError) and not error.call_errors:
            self.end(
                call, units, "no_page", http_status=status,
                payload=[item.model_dump(mode="json") for item in error.url_failures],
            )
        elif status is not None:
            self.end(call, units, "refused", charged=False, http_status=status)
        elif isinstance(error, (BudgetExceededError, ConfigurationError)):
            self.end(call, units, "unavailable", charged=False)
        else:
            self.end(call, units, "unanswered")

    async def search(self, query, depth):
        units = SEARCH_COST[depth]
        call, seconds = self.begin("search", query, units, depth)
        if call is None:
            return None
        try:
            # Apply a transport timeout without WebRouter's latency-estimate admission rule.
            with track_attempts(call):
                async with asyncio.timeout(seconds):
                    result = await self.router.search(query, max_results=10, search_depth=depth, data_apis=False)
        except (WebRouterError, TimeoutError) as error:
            self.error(call, units, error)
            return None
        self.end(call, units, "answered", payload=response_payload(result))
        return result.results

    async def extract(self, url):
        call, seconds = self.begin("extract", url, RENDER_COST)
        if call is None:
            return None
        try:
            with track_attempts(call):
                async with asyncio.timeout(seconds):
                    result = await self.router.extract(
                        url, format="markdown", provider_options={"render": True}, data_apis=False
                    )
        except (WebRouterError, TimeoutError) as error:
            self.error(call, RENDER_COST, error)
            return None
        self.end(call, RENDER_COST, "answered", payload=response_payload(result))
        return result.documents

    async def research(self):
        query = f"Find evidence for {self.domain} for {', '.join(FIELDS)}. Cite a verbatim supporting sentence for each value."
        call, seconds = self.begin("research", query, RESEARCH_COST)
        if call is None:
            return
        try:
            with track_attempts(call):
                async with asyncio.timeout(seconds):
                    job = await self.router.submit_research(query, output_schema=CLAIM_SCHEMA)
        except (WebRouterError, TimeoutError) as error:
            self.error(call, RESEARCH_COST, error)
            return
        self.end(call, RESEARCH_COST, "run_started", payload={"job_id": job.job_id})
        if not self.live:
            job.poll_interval = 0.2
            job.poll_max_interval = 0.8
        seconds = max(0, self.deadline - asyncio.get_running_loop().time())
        try:
            with track_attempts(call):
                answer = await job.aresult(timeout=seconds if self.live else min(seconds, 25))
        except (WebRouterError, TimeoutError) as error:
            call.response["result_status"] = "unavailable"
            call.response["result_http_status"] = getattr(error, "status_code", None)
            return
        call.status = "answered"
        call.response["result"] = response_payload(answer)
        claims = named_claims(answer.raw, answer.structured)
        return [url for _, _, url, _ in claims] + [citation.url for citation in answer.citations]

    async def gather_pages(self, urls, *, reserve=0):
        candidates = {}
        for url in urls:
            key = source_key(url)
            if key is not None and key not in self.extracted:
                candidates.setdefault(key, url)
        limit = max(0, (self.remaining - reserve) // RENDER_COST)
        selected = list(candidates.items())[:limit]
        self.extracted.update(key for key, _ in selected)
        groups = await asyncio.gather(*(self.extract(url) for _, url in selected))
        for group in groups:
            for page in group or ():
                self.extracted.add(source_key(page.url))
                self.evidence.page(page.url, page.content, PROVIDER)

    async def gather(self):
        initial = await self.search(self.domain, "lite")
        if initial is None:
            initial = await self.search(self.domain, "fast")
        profile = await self.search(f"{self.domain} {self.company_name} company profile", "lite")
        discovery = [page.url for page in round_robin([initial or [], profile or []])]
        reserve = RESEARCH_COST + RENDER_COST
        await self.gather_pages(discovery, reserve=reserve)
        missing = self.evidence.missing()
        if self.evidence.needs_leadership():
            missing.append("executives")
        if missing and self.remaining > reserve:
            targeted = await asyncio.gather(*(
                self.search(f"{self.domain} {self.company_name} {TOPICS[field]}", "lite")
                for field in missing
            ))
            discovery.extend(page.url for page in round_robin([result or [] for result in targeted]))
            await self.gather_pages(discovery, reserve=reserve)
        if self.remaining >= reserve:
            references = await self.research()
            await self.gather_pages(references or [])
        await self.gather_pages(discovery)

    async def run(self):
        if self.router is not None:
            await self.gather()
        fields = self.evidence.fields() if self.answered else None
        return BuildRecord(
            time=self.timestamp,
            outcome="ready" if self.answered else "failed",
            spent_units=self.spent,
            calls=self.calls,
            fields=fields,
            versions=self.evidence.versions(fields) if fields is not None else [],
        )
