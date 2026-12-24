# simple-rpc

A minimal WebSocket RPC prototype that runs HTTP requests or custom JavaScript
inside real browser tabs. Not intended as a hardened production service.

## Run

```bash
uv sync
uv run patchright install chromium

cp simple-rpc.example.toml simple-rpc.toml
cp .env.example .env   # optional: secrets and overrides
uv run simple-rpc
```

The broker listens on `127.0.0.1:8765` by default. Configure targets in `simple-rpc.toml`; `RPC_*` environment variables
or `.env` override settings. `RPC_CONFIG` selects another TOML file and must be
set in the process environment. Binding a non-loopback address requires
`RPC_AUTH_TOKEN`. The broker does not terminate TLS.

## Targets

```toml
[[targets]]
url = "https://example.com"
tab_count = 2       # tabs to open (default 1)
concurrency = 2     # concurrent requests per target (default 1)

[[targets]]
url = "https://another.example.com"
use_proxy = true    # use RPC_PROXY
encoding = "utf-8"  # response body encoding, overridable per request
```

Each target has its own browser context; its tabs share cookies and proxy.
Hostnames must be unique. If any target uses a proxy, set
`RPC_PROXY=http://user:pass@host:port`.

## Usage

Each connection sends one JSON frame and receives one JSON reply. A request has
`url`, plus optional `method`, `headers`, `body` and `encoding`. `url` selects
the target by hostname.

```python
import asyncio
import json

import websockets


async def main():
    async with websockets.connect("ws://127.0.0.1:8765") as ws:
        await ws.send(json.dumps({
            "url": "https://example.com/",
            "method": "GET",
            "headers": {},
        }))
        print(await ws.recv())


asyncio.run(main())
```

A fetch reply is `{"status", "url", "redirected", "headers", "body"}` or
`{"error": "..."}`. Network errors, timeouts, 403/429 responses and redirects
to another host retire the target's context; the next request rebuilds it.
In-flight requests can fail and are not retried. With `RPC_AUTH_TOKEN`, add an
`Authorization: Bearer <token>` header to the WebSocket handshake.

## Custom JavaScript

```json
{
  "url": "https://example.com/",
  "js": "async (req) => window.__encrypt(req.data)",
  "data": {"foo": "bar"}
}
```

`url` selects the target but is not fetched. The `js` function runs in the tab's
main world with the remaining request object as its argument and must return a
JSON-serializable value. Errors and timeouts return `{"error": "..."}` without
retiring the context. `RPC_FETCH_TIMEOUT` bounds how long the broker waits;
timing out does not stop code already running in the page.

## Docker

```bash
docker build -t simple-rpc .
docker run -p 127.0.0.1:8765:8765 \
  -e RPC_AUTH_TOKEN=change-me \
  -v "$PWD/simple-rpc.toml:/app/simple-rpc.toml:ro" \
  simple-rpc
```

The container binds `0.0.0.0`, so `RPC_AUTH_TOKEN` is required. Pass
`RPC_TARGETS` as JSON to configure targets without mounting a file. Optional
noVNC is on port 6080 and enabled only when `RPC_VNC_PASSWORD` is set; publish
it on loopback only.
