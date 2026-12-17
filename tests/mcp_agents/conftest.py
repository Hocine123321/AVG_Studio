"""A real studio API, a real MCP listener and real credentials, on real loopback ports."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from avg.api.app import create_app
from avg.mcp.agents import AgentStore, UsageLedger
from avg.mcp.api_client import StudioApi
from avg.mcp.audit import AuditLog
from avg.mcp.server import McpListener
from avg.mcp.tools import Deps

SESSION_TOKEN = "ui-session-token-not-an-agent-credential"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class Studio:
    library: Path
    api_port: int
    mcp_port: int
    store: AgentStore
    audit: AuditLog
    ledger: UsageLedger

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.mcp_port}/mcp"

    def agent(self, name: str, scopes: list[str] | None = None, **kw: Any) -> tuple[Any, str]:
        return self.store.create(name, scopes or ["read"], **kw)

    def call(self, token: str, tool: str, args: dict[str, Any] | None = None) -> tuple[bool, Any]:
        """(is_error, payload). Payload is parsed JSON when the tool returned JSON text, else the text."""

        async def go() -> tuple[bool, Any]:
            client = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
            async with streamable_http_client(self.url, http_client=client) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    result = await session.call_tool(tool, args or {})
                    text = result.content[0].text if result.content else ""
                    try:
                        return bool(result.is_error), json.loads(text)
                    except ValueError:
                        return bool(result.is_error), text

        return asyncio.run(go())

    def list_tools(self, token: str) -> list[str]:
        async def go() -> list[str]:
            client = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
            async with streamable_http_client(self.url, http_client=client) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    return [t.name for t in (await session.list_tools()).tools]

        return asyncio.run(go())

    def raw_post(self, headers: dict[str, str] | None = None, token: str | None = None) -> httpx.Response:
        """A bare HTTP request to the endpoint - for what the MCP client would refuse to send."""
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **(headers or {})}
        if token:
            h["Authorization"] = f"Bearer {token}"
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
        return httpx.post(self.url, json=body, headers=h, timeout=10)


@pytest.fixture(scope="module")
def studio(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Studio]:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from tests.e2e import golden

    base = tmp_path_factory.mktemp("studio")
    library = base / "library"
    if golden_available():
        with golden.fake_network():
            golden.build_project(library, through_render=False)  # one real, complete pre-render project
    else:
        library.mkdir()

    api_port = free_port()
    app = create_app(token=SESSION_TOKEN, output_root=library)
    api_server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=api_port, log_level="warning"))
    threading.Thread(target=api_server.run, daemon=True).start()
    while not api_server.started:
        time.sleep(0.05)

    store, ledger, audit = AgentStore(base / "agents.json"), UsageLedger(base / "usage.json"), AuditLog(base / "audit.jsonl")
    deps = Deps(api=StudioApi(f"http://127.0.0.1:{api_port}", SESSION_TOKEN), store=store, ledger=ledger, audit=audit)
    mcp_port = free_port()
    listener = McpListener(deps, mcp_port)
    assert listener.start(), "MCP listener did not start"
    try:
        yield Studio(library, api_port, mcp_port, store, audit, ledger)
    finally:
        listener.stop()
        api_server.should_exit = True


def golden_available() -> bool:
    import subprocess

    from avg.media.environment import ffmpeg_exe

    try:
        return subprocess.run([ffmpeg_exe(), "-version"], capture_output=True, check=False).returncode == 0
    except OSError:
        return False
