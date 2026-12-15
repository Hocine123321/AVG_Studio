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


def test_media_extra_ships_moviepy_because_render_project_imports_it_unconditionally() -> None:
    """Every render imports moviepy before choosing an engine (see the comment
    in pyproject.toml). Both halves are asserted: the dependency is declared,
    AND the vendored engine really does import it eagerly - so if a future
    vendor refresh makes the import lazy, this fails and tells you the
    dependency may be droppable again, rather than silently going stale."""
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert any(d.startswith("moviepy") for d in data["project"]["optional-dependencies"]["media"])

    source = (ROOT / "avg" / "media" / "vendor" / "avg.py").read_text(encoding="utf-8")
    body = source[source.index("def render_project(") :]
    first_statements = body.split('"""', 2)[2].lstrip().splitlines()[0].strip()
    assert first_statements == "_assemble_imports()", first_statements
