# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for `avg-server` - the Python half of the Electron app.

Replaces `tools/avg.spec`, which froze `avg/shell.py` (the pywebview window).
Electron owns the window now, so this freezes `avg/server.py`, the headless
entry point, and nothing GUI: no pywebview, no PySide6, no Qt.

Same layout rules as the old spec, for the same reasons (the module docstring
of `avg.spec` in git history has the full account):

- `--onedir`, not onefile: onefile re-extracts ~250 MB on every launch.
- `web/dist` -> `<frozen root>/web/dist` (`avg/api/app.py`'s `WEB_DIST`
  resolves there for a frozen `avg/api/app.py`, no code change needed).
- `vendor/ffmpeg` -> `<frozen root>/vendor/ffmpeg` (what
  `avg.media.environment.bundled_ffmpeg_dir()` looks for).
- `avg/assets` -> `<frozen root>/avg/assets` (non-`.py` files in a package are
  not picked up by Analysis).
- `--copy-metadata` for packages that read their own version at import time.

New here, because the app is now started by a different process:

- `console=True`. The server is a child of Electron with piped stdio, which is
  the whole contract (`AVG_READY` on stdout); Electron spawns it with
  `windowsHide`, so no console window is ever shown. A windowed build would
  have no stdout at all.
- Dynamic imports PyInstaller cannot see: uvicorn picks its loop/protocol
  implementations by string, `keyring` picks a backend by string, and pydub is
  imported inside functions.

Run from the repo root (what `tools/build_desktop.py` does):
    python -m PyInstaller tools/avg_server.spec --noconfirm --distpath dist --workpath build/pyinstaller
Output: `dist/avg-server/` (electron-builder ships it as `resources/avg-server`).
"""
from __future__ import annotations

import sys
from importlib.metadata import PackageNotFoundError
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

REPO_ROOT = Path(SPECPATH).resolve().parent  # tools/ -> repo root
WEB_DIST = REPO_ROOT / "web" / "dist"
VENDOR_FFMPEG = REPO_ROOT / "vendor" / "ffmpeg"
AVG_ASSETS = REPO_ROOT / "avg" / "assets"
EXE_SUFFIX = ".exe" if sys.platform == "win32" else ""  # not `EXE`: that is PyInstaller's class below

if not WEB_DIST.is_dir():
    raise SystemExit(f"{WEB_DIST} is missing - run `npm run build` in web/ first")
if not (VENDOR_FFMPEG / f"ffmpeg{EXE_SUFFIX}").is_file():
    raise SystemExit(f"{VENDOR_FFMPEG} has no ffmpeg{EXE_SUFFIX} - run `python tools/fetch_ffmpeg.py` first")
if not (AVG_ASSETS / "personality.txt").is_file():
    raise SystemExit(f"{AVG_ASSETS} is missing personality.txt - it should be checked into the repo")

datas = []
# Only what is installed: moviepy and its imageio chain are optional in this
# build (see `avg.media.child`'s fallback message), so a missing one is not an
# error - but an installed one still needs its `.dist-info`, because it reads
# its own version through importlib.metadata at import time.
for dist in ("imageio", "imageio_ffmpeg", "moviepy", "numpy", "Pillow", "mcp", "opentelemetry-api", "PyJWT", "jsonschema"):
    try:
        datas += copy_metadata(dist)
    except PackageNotFoundError:
        print(f"avg_server.spec: {dist} not installed, skipping its metadata")
datas += [
    (str(WEB_DIST), "web/dist"),
    (str(VENDOR_FFMPEG), "vendor/ffmpeg"),
    (str(AVG_ASSETS), "avg/assets"),
]

hiddenimports = ["pydub", "pydub.silence", "edge_tts"]
hiddenimports += collect_submodules("uvicorn")
hiddenimports += collect_submodules("keyring.backends")
hiddenimports += collect_submodules("websockets")
# moviepy is imported lazily inside the vendored render engine, on the first
# line of every render (see the `media` extra in pyproject.toml). Its own
# submodules are loaded by name, so list them rather than trust analysis.
hiddenimports += collect_submodules("moviepy")
# The agent (MCP) endpoint. The SDK loads a lot by name (transports, auth,
# schema validation), and opentelemetry discovers its context through entry
# points, which need their metadata bundled.
# `mcp.cli` is the SDK's developer CLI; it needs `typer` and exits when absent.
hiddenimports += collect_submodules("mcp", filter=lambda name: not name.startswith("mcp.cli"))
hiddenimports += ["jwt", "sse_starlette", "multipart"]

a = Analysis(
    [str(REPO_ROOT / "avg" / "server.py")],
    pathex=[str(REPO_ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # The GUI stack is gone from this build on purpose; excluding it also
    # stops an environment that still has PySide6 installed from dragging
    # ~300 MB of Qt into the bundle through an optional import.
    excludes=["webview", "PySide6", "qtpy", "tkinter"],
    noarchive=False,
    optimize=0,
)
# moviepy pulls in imageio-ffmpeg, whose wheel ships a complete second ffmpeg
# (tens of MB). The app already bundles its own, and
# `avg.media.environment.prepend_to_path` points IMAGEIO_FFMPEG_EXE at it, so
# this copy would be dead weight that is also never the one that was tested.
_DEAD_FFMPEG = "imageio_ffmpeg/binaries/"


def _keep(entry):
    return _DEAD_FFMPEG not in entry[0].replace("\\", "/")


a.binaries = [e for e in a.binaries if _keep(e)]
a.datas = [e for e in a.datas if _keep(e)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="avg-server",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="avg-server",
)
