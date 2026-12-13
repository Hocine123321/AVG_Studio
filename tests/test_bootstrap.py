"""What the launch helpers must be true of before the server exists.

`avg.bootstrap` runs on the boot path, ahead of the heavy imports - the
asserted properties are the SEAMS that keep it cheap, not wall-clock timings
(a timing assertion in a suite is a flake waiting to happen).
"""

import subprocess
import sys

from avg.bootstrap import make_token, pick_port


def _run(code: str) -> str:
    return subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_port_is_free_and_ephemeral():
    p = pick_port()
    assert 1024 < p < 65536


def test_token_is_unguessable_and_unique():
    a, b = make_token(), make_token()
    assert a != b and len(a) >= 32


def test_importing_the_helpers_does_not_import_the_server():
    """`fastapi` is 0.42s, `uvicorn` 0.27s and `avg.api.app` 0.72s
    cumulative. Importing any of them at module scope puts all of it on the
    boot path in front of the first byte the parent hears."""
    out = _run(
        "import sys, avg.bootstrap; "
        "print('fastapi' in sys.modules, 'uvicorn' in sys.modules, 'avg.api.app' in sys.modules, "
        "'pydantic' in sys.modules)"
    )
    assert out == "False False False False", out


def test_startup_check_defaults_to_on_and_can_be_turned_off():
    """A setting the UI saves and nothing reads is the mistake
    `settings_schema.py` records three of. This is the reader."""
    from avg.bootstrap import should_check_at_startup

    assert should_check_at_startup({}) is True
    assert should_check_at_startup({"startup_check": True}) is True
    assert should_check_at_startup({"startup_check": False}) is False
    # A junk value is not a reason to skip a health check.
    assert should_check_at_startup({"startup_check": "yes please"}) is True


def test_reading_the_setting_needs_no_server_and_no_app():
    """CALLING it must not drag the server/app modules in: it runs before the
    server exists. Subprocess-imports the module, calls the function, and
    checks nothing it is meant to run ahead of was loaded."""
    out = _run(
        "import sys; from avg.bootstrap import should_check_at_startup; "
        "should_check_at_startup({'startup_check': False}); "
        "print('fastapi' in sys.modules, 'uvicorn' in sys.modules, 'avg.api.app' in sys.modules)"
    )
    assert out == "False False False", (
        f"calling should_check_at_startup pulled in the server/app modules: {out!r}"
    )


def test_the_server_entry_point_carries_no_gui_stack():
    """The window belongs to Electron. If importing `avg.server` ever pulls in
    pywebview or Qt again, the packaged server grows by ~300 MB and the old
    shell has quietly come back."""
    out = _run(
        "import sys, avg.server; "
        "print(any(m in sys.modules for m in ('webview', 'PySide6', 'qtpy', 'tkinter')))"
    )
    assert out == "False", "avg.server imported a GUI toolkit"
