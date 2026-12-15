"""`avg-server --render-project`: argument parsing and honest failure reporting.

The success path (a real render) is covered by `tests/e2e/test_golden_path.py`
and, against the frozen binary, `tools/smoke_desktop.py render`.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from avg.render_cli import parse_settings


def test_settings_accept_json_values_and_plain_strings():
    assert parse_settings(["fps=12", "ken_burns=false", "render_engine=ffmpeg", "label=a=b"]) == {
        "fps": 12,
        "ken_burns": False,
        "render_engine": "ffmpeg",
        "label": "a=b",
    }


@pytest.mark.parametrize("bad", ["fps", "=12", ""])
def test_a_malformed_setting_is_rejected_not_ignored(bad: str):
    with pytest.raises(ValueError):
        parse_settings([bad])


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "avg.server", *args], capture_output=True, text=True, check=False, timeout=60
    )


def test_a_folder_with_no_project_reports_an_error_line_and_exits_nonzero(tmp_path: Path):
    done = _run("--render-project", str(tmp_path))
    assert done.returncode == 1
    line = next(ln for ln in done.stdout.splitlines() if ln.startswith("AVG_ERROR "))
    assert "project.json" in json.loads(line.split(" ", 1)[1])["message"]


def test_an_unreadable_project_json_is_an_error_not_a_traceback(tmp_path: Path):
    (tmp_path / "project.json").write_text("{not json")
    done = _run("--render-project", str(tmp_path))
    assert done.returncode == 1 and "AVG_ERROR " in done.stdout
    assert "Traceback" not in done.stderr
