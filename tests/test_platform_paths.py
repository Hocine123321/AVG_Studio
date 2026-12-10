"""`avg.config.platform_paths` - one module, three operating systems."""

from __future__ import annotations

from pathlib import Path

import pytest

from avg.config import platform_paths as pp

XDG = ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DOCUMENTS_DIR", "XDG_VIDEOS_DIR")


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    for name in (*XDG, "APPDATA", "LOCALAPPDATA", "USERPROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    return monkeypatch


def test_windows_uses_the_same_folders_as_the_old_windows_build(
    clean_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clean_env.setattr(pp.sys, "platform", "win32")
    clean_env.setenv("APPDATA", str(tmp_path / "Roaming"))
    clean_env.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    assert pp.config_root() == tmp_path / "Roaming"
    assert pp.cache_root() == tmp_path / "Local"
    # Path.home() is %USERPROFILE% on Windows; the fixture stands in for it.
    assert pp.documents_root() == tmp_path / "Documents"
    assert pp.videos_root() == tmp_path / "Videos"


def test_windows_falls_back_when_env_vars_are_missing(
    clean_env: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clean_env.setattr(pp.sys, "platform", "win32")
    assert pp.config_root() == tmp_path / "AppData" / "Roaming"
    assert pp.cache_root() == tmp_path / "AppData" / "Local"
    assert pp.videos_root() == tmp_path / "Videos"


def test_macos_uses_library_and_movies(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clean_env.setattr(pp.sys, "platform", "darwin")
    assert pp.config_root() == tmp_path / "Library" / "Application Support"
    assert pp.cache_root() == tmp_path / "Library" / "Caches"
    assert pp.videos_root() == tmp_path / "Movies"


def test_linux_defaults_to_xdg_fallbacks(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clean_env.setattr(pp.sys, "platform", "linux")
    assert pp.config_root() == tmp_path / ".config"
    assert pp.cache_root() == tmp_path / ".cache"
    assert pp.documents_root() == tmp_path / "Documents"
    assert pp.videos_root() == tmp_path / "Videos"


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_xdg_variables_win_on_every_platform(
    clean_env: pytest.MonkeyPatch, tmp_path: Path, platform: str
) -> None:
    clean_env.setattr(pp.sys, "platform", platform)
    for name in XDG:
        clean_env.setenv(name, str(tmp_path / name))
    assert pp.config_root() == tmp_path / "XDG_CONFIG_HOME"
    assert pp.cache_root() == tmp_path / "XDG_CACHE_HOME"
    assert pp.documents_root() == tmp_path / "XDG_DOCUMENTS_DIR"
    assert pp.videos_root() == tmp_path / "XDG_VIDEOS_DIR"
