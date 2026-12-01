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
from lineage import page_lineage, wanted_originals
from state import page_metadata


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
PAID_CALL = ContextVar("paid_call", default=None)


class BudgetExhausted(Exception):
    pass


class PaidCall:
    def __init__(self, build, cost):
        self.build = build
        self.cost = cost
        self.status = None
        self.sent = False

    async def send(self, transport, request):
        self.status = None
        runtime = self.build.runtime
        if not runtime.reserve(self.build, self.cost):
            raise BudgetExhausted()
        self.sent = True
        try:
            response = await transport.handle_async_request(request)
            self.status = response.status_code
            return response
        finally:
            charge = 0 if self.status is not None and self.status >= 400 else self.cost
            runtime.settle(self.build, self.cost, charge)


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
            paid = PAID_CALL.get()
            if paid is None:
                response = await self.transport.handle_async_request(sent)
            else:
                # Each actual transmission is reserved independently. Already
                # received 429s release their reservations before cooldown.
                response = await paid.send(self.transport, sent)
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
    def __init__(self, runtime, domain, started_at, batch_id=None):
        self.runtime = runtime
        self.domain = domain
        self.started_at = started_at
        self.batch_id = batch_id
        self.succeeded = False
        self.task = None
        self.evidence = Evidence(domain)
        self.requested = set()
        self.roots = set()
        self.pages = {}

    def cancel(self):
        self.task.cancel()

    def remaining(self):
        return self.runtime.remaining(self)

    @property
    def spent(self):
        return self.runtime.active[self.domain].spent_units

    async def call(self, cost, call, *, retry_transient=False):
        result, transient = await self.try_call(cost, call)
        if retry_transient and transient:
            result, _ = await self.try_call(cost, call)
        return result

    async def try_call(self, cost, call):
        if cost > self.remaining():
            return None, False
        paid = PaidCall(self, cost)
        token = PAID_CALL.set(paid)
        try:
            result = await call()
        except BudgetExhausted:
            return None, False
        except (WebRouterError, TimeoutError) as error:
            observed = paid.status
            if observed is None and not isinstance(error, ExtractFailedError) and isinstance(error, ProviderError):
                observed = error.status_code
            if observed is not None and observed >= 400:
                return None, observed >= 500
            if isinstance(error, ExtractFailedError) and observed is not None:
                # A provider reply with a classified target failure gives a
                # definitive empty result. An incomplete reply can be retried.
                self.succeeded = True
                return None, all(failure.status_code is None for failure in error.url_failures)
            return None, paid.sent and (observed is None or observed < 400)
        except Exception as error:
            logger.warning("Provider response could not be processed (%s).", type(error).__name__)
            return None, paid.sent and (paid.status is None or paid.status < 400 or paid.status >= 500)
        else:
            self.succeeded = True
            return result, False
        finally:
            PAID_CALL.reset(token)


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

    async def search(self, build, query, *, retry=False):
        return await build.call(1, lambda: self.router.search(
            query, search_depth="lite", max_results=10, data_apis=False,
        ), retry_transient=retry)

    async def exact_search(self, build):
        reply = await self.search(build, build.domain)
        if reply is not None:
            return reply
        # Retry only after the first call ends without a successful reply.
        return await self.search(build, build.domain)

    async def collect(self, build):
        async with asyncio.TaskGroup() as group:
            primary = group.create_task(self.exact_search(build))
            profile = group.create_task(self.search(build, company_query(build.domain, PROFILE_QUERY_FIELDS), retry=True))
            operations = group.create_task(self.search(build, company_query(build.domain, OPERATIONS_QUERY_FIELDS), retry=True))
            claims = group.create_task(self.gather_claims(build)) if build.batch_id is None else None
            discovered = {}
            for task in (primary, profile, operations):
                answer = await task
                if answer is not None:
                    for result in answer.results:
                        if valid_web_url(result.url):
                            discovered.setdefault(result.url, result.title or None)
            if claims is not None and not claims.done():
                # Gather useful search evidence while research polls. Reserve enough
                # units for one independently rendered citation page per requested field.
                early_limit = max(0, (build.remaining() - CLAIM_PAGE_RESERVE) // RENDER_COST)
                early = list(discovered.items())[:early_limit]
                await self.render_pages(build, early, reserve=CLAIM_PAGE_RESERVE)

        # Read claim-cited pages even when the provider's excerpt was unsupported.
        if claims is None:
            # Let budget-constrained batch members obtain useful rendered evidence before
            # reserving the comparatively expensive research startup.
            await self.render_pages(build, list(discovered.items())[:2])
            claim_pages = await self.gather_claims(build) if build.remaining() >= 28 else {}
        else:
            claim_pages = claims.result()
        urls = {**discovered, **claim_pages}
        ordered = dict.fromkeys((*claim_pages, *discovered))
        await self.render_pages(build, [(url, urls[url]) for url in ordered])

    async def render_pages(self, build, pending, reserve=0):
        build.roots.update(url for url, _ in pending)
        while True:
            affordable = (build.remaining() - reserve) // RENDER_COST
            if affordable <= 0:
                return
            originals = wanted_originals(sorted(build.roots), build.pages, build.requested)
            direct = [(url, title) for url, title in pending if url not in build.requested and url not in build.pages]
            batch = (originals or direct)[:min(affordable, 8)]
            if not batch:
                return
            build.requested.update(url for url, _ in batch)
            async with asyncio.TaskGroup() as group:
                for url, title in batch:
                    group.create_task(self.extract(build, url, title))

    async def extract(self, build, url, title):
        reply = await build.call(RENDER_COST, lambda: self.router.extract(
            url, format="markdown", data_apis=False, provider_options={"render": True},
        ), retry_transient=True)
        if reply is not None:
            for document in reply.documents:
                if not valid_web_url(document.url):
                    continue
                build.evidence.add_page(Source(
                    document.url, document.content, reply.provider,
                    title if document.url == url else None, "extract",
                    requested_url=url if document.url != url else None,
                ))
                kind, _ = page_metadata(document.content)
                lineage = page_lineage(document.url, document.content, kind)
                build.pages[document.url] = lineage
                # A provider-resolved URL still publishes the original's representation.
                build.pages.setdefault(url, lineage)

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
