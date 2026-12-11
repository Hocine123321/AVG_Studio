"""Headless server entry point - what the Electron shell spawns.

`avg.shell` owns a native window (pywebview) *and* the server. Electron owns
the window now, so the server needs a front door of its own that does the
server half of `avg.shell.main` and nothing else: no `webview`, no Qt.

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
- **Lifetime is tied to the parent.** When stdin reaches EOF - the parent
  exited, crashed, or was killed - the server shuts down. This is the
  cross-platform way to avoid orphaned servers; signals do not exist on
  Windows in the way ``SIGTERM`` does on POSIX. ``SIGTERM``/``SIGINT`` also
  shut down cleanly.
- Fatal startup errors print ``AVG_ERROR {"message": "..."}`` and exit 1, so
  the parent can show them instead of a blank window.

Everything reused from `avg.shell` (`pick_port`, `make_token`,
`_wait_until_ready`, `resolve_output_root`, `should_check_at_startup`) stays
there: those are import-light and `avg.shell` imports `webview` lazily, so
importing them here costs nothing and leaves one copy of the logic.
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

from avg.shell import (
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="avg-server", description=__doc__)
    parser.add_argument(
        "--port", type=int, default=0, help="TCP port; 0 (default) picks a free one"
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

    server = None
    try:
        from avg.media.environment import (  # noqa: PLC0415
            prepend_to_path,
            suppress_console_windows,
        )

        # Same two calls, same order, as avg.shell._boot: the bundled ffmpeg
        # must be on PATH before anything shells out, and a windowed build has
        # no console for ffmpeg/ffprobe children to inherit.
        prepend_to_path()
        suppress_console_windows()

        import uvicorn  # noqa: PLC0415

        from avg.api.app import create_app  # noqa: PLC0415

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

    _emit(READY_PREFIX, {"port": port, "token": token})

    def _warm_component_cache() -> None:
        # Best-effort, exactly as in avg.shell: never worth surfacing.
        with suppress(Exception):
            from avg.config.settings import load_settings  # noqa: PLC0415

            if should_check_at_startup(load_settings().values):
                from avg.core.health import check_all  # noqa: PLC0415

                check_all()

    threading.Thread(
        target=_warm_component_cache, daemon=True, name="avg-startup-check"
    ).start()

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(ValueError, OSError):  # not main thread / unsupported
            signal.signal(sig, lambda *_: stop.set())
    if not args.no_parent_watch:
        threading.Thread(
            target=_watch_stdin, args=(stop,), daemon=True, name="avg-parent-watch"
        ).start()

    stop.wait()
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
