"""Nimble collection through WebRouter and per-build unit accounting."""

import asyncio
from contextvars import ContextVar
import hashlib
import logging
import os
from urllib.parse import urlsplit

import httpx
from nimble_python import AsyncNimble
from web_router import AsyncWebRouter, ExtractFailedError, ProviderError, WebRouterError

from evidence import Evidence, FIELDS, PHRASES, Source
from state import BUILD_BUDGET


logger = logging.getLogger(__name__)
RENDER_COST = 3
CLAIM_PAGE_RESERVE = 6 * RENDER_COST
INTEGER_FIELDS = {"founded_year", "funding_total"}
PROFILE_QUERY_FIELDS = ("legal_name", "hq_city", "ceo", "founded_year")
OPERATIONS_QUERY_FIELDS = ("headcount_range", "funding_total")
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        field: {"type": ["integer" if field in INTEGER_FIELDS else "string", "null"]}
        for field in FIELDS
    },
    "required": list(FIELDS),
}

MOCK_DEADLINE = ContextVar("mock_deadline", default=None)


class Deadline:
    def __init__(self, timer):
        self.timer = timer
        self.wait_until = 0.0

    def allow_wait(self, now, until):
        additional = until - max(now, self.wait_until)
        if additional > 0:
            self.timer.reschedule(self.timer.when() + additional)
            self.wait_until = until


class RateLimitedTransport(httpx.AsyncBaseTransport):
    """Honor Nimble's 429 window at the SDK transport, including research polls."""

    def __init__(self):
        self.transport = httpx.AsyncHTTPTransport(retries=0)
        self.cooldowns = {}

    async def handle_async_request(self, request):
        body = await request.aread()
        key = (request.method, str(request.url), hashlib.sha256(body).digest())
        loop = asyncio.get_running_loop()
        for attempt in range(4):
            while (until := self.cooldowns.get(key, 0)) > (now := loop.time()):
                deadline = MOCK_DEADLINE.get()
                if deadline is not None:
                    deadline.allow_wait(now, until)
                await asyncio.sleep(until - now)
            self.cooldowns.pop(key, None)
            sent = httpx.Request(request.method, request.url, headers=request.headers,
                                 content=body, extensions=request.extensions)
            response = await self.transport.handle_async_request(sent)
            if response.status_code != 429:
                return response
            now = loop.time()
            self.cooldowns = {request_key: limit for request_key, limit in self.cooldowns.items() if limit > now}
            self.cooldowns[key] = now + 1.05
            if attempt == 3:
                return response
            await response.aclose()

    async def aclose(self):
        await self.transport.aclose()


class Build:
    def __init__(self, domain, started_at):
        self.domain = domain
        self.started_at = started_at
        self.spent = 0
        self.pending = 0
        self.succeeded = False
        self.task = None
        self.evidence = Evidence(domain)

    def cancel(self):
        self.task.cancel()

    def remaining(self):
        return BUILD_BUDGET - self.spent - self.pending

    async def call(self, cost, call):
        if cost > self.remaining():
            return None
        self.pending += cost
        charged = cost
        try:
            result = await call()
        except ExtractFailedError:
            # A response saying no page was obtained is itself a successful provider call.
            self.succeeded = True
            return None
        except (WebRouterError, TimeoutError) as error:
            status = error.status_code if isinstance(error, ProviderError) else None
            if status is not None:
                charged = 0
            return None
        except Exception as error:
            # Never write provider response bodies, request headers or secrets to logs.
            logger.warning("Provider response could not be processed (%s).", type(error).__name__)
            return None
        else:
            self.succeeded = True
            return result
        finally:
            self.pending -= cost
            self.spent += charged


class Research:
    def __init__(self):
        host = urlsplit(os.getenv("NIMBLE_BASE_URL") or "https://sdk.nimbleway.com").hostname
        self.live = host == "sdk.nimbleway.com"
        self.timeout = 45 if self.live else 4
        self.router = None
        self.client = None

    async def run(self, build):
        if not os.getenv("NIMBLE_API_KEY"):
            return
        if self.router is None:
            http = httpx.AsyncClient(transport=RateLimitedTransport(), trust_env=False)
            self.client = AsyncNimble(http_client=http, max_retries=0, timeout=self.timeout)
            self.router = AsyncWebRouter(
                "nimble", provider_config={"nimble": {"async_client": self.client}}
            )

        try:
            async with asyncio.timeout(285 if self.live else 9.5) as timer:
                token = MOCK_DEADLINE.set(None if self.live else Deadline(timer))
                try:
                    await self.collect(build)
                finally:
                    MOCK_DEADLINE.reset(token)
        except TimeoutError:
            pass

    async def close(self):
        if self.router:
            await self.router.aclose()
        if self.client:
            await self.client.close()

    async def search(self, build, query):
        return await build.call(1, lambda: self.router.search(
            query, search_depth="lite", max_results=10, data_apis=False,
        ))

    async def exact_search(self, build):
        reply = await self.search(build, build.domain)
        if reply is not None:
            return reply
        # Retry only after the first call ends without a successful reply.
        return await self.search(build, build.domain)

    async def collect(self, build):
        async with asyncio.TaskGroup() as group:
            primary = group.create_task(self.exact_search(build))
            profile = group.create_task(self.search(build, company_query(build.domain, PROFILE_QUERY_FIELDS)))
            operations = group.create_task(self.search(build, company_query(build.domain, OPERATIONS_QUERY_FIELDS)))
            claims = group.create_task(self.gather_claims(build))
            discovered = {}
            for task in (primary, profile, operations):
                answer = await task
                if answer is not None:
                    for result in answer.results:
                        if valid_web_url(result.url):
                            discovered.setdefault(result.url, result.title or None)
            processed = set()
            if not claims.done():
                # Gather useful search evidence while research polls. Reserve enough
                # units for one independently rendered citation page per requested field.
                early_limit = max(0, (build.remaining() - CLAIM_PAGE_RESERVE) // RENDER_COST)
                early = list(discovered.items())[:early_limit]
                processed = {url for url, _ in early}
                await self.render_pages(build, early)

        # Read claim-cited pages even when the provider's excerpt was unsupported.
        urls = {**discovered, **claims.result()}
        ordered = dict.fromkeys((*claims.result(), *discovered))
        await self.render_pages(build, [(url, urls[url]) for url in ordered if url not in processed])

    async def render_pages(self, build, pending):
        while pending and (affordable := build.remaining() // RENDER_COST):
            batch, pending = pending[:affordable], pending[affordable:]
            async with asyncio.TaskGroup() as group:
                for url, title in batch:
                    group.create_task(self.extract(build, url, title))

    async def extract(self, build, url, title):
        reply = await build.call(RENDER_COST, lambda: self.router.extract(
            url, format="markdown", data_apis=False, provider_options={"render": True},
        ))
        if reply is not None:
            for document in reply.documents:
                build.evidence.add_page(Source(
                    document.url, document.content, reply.provider,
                    title if document.url == url else None, "extract",
                ))

    async def gather_claims(self, build):
        query = (
            f"Research the company operating at {build.domain}. Report its registered legal name, "
            "headquarters city, current CEO, founding year, headcount range and total equity "
            "funding in whole US dollars. Supply source URLs and exact supporting excerpts. "
            "Leave unsupported fields null and exclude namesakes."
        )
        job = await build.call(
            25, lambda: self.router.submit_research(query, output_schema=OUTPUT_SCHEMA)
        )
        if job is None:
            return {}
        try:
            reply = await job.aresult(timeout=None)
        except WebRouterError:
            return {}
        return collect_claims(build.evidence, reply)


def company_query(domain, fields):
    phrases = " ".join(phrase for field in fields for phrase in PHRASES[field])
    return f"{domain} company {phrases}"


def collect_claims(evidence, reply):
    if not isinstance(reply.structured, dict):
        return {}
    urls = {}
    for citation in reply.citations:
        path = citation.field or ""
        field = path.lstrip("$./").split(".")[0].split("/")[0]
        if field not in FIELDS or not valid_web_url(citation.url):
            continue
        urls.setdefault(citation.url, citation.title or None)
        value = reply.structured.get(field)
        if isinstance(value, dict):
            value = value.get("value")
        excerpts = citation.extra.get("excerpts") or [citation.snippet]
        for excerpt in excerpts:
            if isinstance(excerpt, str):
                evidence.add_claim(
                    field, value, Source(citation.url, excerpt, reply.provider, citation.title or None)
                )

    for field in FIELDS:
        claim = reply.structured.get(field)
        if not isinstance(claim, dict):
            continue
        citations = claim.get("citations", [])
        if isinstance(claim.get("citation"), dict):
            citations = [claim["citation"], *citations] if isinstance(citations, list) else [claim["citation"]]
        if not isinstance(citations, list):
            continue
        for citation in citations:
            if not isinstance(citation, dict):
                continue
            url, excerpt = citation.get("url"), citation.get("excerpt")
            if isinstance(url, str) and valid_web_url(url):
                title = citation.get("title")
                title = title if isinstance(title, str) else None
                urls.setdefault(url, title)
                if isinstance(excerpt, str):
                    evidence.add_claim(field, claim.get("value"), Source(url, excerpt, reply.provider, title))
    return urls


def valid_web_url(url):
    try:
        parsed = urlsplit(url)
        return parsed.scheme in ("http", "https") and bool(parsed.hostname)
    except ValueError:
        return False
