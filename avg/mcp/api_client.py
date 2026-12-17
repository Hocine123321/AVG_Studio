"""How MCP tools reach the studio: through its own HTTP API, never its internals.

Tools are thin adapters over the REST API the UI already uses, so there is one
source of truth - a bug fixed in a route is fixed for agents too, and the
authorization the API enforces still applies. Calls go over loopback with the
app's session token; the agent's own credential never leaves the MCP layer.

The MCP listener runs on its own event loop in its own thread, so the
`httpx.AsyncClient` is created lazily, inside whichever loop first uses it
(an `AsyncClient` must not be shared across loops).

`public()` is the filter every payload passes through on the way out:
filesystem paths and credential-like values do not cross the agent boundary.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx

_SECRETISH = re.compile(r"key|token|secret|password|authorization|credential", re.IGNORECASE)
#: Keys that hold a place on this machine's disk. Agents address things by id, never by path.
_PATHY = frozenset({"folder", "path", "paths", "output_root", "project_folder", "log_path", "master_output", "file", "filename"})


class ApiError(Exception):
    """The studio API refused or failed a request."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


def public(value: Any) -> Any:
    """A copy of `value` safe to hand to an agent: no disk paths, no credentials."""
    if isinstance(value, dict):
        return {
            k: "[hidden]" if _SECRETISH.search(str(k)) else public(v)
            for k, v in value.items()
            if str(k) not in _PATHY
        }
    if isinstance(value, list):
        return [public(v) for v in value]
    return value


class StudioApi:
    def __init__(
        self, base_url: str, token: str, *, transport: httpx.AsyncBaseTransport | None = None, timeout: float = 60.0
    ) -> None:
        self._base_url = base_url
        self._token = token
        self._transport = transport
        self._timeout = timeout
        self._client: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def _get_client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None or self._loop is not loop:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                headers={"X-AVG-Token": self._token},
                transport=self._transport,
                timeout=self._timeout,
            )
            self._loop = loop
        return self._client

    async def request(self, method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None) -> Any:
        try:
            response = await self._get_client().request(method, path, params=params, json=json)
        except httpx.HTTPError as exc:
            raise ApiError(0, f"could not reach the studio: {type(exc).__name__}") from exc
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", response.text)
            except ValueError:
                detail = response.text
            raise ApiError(response.status_code, str(detail)[:500])
        return response.json() if response.content else None

    async def get(self, path: str, **params: Any) -> Any:
        return await self.request("GET", path, params=params or None)

    async def post(self, path: str, body: Any = None) -> Any:
        return await self.request("POST", path, json=body)

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
