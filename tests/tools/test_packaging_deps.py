"""Packaging must ship the audio/image stack the pipeline imports at call time."""
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_media_extra_covers_pydub_on_python_313() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    media = data["project"]["optional-dependencies"]["media"]
    assert any(d.startswith("pydub") for d in media)
    # pydub imports the stdlib `audioop` removed in 3.13 (PEP 594).
    assert any(d.startswith("audioop-lts") and "3.13" in d for d in media)
