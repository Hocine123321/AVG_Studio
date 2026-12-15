"""Golden path: all eight phases, real provider code, real render, real video.

Everything *except the network* is real here (see `golden.py`). The finished
mp4 is inspected with `avg.media.qa`, so "the app makes a watchable video" is
asserted about an actual file on every OS CI runs on.

Before this test existed, every render test in the suite replaced the render
engine with a fake, and the repo had never produced a video under test. It
immediately found that no render could succeed at all (moviepy had been
removed from the dependencies, yet `render_project` imports it first thing).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from avg.core.events import PhaseFinished
from avg.media.environment import ffmpeg_exe
from avg.media.qa import analyze_video
from tests.e2e import golden


def _ffmpeg_ok() -> bool:
    try:
        return subprocess.run([ffmpeg_exe(), "-version"], capture_output=True, check=False).returncode == 0
    except OSError:
        return False


_REQUIRED = os.environ.get("AVG_REQUIRE_FFMPEG") == "1"
pytestmark = pytest.mark.skipif(not _REQUIRED and not _ffmpeg_ok(), reason="no runnable ffmpeg")


@pytest.mark.parametrize("variety", ["simple", "varied"])
def test_a_topic_becomes_a_real_valid_video(tmp_path: Path, variety: str):
    """`simple` stays on the ffmpeg fast path; `varied` (pan, slide, whip) is
    handed to moviepy - both are everyday plans and both must produce a video."""
    with golden.fake_network(variety) as network:
        project, events = golden.build_project(tmp_path / "library", through_render=True)

    assert not golden.failures(events), golden.failures(events)
    assert len([e for e in events if isinstance(e, PhaseFinished)]) == 8

    # The providers' own code really ran against the (fake) network.
    assert any("text.pollinations.ai" in c for c in network.calls)
    assert any("gen.pollinations.ai" in c for c in network.calls)
    assert any("elevenlabs" in c for c in network.calls)

    video = project.folder / "master_output.mp4"
    assert video.is_file() and video.stat().st_size > 10_000

    report = analyze_video(video, expect_aspect=project.aspect_ratio)
    assert report.ok, report.to_dict()["findings"]
    assert report.facts["has_audio"] and report.facts["has_video"]
    assert report.facts["duration"] >= 4.0, report.facts
