"""The in-page fetch, and the verdict on whether its outcome is healthy."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from patchright.async_api import Page

from simple_rpc.settings import hostname_of

_FETCH_JS = (Path(__file__).parent / "fetch.js").read_text(encoding="utf-8")

# Response statuses that retire the slot: access denied or rate limited.
_BLOCKED_STATUSES = (403, 429)

Verify = Callable[["dict | BaseException", str], "str | None"]


class RestartNeeded(Exception):
    """Signals that the slot's context should be retired.

    Carries the reply when there was one: a blocked response is still the
    spider's answer, so raising must not be what loses it.
    """

    def __init__(self, reason: str, result: dict | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.result = result


def base_verify(outcome: dict | BaseException, url: str) -> str | None:
    """Reports why the slot is unhealthy, or None if the outcome is acceptable."""
    if isinstance(outcome, BaseException):
        return f"request failed: {outcome!r}"

    if (status := outcome.get("status")) in _BLOCKED_STATUSES:
        return f"status {status}"
    if outcome.get("redirected") and hostname_of(outcome.get("url", "")) != hostname_of(
        url
    ):
        return f"redirected off-site to {outcome.get('url')}"
    return None


async def fetch(
    page: Page,
    request: dict,
    timeout: float,
    verify: Verify = base_verify,
    encoding: str = "utf-8",
) -> Any:
    """Replays one request in the tab, or runs its `js` there instead."""
    if "js" in request:
        return await evaluate(page, request, timeout)

    payload = {
        "url": request.get("url", ""),
        "method": request.get("method") or "GET",
        "headers": request.get("headers"),
        "body": request.get("body"),
        "encoding": str(request.get("encoding") or encoding),
    }
    try:
        result = await asyncio.wait_for(page.evaluate(_FETCH_JS, payload), timeout)
    except Exception as error:
        if reason := verify(error, payload["url"]):
            raise RestartNeeded(reason) from error
        raise

    if reason := verify(result, payload["url"]):
        raise RestartNeeded(reason, result)
    return result


async def evaluate(page: Page, request: dict, timeout: float) -> Any:
    """Runs the caller's JS in the tab and returns its value."""
    script = request["js"]
    payload = {key: value for key, value in request.items() if key != "js"}
    try:
        return await asyncio.wait_for(
            page.evaluate(script, payload, isolated_context=False), timeout
        )
    except TimeoutError as error:
        raise RuntimeError(f"script timed out after {timeout}s") from error
