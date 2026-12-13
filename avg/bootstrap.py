"""Launch helpers shared by every way of starting the AVG Studio server.

Small, import-light and GUI-free: these are what `avg.server` (the process the
Electron shell spawns) needs to get a server up and prove it answers -
where the library lives, a free loopback port, a per-run token, and a
readiness probe. They were extracted unchanged from the retired pywebview
shell (`avg/shell.py`), whose window code is gone; the behaviour and the
reasoning in each docstring carry over as they were.

Nothing heavy is imported at module scope (pydantic arrives through
`avg.config.settings` only inside `resolve_output_root`), so importing this
module stays as cheap as it always was - `tests/core/test_startup_cost.py`
guards that.
"""

from __future__ import annotations

import os
import secrets
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HOST = "127.0.0.1"

def resolve_output_root() -> Path:
    """Decide where this installation reads and writes projects.

    Task 11.5 removed the last guess here: once the user has been through
    the welcome screen, their choice is stored (`avg.config.settings`) and
    that stored value is authoritative - inference below is now only a
    fallback for the first run (before onboarding has happened) or a
    corrupt/unreadable settings file, never a substitute for an answer the
    user already gave.

    Order:
      1. `AVG_OUTPUT_ROOT` if set - the escape hatch for pointing a fresh
         install at an existing library (dev/test convenience).
      2. The stored settings document, if onboarding has completed.
      3. The legacy folder, if it actually exists - keeps the dev machine and
         anyone upgrading from the PowerShell app working before their first
         onboarding.
      4. `$XDG_VIDEOS_DIR/AVG Studio` (falling back to `~/Videos`) - where
         a user expects their videos to be, and created on demand. The
         Windows build's equivalent is `%USERPROFILE%/Videos/AVG Studio`.
    """
    # Imported here, not at module scope: `avg.config.settings` pulls in
    # pydantic, and this module's whole point is that nothing heavy runs
    # so importing this module stays cheap.
    from avg.config.platform_paths import videos_root
    from avg.config.settings import LEGACY_OUTPUT_ROOT, load_settings

    override = os.environ.get("AVG_OUTPUT_ROOT", "").strip()
    if override:
        return Path(override)

    settings = load_settings()
    if settings.onboarded and settings.output_root:
        return Path(settings.output_root)

    if LEGACY_OUTPUT_ROOT.is_dir():
        return LEGACY_OUTPUT_ROOT
    fallback = videos_root() / "AVG Studio"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback

_READY_TIMEOUT_S = 10.0

_READY_POLL_INTERVAL_S = 0.05

def pick_port() -> int:
    """Return a free ephemeral TCP port on the loopback interface.

    Binds `127.0.0.1:0` (port `0` asks the OS to assign any currently-free
    port), reads the assigned port back via `getsockname()`, then the `with`
    block closes the socket immediately - it is never left open past this
    function returning. There is an unavoidable race between that close and
    uvicorn's later bind to the same number (something else on the machine
    could grab it in between); that race is inherent to "ask the OS for a
    free port, then hand the number to a second process" and is accepted
    here, but this function does not widen it by holding the socket open any
    longer than it takes to read the port back.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]

def make_token() -> str:
    """Generate a fresh, unguessable per-session token.

    `secrets.token_urlsafe(32)` - 32 random bytes, base64url-encoded, well
    above the 32-character floor `tests/test_bootstrap.py` checks. Never
    persisted anywhere: it lives only in process memory for this run, and
    every run mints its own.
    """
    return secrets.token_urlsafe(32)

def should_check_at_startup(values: dict[str, Any]) -> bool:
    """Whether to warm the component check while the library loads.

    Reads the `startup_check` app setting (`avg.core.settings_schema`).
    Anything that is not exactly `False` means yes: a malformed stored value
    is not a reason to silently skip a diagnostic, and the setting exists to
    save a moment, not to hide a problem.

    A pure function of the values dict so it can be called on the boot path
    without a server, an app instance, or a settings file - 
    """
    return values.get("startup_check", True) is not False

def _wait_until_ready(url: str, token: str, timeout: float = _READY_TIMEOUT_S) -> None:
    """Block until `url` answers authenticated with `token`, or raise.

    Starting uvicorn on a thread and immediately telling the shell the server is ready
    is a race: the window can start loading before the server has bound its
    socket and finished constructing the ASGI app, and would show a
    connection-error page instead of the app. Polling a real authenticated
    route (`GET /api/projects`, the same token the window itself will use)
    proves the whole stack - socket bound, ASGI app built, auth dependency
    wired - is actually answering, not just that something is listening on
    the port.

    Probes `/api/settings/schema` rather than `/api/projects` on purpose:
    the schema is a constant, while the project list waits for the startup
    library scan (see `avg.api.app`). Polling the list here would put that
    scan back on the critical path for opening the window, which is exactly
    what deferring it was for.

    Retries on any connection-level failure (nobody home yet) every
    `_READY_POLL_INTERVAL_S` seconds until `timeout` elapses, then raises a
    `RuntimeError` naming what never answered - never reports a dead server
    as ready.
    """
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    request = urllib.request.Request(url, headers={"X-AVG-Token": token})
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(request, timeout=1.0) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, OSError) as exc:
            last_error = exc
        time.sleep(_READY_POLL_INTERVAL_S)
    raise RuntimeError(
        f"AVG API server did not answer {url!r} within {timeout}s"
    ) from last_error
