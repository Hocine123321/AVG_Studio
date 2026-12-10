"""Reproduce `vendor/ffmpeg/` - the ffmpeg build every packaged AVG Studio ships.

`vendor/` is gitignored (a build that size has no business in git), so this
script is how a teammate, CI, or this machine after a clean checkout gets it
back before running `tools/build_desktop.py`.

Pulls the matching **static** GPL build from BtbN's FFmpeg-Builds
(github.com/BtbN/FFmpeg-Builds) for the platform it runs on:

| platform        | asset                                          | contents |
|-----------------|------------------------------------------------|----------|
| Linux x86-64    | `ffmpeg-master-latest-linux64-gpl.tar.xz`      | `ffmpeg`, `ffprobe` |
| Linux arm64     | `ffmpeg-master-latest-linuxarm64-gpl.tar.xz`   | `ffmpeg`, `ffprobe` |
| Windows x86-64  | `ffmpeg-master-latest-win64-gpl.zip`           | `ffmpeg.exe`, `ffprobe.exe` |

Static means each executable is self-contained: no `.so`/DLL files to hunt
down or ship beside it. (The pre-Electron Windows build used the *shared*
LGPL variant plus every DLL; static is simpler and this app's ffmpeg use -
encode/decode common containers and codecs, burn subtitles - needs nothing
the GPL build lacks.) `ffplay` is dropped: nothing here uses it.

macOS is not published by BtbN; on macOS, install ffmpeg yourself and this
script says so rather than guessing.

Usage:
    python tools/fetch_ffmpeg.py [--dest vendor/ffmpeg] [--keep-archive]
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

import platform
import zipfile

_BASE_URL = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"


def _asset_name() -> str:
    machine = platform.machine().lower()
    arm = machine in ("aarch64", "arm64")
    if sys.platform == "win32":
        if arm:
            raise SystemExit("No static Windows-on-ARM ffmpeg build is published; supply one by hand.")
        return "ffmpeg-master-latest-win64-gpl.zip"
    if sys.platform.startswith("linux"):
        return f"ffmpeg-master-latest-{'linuxarm64' if arm else 'linux64'}-gpl.tar.xz"
    raise SystemExit(
        f"No ffmpeg build is published for {sys.platform!r}. Install ffmpeg yourself and "
        "copy ffmpeg/ffprobe into vendor/ffmpeg/."
    )


_EXE = ".exe" if sys.platform == "win32" else ""
_REQUIRED_EXES = (f"ffmpeg{_EXE}", f"ffprobe{_EXE}")
_EXCLUDED_EXES = (f"ffplay{_EXE}",)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DEST = REPO_ROOT / "vendor" / "ffmpeg"


def _download(url: str, dest_file: Path) -> None:
    print(f"Downloading {url}", file=sys.stderr)
    with urllib.request.urlopen(url) as response, open(dest_file, "wb") as out:
        shutil.copyfileobj(response, out)
    print(f"  -> {dest_file} ({dest_file.stat().st_size / 1_048_576:.1f} MiB)", file=sys.stderr)


def _extract_tar_bin(archive_path: Path, dest_dir: Path) -> list[str]:
    """Pull `ffmpeg`/`ffprobe` out of the release tarball's `bin/` folder.

    Every extracted file gets its executable bit set - `tarfile` preserves
    the mode bits the archive itself carries, which is normally enough,
    but this is cheap insurance against a build that didn't set them and a
    silent "Permission denied" the first time this app tries to run one.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    with tarfile.open(archive_path, mode="r:xz") as tf:
        bin_members = [m for m in tf.getmembers() if m.isfile() and "/bin/" in m.name]
        if not bin_members:
            raise RuntimeError(
                "no 'bin/' folder found inside the release tarball - "
                "the archive layout may have changed"
            )
        for member in bin_members:
            name = Path(member.name).name
            if name in _EXCLUDED_EXES:
                continue
            target = dest_dir / name
            extracted = tf.extractfile(member)
            if extracted is None:
                continue
            with extracted, open(target, "wb") as out:
                shutil.copyfileobj(extracted, out)
            os.chmod(target, 0o755)
            written.append(name)
    return written


def _extract_zip_bin(archive_path: Path, dest_dir: Path) -> list[str]:
    """Same job as `_extract_tar_bin`, for the Windows `.zip`."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    with zipfile.ZipFile(archive_path) as zf:
        members = [i for i in zf.infolist() if not i.is_dir() and "/bin/" in i.filename]
        if not members:
            raise RuntimeError(
                "no 'bin/' folder found inside the release zip - the archive layout may have changed"
            )
        for info in members:
            name = Path(info.filename).name
            if name in _EXCLUDED_EXES:
                continue
            with zf.open(info) as src, open(dest_dir / name, "wb") as out:
                shutil.copyfileobj(src, out)
            written.append(name)
    return written


def fetch_ffmpeg(dest: Path = DEFAULT_DEST, keep_archive: bool = False) -> Path:
    with tempfile.TemporaryDirectory(prefix="avg-fetch-ffmpeg-") as tmp:
        asset = _asset_name()
        tmp_archive = Path(tmp) / asset
        _download(_BASE_URL + asset, tmp_archive)
        extract = _extract_zip_bin if asset.endswith(".zip") else _extract_tar_bin
        written = extract(tmp_archive, dest)
        if keep_archive:
            kept = dest.parent / tmp_archive.name
            shutil.copy2(tmp_archive, kept)
            print(f"Kept archive at {kept}", file=sys.stderr)

    missing = [name for name in _REQUIRED_EXES if name not in written]
    if missing:
        raise RuntimeError(f"release archive did not contain: {missing}")

    print(f"Wrote {len(written)} files to {dest}:", file=sys.stderr)
    for name in sorted(written):
        print(f"  {name}", file=sys.stderr)
    return dest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", type=Path, default=DEFAULT_DEST,
                         help="Destination folder (default: vendor/ffmpeg)")
    parser.add_argument("--keep-archive", action="store_true",
                         help="Keep the downloaded archive next to --dest for inspection")
    args = parser.parse_args()
    fetch_ffmpeg(dest=args.dest, keep_archive=args.keep_archive)


if __name__ == "__main__":
    main()
