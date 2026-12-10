#!/usr/bin/env python3
"""Build AVG Studio's installers for the platform this runs on.

One script, every OS - the replacement for `Build Installer.bat`
(`tools/make_release.ps1`) and `tools/build_flatpak.ps1`. Stages, in order:

  1. web      `npm ci && npm run build` in web/           -> web/dist
  2. ffmpeg   `tools/fetch_ffmpeg.py`, if vendor/ffmpeg is missing
  3. server   PyInstaller `tools/avg_server.spec`          -> dist/avg-server/
  4. shell    `npm ci && npm run build` in desktop/        -> desktop/dist (tsc)
  5. package  electron-builder                             -> release/

What comes out depends on the host (electron-builder cannot cross-build a
frozen Python server, so each OS builds its own - CI runs a matrix):

  Linux    AppImage + deb
  Windows  NSIS installer (.exe)

Usage:
    python tools/build_desktop.py                 # everything for this OS
    python tools/build_desktop.py --dir           # unpacked app only (fast; no installer)
    python tools/build_desktop.py --skip-web --skip-server   # repackage after a shell-only change
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IS_WINDOWS = sys.platform == "win32"
NPM = "npm.cmd" if IS_WINDOWS else "npm"
NPX = "npx.cmd" if IS_WINDOWS else "npx"


def run(cmd: list[str], cwd: Path = ROOT) -> None:
    print(f"\n$ {' '.join(cmd)}   (in {cwd.relative_to(ROOT) if cwd != ROOT else '.'})", flush=True)
    subprocess.run(cmd, cwd=cwd, check=True)


def npm_install(folder: Path) -> None:
    # `ci` is reproducible but needs a lockfile; fall back for a fresh checkout.
    run([NPM, "ci" if (folder / "package-lock.json").is_file() else "install"], folder)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skip-web", action="store_true", help="reuse web/dist")
    ap.add_argument("--skip-ffmpeg", action="store_true", help="never fetch ffmpeg")
    ap.add_argument("--skip-server", action="store_true", help="reuse dist/avg-server")
    ap.add_argument("--skip-shell", action="store_true", help="reuse desktop/dist")
    ap.add_argument("--dir", action="store_true", help="unpacked app only, no installer")
    args = ap.parse_args()

    if not args.skip_web:
        npm_install(ROOT / "web")
        run([NPM, "run", "build"], ROOT / "web")

    exe = ".exe" if IS_WINDOWS else ""
    if not args.skip_ffmpeg and not (ROOT / "vendor" / "ffmpeg" / f"ffmpeg{exe}").is_file():
        run([sys.executable, "tools/fetch_ffmpeg.py"])

    if not args.skip_server:
        shutil.rmtree(ROOT / "dist" / "avg-server", ignore_errors=True)
        run([
            sys.executable, "-m", "PyInstaller", "tools/avg_server.spec", "--noconfirm",
            "--distpath", "dist", "--workpath", "build/pyinstaller",
        ])

    desktop = ROOT / "desktop"
    if not args.skip_shell:
        npm_install(desktop)
        run([NPM, "run", "build"], desktop)

    target = ["--dir"] if args.dir else (["--win"] if IS_WINDOWS else ["--linux"])
    run([NPX, "electron-builder", *target, "--config", "electron-builder.yml", "--publish", "never"], desktop)

    out = ROOT / "release"
    print("\nDone. Artifacts in release/:")
    for p in sorted(out.iterdir()) if out.is_dir() else []:
        if p.is_file():
            print(f"  {p.name}  ({p.stat().st_size / 1_048_576:.0f} MiB)")


if __name__ == "__main__":
    main()
