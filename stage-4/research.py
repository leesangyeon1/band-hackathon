"""Asynchronous Nimble research with a per-build ledger and budget."""

import asyncio
from functools import partial
import os
from urllib.parse import urlsplit

from pydantic_core import to_jsonable_python
from web_router import BudgetExceededError, ConfigurationError, ExtractFailedError, WebRouterError

from candidates import PageEvidence, header_values, named_claims
from lineage import Lineage, url_key
from provider import NimbleRouter, track_attempts
from state import BuildRecord, ResearchCall
from support import FIELDS


PROVIDER = "nimble"
BUDGET = 80
RESEARCH_COST = 25
RENDER_COST = 3
SEARCH_COST = {"lite": 1, "fast": 5, "deep": 15}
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


def response_payload(response):
    if response.raw is not None:
        return to_jsonable_python(response.raw)
    return response.model_dump(mode="json")


class Build:
    def __init__(self, router, domain, job, received, ledger):
        self.router = router
        self.domain = domain
        self.job = job
        self.ledger = ledger
        self.deadline = received + 292
        self.live = is_live_provider()
        self.evidence = PageEvidence(domain, job.time)
        self.company_name = domain.split(".")[0].replace("-", " ")
        self.answered = False
        self.extracted = set()
        self.documents = {}
        self.lineage = {}

    @property
    def spent(self):
        return self.job.spent

    @property
    def remaining(self):
        return BUDGET - self.job.budgeted

    def call_timeout(self):
        left = self.deadline - asyncio.get_running_loop().time()
        if self.live and left < 30:
            return 0
        return max(0, left)

    async def begin(self, operation, target, units, depth=None):
        seconds = self.call_timeout()
        if not seconds or units > self.remaining:
            return None, seconds
        call = ResearchCall(
            operation=operation, provider=PROVIDER, input=target, depth=depth, status="pending", reserved_units=units,
        )
        try:
            async with asyncio.timeout(seconds):
                admitted = await self.ledger.reserve(self.domain, self.job, call)
        except TimeoutError:
            return None, 0
        return (call, self.call_timeout()) if admitted else (None, 0)

    def observer(self, call):
        return partial(self.ledger.wire, self.domain, self.job, call)

    def end(self, call, status, *, http_status=None, payload=None):
        call.status = status
        call.http_status = http_status
        call.response = payload
        self.ledger.settle(self.domain, self.job, call)
        if status in ("answered", "no_page", "run_started"):
            self.answered = True

    def error(self, call, error):
        status = getattr(error, "status_code", None)
        if isinstance(error, ExtractFailedError) and not error.call_errors:
            self.end(
                call, "no_page", http_status=status,
                payload=[item.model_dump(mode="json") for item in error.url_failures],
            )
        elif status is not None:
            self.end(call, "refused", http_status=status)
        elif isinstance(error, (BudgetExceededError, ConfigurationError)):
            self.end(call, "unavailable")
        else:
            self.end(call, "unanswered")

    async def search(self, query, depth):
        units = SEARCH_COST[depth]
        call, seconds = await self.begin("search", query, units, depth)
        if call is None:
            return None
        try:
            # Apply a transport timeout without WebRouter's latency-estimate admission rule.
            with track_attempts(call, self.observer(call)):
                async with asyncio.timeout(seconds):
                    result = await self.router.search(query, max_results=10, search_depth=depth, data_apis=False)
        except (WebRouterError, TimeoutError) as error:
            self.error(call, error)
            return None
        self.end(call, "answered", payload=response_payload(result))
        return result.results

    async def extract(self, url):
        call, seconds = await self.begin("extract", url, RENDER_COST)
        if call is None:
            return None
        try:
            with track_attempts(call, self.observer(call)):
                async with asyncio.timeout(seconds):
                    result = await self.router.extract(
                        url, format="markdown", provider_options={"render": True}, data_apis=False
                    )
        except (WebRouterError, TimeoutError) as error:
            self.error(call, error)
            return None
        self.end(call, "answered", payload=response_payload(result))
        return result.documents

    async def research(self):
        query = f"Find evidence for {self.domain} for {', '.join(FIELDS)}. Cite a verbatim supporting sentence for each value."
        call, seconds = await self.begin("research", query, RESEARCH_COST)
        if call is None:
            return
        try:
            with track_attempts(call, self.observer(call)):
                async with asyncio.timeout(seconds):
                    job = await self.router.submit_research(query, output_schema=CLAIM_SCHEMA)
        except (WebRouterError, TimeoutError) as error:
            self.error(call, error)
            return
        self.end(call, "run_started", payload={"job_id": job.job_id})
        if not self.live:
            job.poll_interval = 0.2
            job.poll_max_interval = 0.8
        seconds = max(0, self.deadline - asyncio.get_running_loop().time())
        try:
            with track_attempts(call, self.observer(call)):
                answer = await job.aresult(timeout=seconds if self.live else min(seconds, 25))
        except (WebRouterError, TimeoutError) as error:
            call.response["result_status"] = "unavailable"
            call.response["result_http_status"] = getattr(error, "status_code", None)
            return
        call.status = "answered"
        call.response["result"] = response_payload(answer)
        claims = named_claims(answer.raw, answer.structured)
        return [url for _, _, url, _ in claims] + [citation.url for citation in answer.citations]

    async def gather_pages(self, urls):
        frontier = list(urls)
        for _ in range(4):
            current = {}
            for url in frontier:
                key = url_key(url)
                if key is not None:
                    current.setdefault(key, url)
            if not current:
                return
            available = [(key, url) for key, url in current.items() if key not in self.extracted]
            available = available[:self.remaining // RENDER_COST]
            self.extracted.update(key for key, _ in available)
            groups = await asyncio.gather(*(self.extract(url) for _, url in available))
            for (requested, _), group in zip(available, groups, strict=True):
                for page in group or ():
                    key = url_key(page.url)
                    if key is None:
                        continue
                    self.extracted.add(key)
                    self.documents.setdefault(key, page)
                    info = Lineage.read(page.url, header_values(page.content))
                    self.lineage[key] = self.lineage[requested] = info
            frontier = [
                self.lineage[key].original for key in current if key in self.lineage
                and self.lineage[key].original and not self.lineage[key].first_publisher
            ]

    def read_evidence(self):
        self.evidence = PageEvidence(self.domain, self.job.time)
        for key, page in self.documents.items():
            self.evidence.page(page.url, page.content, PROVIDER, lineage=self.lineage[key], origins=self.lineage)

    async def gather(self):
        initial = await self.search(self.domain, "lite")
        if initial is None:
            initial = await self.search(self.domain, "fast")
        await self.gather_pages(page.url for page in initial or ())
        self.read_evidence()
        if self.remaining >= RENDER_COST + 1 and self.evidence.missing():
            profile = await self.search(
                f"{self.domain} {self.company_name} company profile founded headquarters legal name employees", "lite"
            )
            await self.gather_pages(page.url for page in profile or ())
            self.read_evidence()
        if self.remaining >= RENDER_COST + 1 and (
            self.evidence.needs_leadership() or not self.evidence.has_investors() or self.evidence.missing()
        ):
            leadership = await self.search(
                f"{self.domain} {self.company_name} leadership CEO CFO COO CTO funding investors", "lite"
            )
            await self.gather_pages(page.url for page in leadership or ())
            self.read_evidence()
        if (self.evidence.missing() or self.evidence.has_disagreement()) and self.remaining >= RESEARCH_COST + RENDER_COST:
            references = await self.research()
            await self.gather_pages(references or [])
            self.read_evidence()

    async def run(self):
        if self.router is not None:
            await self.gather()
        fields = self.evidence.fields() if self.answered else None
        return BuildRecord(
            time=self.job.time,
            outcome="ready" if self.answered else "failed",
            spent_units=self.spent,
            calls=self.job.calls,
            fields=fields,
            versions=self.evidence.versions(fields) if fields is not None else [],
        )
