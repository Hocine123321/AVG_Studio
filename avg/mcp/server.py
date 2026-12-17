"""The MCP server and its loopback listener.

Why a listener of its own rather than a route inside the UI's FastAPI app:
agents need a **stable address** to put in their configuration, while the UI's
port is chosen fresh on every run; and agent credentials are a different trust
domain from the UI's per-run session token, so they should not share a door.
The listener binds `127.0.0.1` only, requires a bearer credential on every
request, and validates `Host`/`Origin` (DNS rebinding is a real attack on
local servers: a web page the user visits must not be able to talk to this).

A tool never touches studio internals; it calls the studio's own HTTP API
(`avg.mcp.api_client`). So the app has exactly one behaviour, and agents see it.
"""

from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Any

import uvicorn
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl

from avg.mcp.agents import AgentStore, UsageLedger
from avg.mcp.api_client import StudioApi
from avg.mcp.audit import AuditLog
from avg.mcp.tools import Deps, register_tools

log = logging.getLogger("avg.mcp")

DEFAULT_PORT = 8757
HOST = "127.0.0.1"
MCP_PATH = "/mcp"

INSTRUCTIONS = """\
You are operating AVG Studio, a video-making studio, through tools.

Work phase by phase and look at what each phase produced before spending more:
the image phase draws on a capped daily budget (see get_capabilities). Prefer
small, checked steps over one long unattended run. If something looks wrong,
say what you saw rather than retrying blindly. You can only do what your
credential's scopes allow; ask the person who set you up if you need more.
"""


def listen_settings(values: dict[str, Any]) -> tuple[bool, int]:
    """(enabled, port) from the app settings `mcp_enabled` and `mcp_port`, clamped to a usable range."""
    enabled = values.get("mcp_enabled", True) is not False
    port = values.get("mcp_port", DEFAULT_PORT)
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        port = DEFAULT_PORT
    return enabled, port


class AgentTokenVerifier:
    """Maps a presented bearer token to an agent, or to nothing."""

    def __init__(self, store: AgentStore) -> None:
        self._store = store

    async def verify_token(self, token: str) -> AccessToken | None:
        agent = self._store.authenticate(token)
        if agent is None:
            return None
        return AccessToken(token=token, client_id=agent.id, scopes=list(agent.scopes), expires_at=None)


def build_mcp_server(deps: Deps, port: int) -> MCPServer:
    base = f"http://{HOST}:{port}"
    server = MCPServer(
        "avg-studio",
        title="AVG Studio",
        instructions=INSTRUCTIONS,
        token_verifier=AgentTokenVerifier(deps.store),
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(base),
            resource_server_url=AnyHttpUrl(base + MCP_PATH),
            # Our verifier is a lookup in our own credential store; there is no
            # separate issuer/audience for a token to have been minted for.
            validate_token_resource=False,
        ),
    )
    register_tools(server, deps)
    return server


def build_http_app(deps: Deps, port: int):  # noqa: ANN201 - a Starlette app
    server = build_mcp_server(deps, port)
    return server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=[f"{HOST}:{port}", f"localhost:{port}", f"[::1]:{port}"],
            allowed_origins=[],  # non-browser clients send no Origin; any browser Origin is refused
        ),
    )


def port_is_free(port: int) -> bool:
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        try:
            probe.bind((HOST, port))
        except OSError:
            return False
    return True


class McpListener:
    """Runs the MCP endpoint on its own thread. `start()` says whether it came up."""

    def __init__(self, deps: Deps, port: int = DEFAULT_PORT) -> None:
        self.deps = deps
        self.port = port
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://{HOST}:{self.port}{MCP_PATH}"

    def start(self, timeout: float = 10.0) -> bool:
        if not port_is_free(self.port):
            log.warning("MCP port %s is in use; the agent endpoint is not available this run", self.port)
            return False
        config = uvicorn.Config(build_http_app(self.deps, self.port), host=HOST, port=self.port, log_level="warning")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True, name="avg-mcp-server")
        self._thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._server.started:
                return True
            if not self._thread.is_alive():
                return False
            time.sleep(0.05)
        return False

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5)


def make_deps(api_port: int, session_token: str, *, store: AgentStore | None = None) -> Deps:
    return Deps(
        api=StudioApi(f"http://{HOST}:{api_port}", session_token),
        store=store or AgentStore(),
        ledger=UsageLedger(),
        audit=AuditLog(),
    )
