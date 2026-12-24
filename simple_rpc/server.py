"""WebSocket broker: accepts spider requests and replays them inside a tab."""

from __future__ import annotations

import contextlib
import hmac
import json
from collections.abc import AsyncIterator
from typing import Any

import websockets
from loguru import logger

from simple_rpc.browser import BrowserManager
from simple_rpc.settings import settings

# websockets exposes different connection classes across versions; this
# annotation stays loose because the broker only uses a few connection methods.
WebSocketConn = Any


def _header(websocket: WebSocketConn, name: str) -> str | None:
    request = getattr(websocket, "request", None)
    headers = getattr(request, "headers", None)
    if headers is None:
        headers = getattr(websocket, "request_headers", None)
    if headers is None:
        return None
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value if isinstance(value, str) else None
    return None


class RpcServer:
    """Serves spiders by routing each request to the tab of its hostname."""

    def __init__(self, browser: BrowserManager) -> None:
        self._browser = browser

    @contextlib.asynccontextmanager
    async def serving(self) -> AsyncIterator[None]:
        """Runs the WebSocket listener for the duration of the block."""
        host, port = settings.bind_host, settings.port
        async with websockets.serve(
            self._handle, host, port, max_size=settings.max_size
        ):
            logger.info(f"RPC server listening on {host}:{port}")
            yield

    @staticmethod
    def _authorized(websocket: WebSocketConn) -> bool:
        expected = settings.auth_token
        if not expected:
            return True
        header = _header(websocket, "Authorization")
        if not header:
            return False
        scheme, _, token = header.partition(" ")
        return scheme.lower() == "bearer" and hmac.compare_digest(
            token.encode(), expected.encode()
        )

    async def _handle(self, websocket: WebSocketConn) -> None:
        """Reads one request frame, routes it to a slot, and sends the reply."""
        if not self._authorized(websocket):
            logger.warning("rejected unauthorized WebSocket connection")
            try:
                await websocket.close(code=1008, reason="unauthorized")
            except websockets.exceptions.ConnectionClosed:
                pass
            return

        try:
            request = json.loads(await websocket.recv())
            if not isinstance(request, dict):
                raise ValueError("request must be a JSON object")
            url = request.get("url", "")
            if not isinstance(url, str):
                raise ValueError("url must be a string")
            if "js" in request and not isinstance(request["js"], str):
                raise ValueError("js must be a string")
        except Exception as error:  # noqa: BLE001 - any bad frame ends the conn
            logger.warning(f"bad handshake: {error}")
            await self._reply(websocket, {"error": f"bad handshake: {error}"})
            return

        # Rebuilds the slot when its tabs are down, so a target that lost them
        # to an outage recovers here rather than failing every later request.
        try:
            slot = await self._browser.slot_for(url)
        except Exception as error:  # noqa: BLE001 - spiders get the message
            logger.warning(f"slot for '{url}' failed: {error}")
            await self._reply(websocket, {"error": str(error)})
            return
        if slot is None:
            await self._reply(websocket, {"error": f"no tab open for '{url}'"})
            return

        try:
            result = await slot.fetch(request)
        except TimeoutError:
            # Fetch timeouts are wrapped as RestartNeeded; only the wait for a
            # free concurrency slot raises TimeoutError here.
            await self._reply(websocket, {"error": "timed out waiting for a free tab"})
        except Exception as error:  # noqa: BLE001 - spiders get the message
            await self._reply(websocket, {"error": str(error)})
        else:
            await self._reply(websocket, result)

    @staticmethod
    async def _reply(websocket: WebSocketConn, payload: Any) -> None:
        """Sends a reply, tolerating a client that already went away."""
        try:
            await websocket.send(json.dumps(payload))
        except websockets.exceptions.ConnectionClosed:
            detail = payload.get("error", "ok") if isinstance(payload, dict) else "ok"
            logger.info(
                f"connection was closed before reply: {detail}"
            )
