"""Asynchronous Nimble research with a per-build ledger and budget."""

import asyncio
import os
import re
from urllib.parse import urlsplit

from pydantic_core import to_jsonable_python
from web_router import AsyncWebRouter, BudgetExceededError, ConfigurationError, ExtractFailedError, WebRouterError

from state import BuildRecord, ResearchCall
from support import Evidence, FIELDS


PROVIDER = "nimble"
BUDGET = 80
RESEARCH_COST = 25
SEARCH_COST = {"lite": 1, "fast": 5, "deep": 15}
TOPICS = {
    "legal_name": "legal name company registry registered entity",
    "hq_city": "headquarters location head office",
    "ceo": "CEO chief executive leadership team",
    "founded_year": "founded founding company history",
    "headcount_range": "employees headcount staff",
    "funding_total": "total funding equity investment raised",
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
    return AsyncWebRouter(
        PROVIDER,
        provider_config={PROVIDER: {"timeout": 60 if is_live_provider() else 8, "max_retries": 0}},
        hop_timeout=False,
        timeout_cooldown=False,
    )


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


def dictionary(value):
    return value if isinstance(value, dict) else {}


def citations(value):
    if isinstance(value, dict):
        return [value]
    return value if isinstance(value, list) else []


class Build:
    def __init__(self, router, domain, timestamp, received):
        self.router = router
        self.domain = domain
        self.timestamp = timestamp
        self.deadline = received + 292
        self.live = is_live_provider()
        self.evidence = Evidence(domain)
        self.calls = []
        self.spent = 0
        self.reserved = 0
        self.answered = False
        self.extracted = set()
        self.full_pages = set()
        self.snippets = {}

    @property
    def remaining(self):
        return BUDGET - self.spent - self.reserved

    def call_timeout(self):
        left = self.deadline - asyncio.get_running_loop().time()
        if self.live and left < 30:
            return 0
        return max(0, min(55 if self.live else 8, left))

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
            async with asyncio.timeout(seconds):
                result = await self.router.search(query, max_results=10, search_depth=depth, data_apis=False)
        except (WebRouterError, TimeoutError) as error:
            self.error(call, units, error)
            return None
        self.end(call, units, "answered", payload=response_payload(result))
        return result.results

    async def extract(self, url):
        call, seconds = self.begin("extract", url, 1)
        if call is None:
            return None
        try:
            async with asyncio.timeout(seconds):
                result = await self.router.extract(url, format="markdown", data_apis=False)
        except (WebRouterError, TimeoutError) as error:
            self.error(call, 1, error)
            return None
        self.end(call, 1, "answered", payload=response_payload(result))
        return result.documents

    async def research(self):
        query = f"Find evidence for {self.domain} for {', '.join(FIELDS)}. Cite a verbatim supporting sentence for each value."
        call, seconds = self.begin("research", query, RESEARCH_COST)
        if call is None:
            return
        try:
            async with asyncio.timeout(seconds):
                job = await self.router.submit_research(query, output_schema=CLAIM_SCHEMA)
        except (WebRouterError, TimeoutError) as error:
            self.error(call, RESEARCH_COST, error)
            return
        self.end(call, RESEARCH_COST, "run_started", payload={"job_id": job.job_id})
        if not self.live:
            job.poll_interval = 0.2
            job.poll_max_interval = 0.8
        seconds = self.deadline - asyncio.get_running_loop().time()
        try:
            answer = await job.aresult(timeout=seconds if self.live else min(seconds, 12))
        except (WebRouterError, TimeoutError) as error:
            call.response["result_status"] = "unavailable"
            call.response["result_http_status"] = getattr(error, "status_code", None)
            return
        call.status = "answered"
        call.response["result"] = response_payload(answer)
        self.research_claims(answer)

    def research_claims(self, answer):
        fields = dictionary(answer.structured)
        fields = dictionary(fields.get("fields")) or fields
        for field in FIELDS:
            entry = dictionary(fields.get(field))
            for citation in citations(entry.get("citation")) + citations(entry.get("citations")):
                if isinstance(citation, dict):
                    self.evidence.claim(field, entry.get("value"), citation.get("url"), citation.get("excerpt"), PROVIDER)
        for raw in answer.raw or []:
            claims = dictionary(dictionary(raw).get("output")).get("trust")
            for claim in dictionary(claims).get("claims") or []:
                claim = dictionary(claim)
                path = claim.get("path")
                if not isinstance(path, str):
                    continue
                field = next((part for part in re.findall(r"[a-z_]+", path) if part in FIELDS), None)
                if field is None:
                    continue
                value = fields.get(field)
                if isinstance(value, dict):
                    value = value.get("value")
                for citation in citations(claim.get("citations")):
                    if not isinstance(citation, dict):
                        continue
                    for excerpt in citation.get("excerpts") or []:
                        self.evidence.claim(field, value, citation.get("url"), excerpt, PROVIDER)

    def discover(self, results, *, full=False):
        urls = {}
        for page in results:
            key = source_key(page.url)
            if key is None:
                continue
            if full and page.content:
                self.full_pages.add(key)
                self.evidence.page(page.url, page.content, PROVIDER)
            elif page.content:
                self.snippets.setdefault(key, {})[(page.url, page.content)] = None
            if key not in self.extracted and key not in self.full_pages:
                urls.setdefault(key, page.url)
        return list(urls.items())

    async def gather_pages(self, items, limit):
        selected = [(key, url) for key, url in items if key not in self.extracted][:max(0, limit)]
        self.extracted.update(key for key, _ in selected)
        groups = await asyncio.gather(*(self.extract(url) for _, url in selected))
        for (requested_key, _), group in zip(selected, groups, strict=True):
            for page in group or ():
                if not page.content:
                    continue
                self.full_pages.add(requested_key)
                self.full_pages.add(source_key(page.url))
                self.evidence.page(page.url, page.content, PROVIDER)

    def use_unavailable_page_snippets(self):
        for key, results in self.snippets.items():
            if key not in self.full_pages:
                for url, text in results:
                    self.evidence.page(url, text, PROVIDER)

    async def gather(self):
        initial = await self.search(self.domain, "lite")
        if initial is None:
            initial = await self.search(self.domain, "fast")
        pages = self.discover(initial or [])
        await self.gather_pages(pages, min(3, self.remaining))
        if self.evidence.missing():
            await self.gather_pages(pages, self.remaining)
        if not self.evidence.missing():
            return

        targeted = await asyncio.gather(*(
            self.search(f"{self.domain} {TOPICS[field]}", "lite") for field in self.evidence.missing()
        ))
        pages = self.discover(round_robin([result or [] for result in targeted]))
        await self.gather_pages(pages, min(6, self.remaining - RESEARCH_COST))
        if self.evidence.missing():
            await self.gather_pages(pages, self.remaining - RESEARCH_COST)
        self.use_unavailable_page_snippets()
        if not self.evidence.missing():
            return

        await self.research()
        if self.evidence.missing():
            fallback = await self.search(f"{self.domain} company profile and business background", "deep")
            self.discover(fallback or [], full=True)

    async def run(self):
        if self.router is not None:
            await self.gather()
        return BuildRecord(
            time=self.timestamp,
            outcome="ready" if self.answered else "failed",
            spent_units=self.spent,
            calls=self.calls,
            fields=self.evidence.fields() if self.answered else None,
        )
