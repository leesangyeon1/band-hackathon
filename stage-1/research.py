"""Nimble collection through WebRouter and per-build unit accounting."""

import asyncio
import logging
import os
from urllib.parse import urlsplit

from web_router import AsyncWebRouter, ExtractFailedError, ProviderError, WebRouterError

from evidence import Evidence, FIELDS, PHRASES, Source


logger = logging.getLogger(__name__)
BUILD_BUDGET = 80
SEARCH_PRICES = {"lite": 1, "fast": 5, "deep": 15}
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

    async def call(self, cost, call):
        if self.spent + self.pending + cost > BUILD_BUDGET:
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

    async def run(self, build):
        if not os.getenv("NIMBLE_API_KEY"):
            return
        if self.router is None:
            self.router = AsyncWebRouter(
                "nimble", provider_config={"nimble": {"max_retries": 0, "timeout": self.timeout}}
            )

        try:
            async with asyncio.timeout(285 if self.live else 9.5):
                async with asyncio.TaskGroup() as group:
                    group.create_task(self.gather_pages(build))
                    group.create_task(self.gather_claims(build))
        except TimeoutError:
            pass

    async def close(self):
        if self.router:
            await self.router.aclose()

    async def search(self, build, query, depth):
        async def search():
            # Use wall time here. WebRouter's deadline budget can skip a provider
            # based on its estimated latency before making any network request.
            async with asyncio.timeout(self.timeout):
                return await self.router.search(
                    query, search_depth=depth, max_results=10, data_apis=False
                )

        return await build.call(SEARCH_PRICES[depth], search)

    async def exact_search(self, build):
        reply = await self.search(build, build.domain, "deep")
        if reply is not None:
            return reply, "deep"
        # Retry only after the first call ends without a successful reply.
        return await self.search(build, build.domain, "lite"), "lite"

    async def gather_pages(self, build):
        exact, profile, operations = await asyncio.gather(
            self.exact_search(build),
            self.search(build, company_query(build.domain, PROFILE_QUERY_FIELDS), "lite"),
            self.search(build, company_query(build.domain, OPERATIONS_QUERY_FIELDS), "lite"),
        )
        primary, primary_depth = exact
        full_page_urls = set()
        urls = {}
        for answer, depth in ((primary, primary_depth), (profile, "lite"), (operations, "lite")):
            if answer is None:
                continue
            if depth == "deep":
                for item in (answer.raw or {}).get("results", []):
                    url, text = item.get("url"), item.get("content")
                    if isinstance(url, str) and url and isinstance(text, str) and text:
                        title = item.get("title")
                        build.evidence.add_page(Source(
                            url, text, answer.provider, title if isinstance(title, str) else None,
                        ))
                        full_page_urls.add(url)
            for result in answer.results:
                if result.url and not urls.get(result.url):
                    urls[result.url] = result.title or None

        # A mock or live result may repeat a URL across queries. Each remaining URL
        # is requested once and accounted on its own, including refusals and no-page replies.
        async with asyncio.TaskGroup() as group:
            for url in urls.keys() - full_page_urls:
                group.create_task(self.extract(build, url, urls[url]))

    async def extract(self, build, url, title):
        async def extract():
            async with asyncio.timeout(self.timeout):
                return await self.router.extract(url, format="markdown", data_apis=False)

        reply = await build.call(1, extract)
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
            return
        try:
            reply = await job.aresult(timeout=220 if self.live else 8)
        except WebRouterError:
            return
        collect_claims(build.evidence, reply)


def company_query(domain, fields):
    phrases = " ".join(phrase for field in fields for phrase in PHRASES[field])
    return f"{domain} company {phrases}"


def collect_claims(evidence, reply):
    if not isinstance(reply.structured, dict):
        return
    for citation in reply.citations:
        path = citation.field or ""
        field = path.lstrip("$./").split(".")[0].split("/")[0]
        if field not in FIELDS:
            continue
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
            if isinstance(url, str) and isinstance(excerpt, str):
                title = citation.get("title")
                evidence.add_claim(field, claim.get("value"), Source(
                    url, excerpt, reply.provider, title if isinstance(title, str) else None,
                ))
