"""Headless server entry point - what the Electron shell spawns.

Electron owns the window, so the server needs a front door of its own: start
uvicorn, prove it answers, tell the parent where it is. No `webview`, no Qt.
(This replaced `avg/shell.py`, which did that *and* owned a pywebview window.)

Contract with the parent process (``desktop/src/main.ts``):

- Started as ``python -m avg.server`` (dev) or as the frozen ``avg-server``
  binary (packaged). Same arguments either way.
- Binds ``127.0.0.1`` on a free port, with a fresh per-run token. The token is
  never put in argv or the environment (both are visible to other local
  users); it goes to the parent over **stdout**, which is a private pipe.
- Once the server answers an authenticated request, prints exactly one
  handshake line, flushed::

      AVG_READY {"port": 51234, "token": "..."}

  Anything else on stdout is not part of the contract. The parent ignores it.
- **Lifetime is tied to the parent**, so a crashed or killed shell can never
  leave an orphaned server behind:

  - POSIX: when stdin reaches EOF (the parent's end of the pipe closed).
  - Windows: when the process named by ``--parent-pid`` exits. The parent
    passes ``stdin: "ignore"`` there. **The server must never sit in a
    blocking read on a stdin pipe on Windows**: a native library loading in
    another thread (numpy's DLL, found the hard way by the CI smoke test)
    probes the standard handles during initialization and blocks forever
    behind a pending synchronous read on that same pipe - the whole app, and
    any render child that inherited the handle, hangs on ``import numpy``.

  ``SIGTERM``/``SIGINT`` also shut down cleanly where they exist.
- Fatal startup errors print ``AVG_ERROR {"message": "..."}`` and exit 1, so
  the parent can show them instead of a blank window.

The shared launch helpers (`pick_port`, `make_token`, `_wait_until_ready`,
`resolve_output_root`, `should_check_at_startup`) live in `avg.bootstrap`.
"""

from __future__ import annotations

import argparse
import faulthandler
import json
import os
import signal
import sys
import threading
from contextlib import suppress
from pathlib import Path

from avg.bootstrap import (
    HOST,
    _wait_until_ready,
    make_token,
    pick_port,
    resolve_output_root,
    should_check_at_startup,
)

READY_PREFIX = "AVG_READY"
ERROR_PREFIX = "AVG_ERROR"


def _emit(prefix: str, payload: dict[str, object]) -> None:
    print(f"{prefix} {json.dumps(payload)}", flush=True)


def _watch_stdin(on_eof: threading.Event) -> None:
    """Set `on_eof` when the parent's end of our stdin pipe closes."""
    with suppress(Exception):
        while sys.stdin.read(4096):
            pass
    on_eof.set()


def _watch_parent_process(pid: int, on_exit: threading.Event) -> None:
    """Windows: set `on_exit` when process `pid` ends. Touches no std handle."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    synchronize, infinite = 0x00100000, 0xFFFFFFFF
    handle = kernel32.OpenProcess(synchronize, False, pid)
    if handle:
        kernel32.WaitForSingleObject(handle, infinite)
    # No handle means the parent is already gone (or never existed): either
    # way there is nobody to serve.
    on_exit.set()


def _start_agent_endpoint(api_port: int, session_token: str):  # noqa: ANN202 - McpListener | None
    """Bring up the agent (MCP) endpoint, or say nothing and carry on.

    It is an optional extra: a busy port, a missing dependency or a bad setting
    must never stop the app itself from starting, so every failure here is
    swallowed into "no agent endpoint this run" (the listener logs why).
    """
    try:
        from avg.config.settings import load_settings  # noqa: PLC0415
        from avg.mcp.server import McpListener, listen_settings, make_deps  # noqa: PLC0415

        enabled, mcp_port = listen_settings(load_settings().values)
        if not enabled:
            return None
        listener = McpListener(make_deps(api_port, session_token), mcp_port)
        return listener if listener.start() else None
    except Exception:  # noqa: BLE001 - see docstring
        return None


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "mcp":
        from avg.mcp.cli import main as mcp_main  # noqa: PLC0415

        return mcp_main(argv[1:])

    parser = argparse.ArgumentParser(prog="avg-server", description=__doc__)
    parser.add_argument(
        "--port", type=int, default=0, help="TCP port; 0 (default) picks a free one"
    )
    parser.add_argument(
        "--parent-pid",
        type=int,
        default=0,
        help="(Windows) exit when this process exits; see the module docstring",
    )
    parser.add_argument(
        "--render-project",
        metavar="FOLDER",
        help="render an existing project folder with the app's real render phase, then exit "
        "(prints AVG_RENDERED / AVG_ERROR; see avg/render_cli.py)",
    )
    parser.add_argument(
        "--setting",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="with --render-project: a channel setting to use (repeatable), e.g. fps=12",
    )
    parser.add_argument(
        "--no-parent-watch",
        action="store_true",
        help="do not exit when stdin closes (for running by hand in a terminal)",
    )
    args = parser.parse_args(argv)

    # Diagnostic knob for hangs that only reproduce on a machine nobody can
    # attach a debugger to (CI): dump every thread's stack to stderr once.
    # Opt-in and silent otherwise; the parent drains stderr.
    if (hang_after := os.environ.get("AVG_FAULTHANDLER_SECONDS")):
        with suppress(ValueError, OSError):
            faulthandler.dump_traceback_later(float(hang_after), exit=False)

    if args.render_project:
        from avg.media.environment import prepend_to_path, suppress_console_windows
        from avg.render_cli import parse_settings, render_project_folder

        prepend_to_path()
        suppress_console_windows()
        return render_project_folder(Path(args.render_project), parse_settings(args.setting))

    server = None
    try:
        from avg.media.environment import (
            prepend_to_path,
            suppress_console_windows,
        )

        # The same two calls, in this order, the retired pywebview shell made: the bundled ffmpeg
        # must be on PATH before anything shells out, and a windowed build has
        # no console for ffmpeg/ffprobe children to inherit.
        prepend_to_path()
        suppress_console_windows()

        import uvicorn

        from avg.api.app import create_app

        port = args.port or pick_port()
        token = make_token()
        app = create_app(token=token, output_root=resolve_output_root())
        server = uvicorn.Server(
            uvicorn.Config(app, host=HOST, port=port, log_level="warning")
        )
        thread = threading.Thread(target=server.run, daemon=True, name="avg-api-server")
        thread.start()
        _wait_until_ready(f"http://{HOST}:{port}/api/settings/schema", token)
    except Exception as exc:  # noqa: BLE001 - the parent needs *any* failure
        if server is not None:
            server.should_exit = True
        _emit(ERROR_PREFIX, {"message": str(exc) or type(exc).__name__})
        return 1

    mcp_listener = _start_agent_endpoint(port, token)
    _emit(READY_PREFIX, {"port": port, "token": token, "mcp_port": mcp_listener.port if mcp_listener else None})

    def _warm_component_cache() -> None:
        # Best-effort: never worth surfacing.
        with suppress(Exception):
            # Keys an old Windows install stored with DPAPI become Fernet. A
            # cheap no-op everywhere else (no blob ever matches).
            from avg.config.secrets import migrate_dpapi_entries

            migrate_dpapi_entries()

        with suppress(Exception):
            from avg.config.settings import load_settings

            if should_check_at_startup(load_settings().values):
                from avg.core.health import check_all

                check_all()

    threading.Thread(
        target=_warm_component_cache, daemon=True, name="avg-startup-check"
    ).start()

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(ValueError, OSError):  # not main thread / unsupported
            signal.signal(sig, lambda *_: stop.set())
    if not args.no_parent_watch:
        if sys.platform == "win32" and args.parent_pid:
            watcher = threading.Thread(
                target=_watch_parent_process,
                args=(args.parent_pid, stop),
                daemon=True,
                name="avg-parent-watch",
            )
        elif sys.platform != "win32":
            watcher = threading.Thread(
                target=_watch_stdin, args=(stop,), daemon=True, name="avg-parent-watch"
            )
        else:
            watcher = None  # Windows without --parent-pid: run until signalled
        if watcher is not None:
            watcher.start()

    stop.wait()
    if mcp_listener is not None:
        mcp_listener.stop()
    server.should_exit = True
    thread.join(timeout=5)
    return 0


if __name__ == "__main__":
    # Required in a frozen build: avg.media.engine spawns render children via
    # multiprocessing's "spawn", which re-executes this binary with special
    # argv. A no-op in development.
    import multiprocessing

    multiprocessing.freeze_support()
    raise SystemExit(main())
