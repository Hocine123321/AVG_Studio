"""`avg.media.qa` against real videos with KNOWN defects.

Every defect is manufactured with ffmpeg, so the assertions are about what is
actually in the file rather than about a mock's return value. Tiny frames and
a few seconds each keep the whole module to a few seconds of ffmpeg time.
Skipped (not failed) where no ffmpeg can run; CI fetches one first so both
OSes exercise it.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from avg.media.environment import ffmpeg_exe
from avg.media.qa import QAError, analyze_video

W, H = 180, 320  # small, 9:16, even


def _ffmpeg_available() -> bool:
    try:
        return subprocess.run([ffmpeg_exe(), "-version"], capture_output=True, check=False).returncode == 0
    except OSError:
        return False


# CI sets AVG_REQUIRE_FFMPEG=1: there, a missing ffmpeg is a failure, not a skip.
# (A skip is invisible in a green run - it once hid 27 tests on both OSes.)
_REQUIRED = os.environ.get("AVG_REQUIRE_FFMPEG") == "1"
pytestmark = pytest.mark.skipif(not _REQUIRED and not _ffmpeg_available(), reason="no runnable ffmpeg")


@pytest.mark.skipif(not _REQUIRED, reason="only enforced where ffmpeg is mandatory (CI)")
def test_ffmpeg_is_present_where_it_is_required():
    assert _ffmpeg_available(), "AVG_REQUIRE_FFMPEG=1 but no runnable ffmpeg on PATH"


def _make(path: Path, *, video: str, audio: str | None, extra: list[str] | None = None) -> Path:
    """`video`/`audio` are lavfi filter-graph strings ending in a labelled pad."""
    graph = [f"{video}[v]"] + ([f"{audio}[a]"] if audio else [])
    argv = [ffmpeg_exe(), "-y", "-v", "error", "-filter_complex", ";".join(graph), "-map", "[v]"]
    if audio:
        argv += ["-map", "[a]", "-c:a", "aac"]
    argv += ["-c:v", "libx264", "-pix_fmt", "yuv420p", *(extra or []), str(path)]
    subprocess.run(argv, check=True)
    return path


def _pic(seconds: float) -> str:
    return f"testsrc2=s={W}x{H}:r=24:d={seconds}"


def _black(seconds: float) -> str:
    return f"color=c=black:s={W}x{H}:r=24:d={seconds}"


def _tone(seconds: float, volume: float = 2.0) -> str:
    return f"sine=f=440:d={seconds},volume={volume}"


def _silence(seconds: float) -> str:
    return f"anullsrc=r=44100:cl=mono:d={seconds}"


def _codes(report) -> set[str]:
    return {f.code for f in report.findings}


def test_a_healthy_video_has_no_findings(tmp_path):
    v = _make(tmp_path / "ok.mp4", video=f"{_pic(4)}", audio=_tone(4))
    report = analyze_video(v, expect_aspect="9:16")
    assert report.ok and report.findings == [], report.findings
    assert report.facts["width"] == W and report.facts["has_audio"]
    assert report.facts["loudness_lufs"] is not None


def test_a_black_hole_in_the_middle_is_an_error_with_its_position(tmp_path):
    v = _make(
        tmp_path / "hole.mp4",
        video=f"{_pic(2)}[a0];{_black(2)}[a1];{_pic(2)}[a2];[a0][a1][a2]concat=n=3:v=1:a=0",
        audio=_tone(6),
    )
    report = analyze_video(v)
    hole = next(f for f in report.findings if f.code == "black_frames")
    assert hole.severity == "error" and not report.ok
    assert hole.at == pytest.approx(2.0, abs=0.3) and hole.duration == pytest.approx(2.0, abs=0.3)


def test_a_short_fade_in_at_the_start_is_not_a_defect(tmp_path):
    v = _make(
        tmp_path / "fade.mp4",
        video=f"{_black(0.4)}[a0];{_pic(4)}[a1];[a0][a1]concat=n=2:v=1:a=0",
        audio=_tone(4.4),
    )
    assert "black_frames" not in _codes(analyze_video(v))


def test_dead_air_in_the_middle_is_flagged(tmp_path):
    v = _make(
        tmp_path / "gap.mp4",
        video=_pic(8),
        audio=f"{_tone(2)}[t0];{_silence(4)}[s];{_tone(2)}[t1];[t0][s][t1]concat=n=3:v=0:a=1",
    )
    gap = next(f for f in analyze_video(v).findings if f.code == "silence")
    assert gap.at == pytest.approx(2.0, abs=0.4) and gap.duration >= 3.0


def test_a_normal_narration_pause_is_not_flagged(tmp_path):
    v = _make(
        tmp_path / "pause.mp4",
        video=_pic(5),
        audio=f"{_tone(2)}[t0];{_silence(1)}[s];{_tone(2)}[t1];[t0][s][t1]concat=n=3:v=0:a=1",
    )
    assert "silence" not in _codes(analyze_video(v))


def test_a_whisper_quiet_track_is_flagged(tmp_path):
    v = _make(tmp_path / "quiet.mp4", video=_pic(4), audio=_tone(4, volume=0.3))
    assert "too_quiet" in _codes(analyze_video(v))


def test_a_clipping_track_is_flagged(tmp_path):
    v = _make(tmp_path / "clip.mp4", video=_pic(4), audio=_tone(4, volume=14))
    assert "clipping" in _codes(analyze_video(v))


def test_a_missing_audio_stream_is_an_error(tmp_path):
    v = _make(tmp_path / "mute.mp4", video=_pic(3), audio=None)
    report = analyze_video(v)
    assert "no_audio_stream" in _codes(report) and not report.ok


def test_the_wrong_aspect_ratio_is_an_error(tmp_path):
    v = _make(tmp_path / "tall.mp4", video=_pic(3), audio=_tone(3))
    assert "wrong_aspect" in _codes(analyze_video(v, expect_aspect="16:9"))
    assert "wrong_aspect" not in _codes(analyze_video(v, expect_aspect="9:16"))


def test_an_effectively_empty_video_is_an_error(tmp_path):
    v = _make(tmp_path / "blip.mp4", video=_pic(0.4), audio=_tone(0.4))
    assert "too_short" in _codes(analyze_video(v))


def test_the_report_is_plain_json_for_agents_and_the_ui(tmp_path):
    import json

    v = _make(tmp_path / "ok.mp4", video=_pic(3), audio=_tone(3))
    doc = analyze_video(v).to_dict()
    assert json.loads(json.dumps(doc)) == doc and set(doc) == {"ok", "path", "facts", "findings"}


def test_a_missing_file_is_a_qa_error_not_a_verdict(tmp_path):
    with pytest.raises(QAError):
        analyze_video(tmp_path / "nope.mp4")


def test_a_file_that_is_not_media_is_a_qa_error(tmp_path):
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not a video at all")
    with pytest.raises(QAError):
        analyze_video(junk)
