"""Back off exact duplicate Nimble requests at WebRouter's HTTP transport."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import os
from weakref import WeakValueDictionary

import httpx
from nimble_python import AsyncNimble
from web_router import AsyncWebRouter


ATTEMPTS = ContextVar("provider_attempts", default=None)


@contextmanager
def track_attempts(call, observer):
    token = ATTEMPTS.set((call.attempts, observer))
    try:
        yield
    finally:
        ATTEMPTS.reset(token)


class RateLimitedTransport(httpx.AsyncBaseTransport):
    """Receive and retry only 429s. SDK and router retries remain disabled."""

    def __init__(self):
        self.transport = httpx.AsyncHTTPTransport(
            limits=httpx.Limits(max_connections=256, max_keepalive_connections=64)
        )
        self.locks = WeakValueDictionary()
        self.next_attempt = {}

    async def handle_async_request(self, request):
        loop = asyncio.get_running_loop()
        now = loop.time()
        self.next_attempt = {key: until for key, until in self.next_attempt.items() if until > now}
        identity = request.method, request.url, sha256(await request.aread()).digest()
        lock = self.locks.get(identity)
        if lock is None:
            lock = asyncio.Lock()
            self.locks[identity] = lock
        tracking = ATTEMPTS.get()
        async with lock:
            for index in range(4):
                due = self.next_attempt.get(identity, 0)
                if due > loop.time():
                    await asyncio.sleep(due - loop.time())
                if tracking is not None:
                    tracking[1](request.method, "send", None)
                try:
                    response = await self.transport.handle_async_request(request)
                except httpx.TransportError:
                    if tracking is not None:
                        tracking[0].append(None)
                        tracking[1](request.method, "response", None)
                    raise
                if tracking is not None:
                    tracking[0].append(response.status_code)
                    tracking[1](request.method, "response", response.status_code)
                if response.status_code != 429:
                    self.next_attempt.pop(identity, None)
                    return response
                self.next_attempt[identity] = loop.time() + 1.02
                if index == 3:
                    return response
                await response.aclose()

    async def aclose(self):
        await self.transport.aclose()


class NimbleRouter(AsyncWebRouter):
    def __init__(self, *, live):
        timeout = 55 if live else 8
        self.sdk = AsyncNimble(
            api_key=os.environ["NIMBLE_API_KEY"],
            base_url=os.environ.get("NIMBLE_BASE_URL") or None,
            timeout=timeout,
            max_retries=0,
            http_client=httpx.AsyncClient(transport=RateLimitedTransport(), timeout=timeout),
        )
        super().__init__(
            "nimble",
            provider_config={"nimble": {"async_client": self.sdk}},
            hop_timeout=False,
            timeout_cooldown=False,
        )

    async def aclose(self):
        try:
            await super().aclose()
        finally:
            await self.sdk.close()
