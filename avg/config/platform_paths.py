"""Base directories every `default_*_path()` in `avg/config/` and
`avg/providers/` resolves from - the one place that knows which OS it is on.

Four roots; callers append `"AVG Studio"` and never branch on platform:

| root               | purpose                              | Windows                    | macOS                       | Linux (XDG)         |
|--------------------|--------------------------------------|----------------------------|-----------------------------|---------------------|
| `config_root()`    | roaming per-user settings            | `%APPDATA%`                | `~/Library/Application Support` | `$XDG_CONFIG_HOME` (`~/.config`) |
| `cache_root()`     | derived, safe-to-delete data         | `%LOCALAPPDATA%`           | `~/Library/Caches`          | `$XDG_CACHE_HOME` (`~/.cache`)   |
| `documents_root()` | user-owned, backed-up data           | `%USERPROFILE%\\Documents` | `~/Documents`               | `$XDG_DOCUMENTS_DIR` (`~/Documents`) |
| `videos_root()`    | default project-library home         | `%USERPROFILE%\\Videos`    | `~/Movies`                  | `$XDG_VIDEOS_DIR` (`~/Videos`)   |

The Windows column is exactly where the pre-Electron Windows build kept its
data, so an existing install's settings, channels and library are found
unchanged. The Linux column is what the Flatpak build used (a Flatpak
sandbox redirects the first three under `~/.var/app/<app-id>/` for free; the
last two need `--filesystem=xdg-documents` / `xdg-videos`).

**The XDG variables win on every platform when set.** Nobody sets them on
Windows by accident, and honouring them everywhere is what lets the test
suite (`tests/conftest.py`) isolate itself on any OS by overriding one set of
variables rather than patching each `default_*_path()`.

A missing variable never raises - it falls back to a sane default, matching
the "a missing env var must never break startup" rule this codebase has
always had.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def _env_dir(name: str) -> Path | None:
    value = os.environ.get(name)
    return Path(value) if value else None


def config_root() -> Path:
    """Roaming per-user config/settings root."""
    if (override := _env_dir("XDG_CONFIG_HOME")) is not None:
        return override
    if sys.platform == "win32":
        return _env_dir("APPDATA") or Path.home() / "AppData" / "Roaming"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path.home() / ".config"


def cache_root() -> Path:
    """Derived, safe-to-delete data root (thumbnails, advertised-model lists,
    proven-model sweeps - anything a version upgrade may discard for free)."""
    if (override := _env_dir("XDG_CACHE_HOME")) is not None:
        return override
    if sys.platform == "win32":
        return _env_dir("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches"
    return Path.home() / ".cache"


def documents_root() -> Path:
    """User-owned, backup-friendly document root - `UserAssets` lives here."""
    if (override := _env_dir("XDG_DOCUMENTS_DIR")) is not None:
        return override
    if sys.platform == "win32":
        return (_env_dir("USERPROFILE") or Path.home()) / "Documents"
    return Path.home() / "Documents"


def videos_root() -> Path:
    """Where a fresh install's project library lands before onboarding has
    stored an explicit choice - see `avg.shell.resolve_output_root`."""
    if (override := _env_dir("XDG_VIDEOS_DIR")) is not None:
        return override
    if sys.platform == "win32":
        return (_env_dir("USERPROFILE") or Path.home()) / "Videos"
    if sys.platform == "darwin":
        return Path.home() / "Movies"
    return Path.home() / "Videos"
