"""Browser lifecycle and the contexts that serve spider requests."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from typing import Any

from loguru import logger
from patchright.async_api import (
    Browser,
    BrowserContext,
    Page,
    async_playwright,
)

from simple_rpc.fetch import RestartNeeded
from simple_rpc.fetch import fetch as fetch_in_page
from simple_rpc.settings import hostname_of, settings


@dataclass
class ContextSlot:
    """One target URL: its own context, its tabs and how to rebuild them."""

    url: str
    tab_count: int
    concurrency: int
    use_proxy: bool
    browser: Browser
    encoding: str = "utf-8"
    context: BrowserContext | None = None
    pages: list[Page] = field(default_factory=list)
    generation: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _cursor: int = 0
    _in_flight: asyncio.Semaphore = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._in_flight = asyncio.Semaphore(self.concurrency)

    @property
    def hostname(self) -> str:
        return hostname_of(self.url)

    def is_alive(self) -> bool:
        return any(not page.is_closed() for page in self.pages)

    async def revive(self) -> bool:
        """Ensures the slot has a live tab, rebuilding it once if needed."""
        if not self.is_alive():
            await self.restart(self.generation, "slot has no live tab")
        return self.is_alive()

    async def fetch(self, request: dict) -> Any:
        """Serves one request on a live tab, retiring the context on failure.

        At most `concurrency` requests run at once; the rest wait up to
        `RPC_CONNECT_TIMEOUT` for a free turn. If all tabs disappear while a
        request is waiting, that request fails instead of reconnecting them.
        """
        await asyncio.wait_for(self._in_flight.acquire(), settings.connect_timeout)
        generation = self.generation
        try:
            page = self._next_page()
            if page is None:
                raise RuntimeError(f"no live tab for '{self.hostname}'")
            return await fetch_in_page(
                page, request, settings.fetch_timeout, encoding=self.encoding
            )
        except RestartNeeded as unhealthy:
            await self.retire(generation, unhealthy.reason)
            if unhealthy.result is None:
                raise
            return unhealthy.result
        finally:
            self._in_flight.release()

    def _next_page(self) -> Page | None:
        """Hands out the next live tab, round-robin across the slot."""
        live = [page for page in self.pages if not page.is_closed()]
        if not live:
            return None
        self._cursor += 1
        return live[self._cursor % len(live)]

    async def open(self) -> None:
        """Creates the context and opens `tab_count` tabs on the URL."""
        context = self.context = await self.browser.new_context(
            bypass_csp=True,
            proxy=settings.proxy_settings if self.use_proxy else None,
        )
        try:
            async with asyncio.TaskGroup() as group:
                tasks = [
                    group.create_task(self._open_tab(context))
                    for _ in range(self.tab_count)
                ]
            opened = [task.result() for task in tasks]
        except BaseException:
            await self._discard()
            raise
        self.pages = [page for page in opened if page is not None]
        if not self.pages:
            await self._discard()
            logger.warning(
                f"slot '{self.hostname}' opened no tab; the next request retries"
            )
            return
        logger.info(
            f"slot ready: {self.url} — {len(self.pages)} tab(s) "
            f"serving '{self.hostname}'"
        )

    async def restart(self, generation: int, reason: str) -> None:
        """Rebuilds the context unless a concurrent failure already did.

        A generation older than the current one means the context the caller
        failed on is already gone, so the restart collapses into a no-op.
        """
        async with self.lock:
            if self.generation != generation:
                logger.info(f"slot '{self.hostname}' already restarted, reusing it")
                return

            logger.warning(f"restarting slot '{self.hostname}': {reason}")
            try:
                await self._discard()
                await self.open()
            finally:
                self.generation += 1

    async def retire(self, generation: int, reason: str) -> None:
        """Drops the context after an unhealthy outcome without rebuilding it."""
        if self.generation != generation or self.lock.locked():
            return
        async with self.lock:
            if self.generation != generation:
                return
            logger.warning(f"retiring slot '{self.hostname}': {reason}")
            self.generation += 1
            await self._discard()

    async def _discard(self) -> None:
        """Closes the context, ignoring one that is already gone."""
        context, self.context, self.pages = self.context, None, []
        if context is None:
            return
        try:
            await context.close()
        except Exception as error:  # noqa: BLE001 - teardown must not raise
            logger.warning(f"closing context '{self.hostname}' failed: {error}")

    async def _open_tab(self, context: BrowserContext) -> Page | None:
        try:
            page = await context.new_page()
        except Exception as error:  # noqa: BLE001 - one dead tab must not stop the rest
            logger.error(f"tab failed: {self.url} — {error}")
            return None
        if settings.browser_log:
            page.on("console", lambda m: logger.info(f"[browser:{m.type}] {m.text}"))
            page.on("pageerror", lambda e: logger.info(f"[browser:error] {e}"))

        logger.info(f"opening tab → {self.url}")
        try:
            await page.goto(self.url, wait_until="domcontentloaded")
        except Exception as error:  # noqa: BLE001 - one dead tab must not stop the rest
            logger.error(f"tab failed: {self.url} — {error}")
            with contextlib.suppress(Exception):
                await page.close()
            return None

        page.on("close", lambda _: self._on_page_closed(page))
        return page

    def _on_page_closed(self, page: Page) -> None:
        """Drops a closed tab; a slot with none left is rebuilt on next use.

        Pages from a discarded context can deliver close events later; those
        pages are no longer in `pages`, so removing them is a no-op.
        """
        if page in self.pages:
            self.pages.remove(page)
        if not self.pages:
            logger.info(f"slot '{self.hostname}' has no tabs left")


class BrowserManager:
    """Owns the browser process and the slots that serve each target."""

    def __init__(self) -> None:
        self._slots: dict[str, ContextSlot] = {}
        self._stack = contextlib.AsyncExitStack()

    async def start(self) -> None:
        """Launches the browser and opens every configured target."""
        if not settings.targets:
            raise ValueError(
                "no targets configured — write simple-rpc.toml (see "
                "simple-rpc.example.toml), or set RPC_TARGETS"
            )

        playwright = await self._stack.enter_async_context(async_playwright())
        browser = await self._stack.enter_async_context(
            await playwright.chromium.launch(headless=settings.headless)
        )
        slots = [
            ContextSlot(
                target.url,
                target.tab_count,
                target.concurrency,
                target.use_proxy,
                browser,
                encoding=target.encoding,
            )
            for target in settings.targets
        ]
        self._slots = {slot.hostname: slot for slot in slots}

        await asyncio.gather(*(slot.open() for slot in slots))

        ready = sum(slot.is_alive() for slot in slots)
        tabs = sum(len(slot.pages) for slot in slots)
        logger.info(
            f"{ready}/{len(slots)} target(s) ready, "
            f"{tabs} tab(s) open, waiting for requests..."
        )

    async def slot_for(self, url: str) -> ContextSlot | None:
        """Returns the slot serving `url`, rebuilding it first if it is down."""
        hostname = hostname_of(url)
        slot = self._slots.get(hostname)
        if slot is None:
            logger.warning(f"no target configured for '{hostname}'")
            return None
        return slot if await slot.revive() else None

    async def close(self) -> None:
        """Closes the browser and releases Playwright."""
        await self._stack.aclose()
