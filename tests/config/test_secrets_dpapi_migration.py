"""Keys stored by the old Windows build (DPAPI) survive the move to Fernet.

The DPAPI calls themselves only exist on Windows, so the migration logic is
tested everywhere with `_dpapi.unprotect` replaced by a fake that "opens"
blobs of a known shape, and the real round trip is tested on Windows only
(CI runs it there).
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

from avg.config import _dpapi, secrets

_FAKE = _dpapi._MAGIC + b"FAKE:"  # a blob that is_blob() accepts


def _fake_blob(key: str) -> bytes:
    return _FAKE + key.encode("utf-16-le")


def _fake_unprotect(blob: bytes) -> bytes | None:
    return blob[len(_FAKE):] if blob.startswith(_FAKE) else None


def _write_store(path: Path, entries: dict[str, bytes]) -> None:
    path.write_text(json.dumps({k: base64.b64encode(v).decode() for k, v in entries.items()}))


def _raw(path: Path) -> dict[str, bytes]:
    return {k: base64.b64decode(v) for k, v in json.loads(path.read_text()).items()}


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(_dpapi, "unprotect", _fake_unprotect)
    path = tmp_path / "secrets.dat"
    _write_store(path, {"openai": _fake_blob("sk-old-openai"), "elevenlabs": _fake_blob("el-old")})
    return path


def test_dpapi_entries_are_readable_before_any_migration(store: Path) -> None:
    assert secrets.get_key("openai", store) == "sk-old-openai"
    assert secrets.get_key("elevenlabs", store) == "el-old"


def test_migration_rewrites_every_entry_as_fernet_and_keeps_the_keys(
    store: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert secrets.migrate_dpapi_entries(store) == 2
    assert not any(_dpapi.is_blob(b) for b in _raw(store).values())

    # DPAPI is no longer needed: reading must work with it unavailable.
    monkeypatch.setattr(_dpapi, "unprotect", lambda _b: pytest.fail("DPAPI used after migration"))
    assert secrets.get_key("openai", store) == "sk-old-openai"
    assert secrets.get_key("elevenlabs", store) == "el-old"


def test_migration_is_idempotent(store: Path) -> None:
    assert secrets.migrate_dpapi_entries(store) == 2
    before = store.read_text()
    assert secrets.migrate_dpapi_entries(store) == 0
    assert store.read_text() == before


def test_a_blob_that_cannot_be_opened_is_left_alone(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    foreign = _dpapi._MAGIC + b"another-users-blob"  # fake_unprotect rejects it
    entries = _raw(store)
    entries["gemini"] = foreign
    _write_store(store, entries)

    assert secrets.migrate_dpapi_entries(store) == 2
    assert _raw(store)["gemini"] == foreign  # not destroyed, not rewritten
    assert secrets.get_key("gemini", store) is None


def test_no_keyring_means_no_migration_and_nothing_lost(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(secrets, "_protect", lambda _p: None)
    before = store.read_text()
    assert secrets.migrate_dpapi_entries(store) == 0
    assert store.read_text() == before
    assert secrets.get_key("openai", store) == "sk-old-openai"  # still readable via DPAPI


def test_fernet_entries_are_not_mistaken_for_dpapi(tmp_path: Path) -> None:
    path = tmp_path / "secrets.dat"
    secrets.set_key("openai", "sk-new", path)
    assert not any(_dpapi.is_blob(b) for b in _raw(path).values())
    assert secrets.migrate_dpapi_entries(path) == 0
    assert secrets.get_key("openai", path) == "sk-new"


def test_off_windows_a_real_blob_reads_as_no_key(tmp_path: Path) -> None:
    if sys.platform == "win32":
        pytest.skip("covered by the real round trip below")
    path = tmp_path / "secrets.dat"
    _write_store(path, {"openai": _dpapi._MAGIC + b"\x00" * 40})
    assert secrets.get_key("openai", path) is None


@pytest.mark.skipif(sys.platform != "win32", reason="real DPAPI exists only on Windows")
def test_real_dpapi_round_trip_and_migration(tmp_path: Path) -> None:
    blob = _dpapi.protect("sk-real-windows".encode("utf-16-le"))
    assert blob is not None and _dpapi.is_blob(blob)
    assert _dpapi.unprotect(blob) == "sk-real-windows".encode("utf-16-le")

    path = tmp_path / "secrets.dat"
    _write_store(path, {"openai": blob})
    assert secrets.get_key("openai", path) == "sk-real-windows"
    assert secrets.migrate_dpapi_entries(path) == 1
    assert not _dpapi.is_blob(_raw(path)["openai"])
    assert secrets.get_key("openai", path) == "sk-real-windows"
