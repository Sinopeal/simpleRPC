from __future__ import annotations

import asyncio
import sys

from loguru import logger

from simple_rpc.browser import BrowserManager
from simple_rpc.server import RpcServer
from simple_rpc.settings import settings


async def serve() -> None:
    browser = BrowserManager()
    server = RpcServer(browser)
    try:
        await browser.start()  # Bind the port after attempting the initial tabs.
        async with server.serving():
            await asyncio.Future()  # Serve until cancelled.
    finally:
        await browser.close()


def main() -> int:
    logger.remove()
    logger.add(sys.stdout, level=settings.log_level)
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        logger.info("shutting down")
    return 0
