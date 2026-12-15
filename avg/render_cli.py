"""Headless render: run the app's real Render phase on an existing project folder.

    avg-server --render-project <folder> [--setting fps=12 ...]

Prints one line on stdout and exits:

    AVG_RENDERED {"output": "<path to master_output.mp4>"}     exit 0
    AVG_ERROR {"message": "..."}                               exit 1

Two jobs, one mechanism:

- **Proving the packaged app can render.** A frozen server and a source tree
  fail differently (a module PyInstaller missed, a binary not found), and
  render is the part that matters. `tools/smoke_desktop.py render` builds a
  pre-render project and has the *frozen* binary render it through this.
- **Automation.** Anything that wants "render this folder" without a UI or a
  running server (scripts, and later an agent's tooling) has it.

It runs the same `RenderPhase` the pipeline does - base encode, then the
caption/overlay composite - not a reimplementation, so what it proves is what
the app does.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from avg.config.channels import Channel
from avg.core.events import PhaseFailed
from avg.core.models import ProjectDoc
from avg.core.settings_schema import resolve_channel_settings
from avg.pipeline import runner
from avg.pipeline.phase import CancellationToken


def _emit(prefix: str, payload: dict[str, Any]) -> None:
    print(f"{prefix} {json.dumps(payload)}", flush=True)


def parse_settings(pairs: list[str]) -> dict[str, Any]:
    """`["fps=12", "render_engine=ffmpeg"]` -> `{"fps": 12, "render_engine": "ffmpeg"}`.

    Values are JSON when they parse as JSON (numbers, booleans) and plain
    strings otherwise, so `ken_burns=false` and `render_engine=ffmpeg` both work.
    """
    out: dict[str, Any] = {}
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        if not sep or not key:
            raise ValueError(f"--setting expects KEY=VALUE, got {pair!r}")
        try:
            out[key] = json.loads(raw)
        except json.JSONDecodeError:
            out[key] = raw
    return out


def render_project_folder(folder: Path, settings: dict[str, Any] | None = None) -> int:
    try:
        project = ProjectDoc.model_validate_json((folder / "project.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _emit("AVG_ERROR", {"message": f"cannot read {folder / 'project.json'}: {exc}"})
        return 1
    project.folder = folder  # the folder may have moved since project.json was written

    channel = Channel(id="render-cli", label="Render", settings=dict(settings or {}))
    values = resolve_channel_settings(channel.settings, {})
    try:
        for event in runner.run(
            project, channel=channel, channel_values=values, only="render", cancel_token=CancellationToken()
        ):
            if isinstance(event, PhaseFailed):
                _emit("AVG_ERROR", {"message": f"{event.message} {event.detail}".strip()})
                return 1
    except Exception as exc:  # noqa: BLE001 - the caller needs *any* failure as a message
        _emit("AVG_ERROR", {"message": f"{type(exc).__name__}: {exc}"})
        return 1

    output = folder / "master_output.mp4"
    if not output.is_file():
        _emit("AVG_ERROR", {"message": "render reported success but produced no master_output.mp4"})
        return 1
    _emit("AVG_RENDERED", {"output": str(output)})
    return 0
