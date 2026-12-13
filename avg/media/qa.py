"""Objective video QA - "is this video broken?", answered with no model.

A finished mp4 can be structurally fine and still unwatchable: a black hole in
the middle, a long dead-air gap, narration at a whisper, audio clipping, or
the wrong aspect ratio. None of that needs an AI to find - it is measurable,
fast and free. This module measures it, and returns *findings* (a code, a
severity, a human sentence, and where in the video) rather than a score, so a
person, the UI, or an agent can each act on the same result.

It is the cheapest line of review in the agent loop (`docs/mcp/DESIGN.md`
section 6): run it before spending anything on a model that looks at frames.

Two ffmpeg invocations, both read-only:

1. `ffprobe` for facts (duration, size, streams, codecs, frame rate).
2. ONE `ffmpeg -f null` pass with the analysis filters attached (`blackdetect`,
   `silencedetect`, `ebur128`, optionally `freezedetect`). Video and audio
   filters run on separate streams in the same pass, so a long video is
   decoded once.

Findings are deliberately conservative about *intent*. A leading/trailing
fade to black is normal; a 3-second black hole is not. Narration pauses of a
second are normal; 3 seconds of silence mid-video is not. A still image held
for five seconds is how this app makes video, so frozen-frame detection is
opt-in (`check_freeze=True`) and reported as `info` - it would otherwise fire
on every Ken-Burns-free scene.

`analyze_video` never raises for a bad *video* (that is what findings are
for); it raises only `QAError` when it cannot analyse at all (no such file, no
ffmpeg), because there is nothing true to report in that case.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from avg.media.environment import ffmpeg_exe, ffprobe_exe

Severity = Literal["error", "warn", "info"]

# Thresholds. Named, not buried, so tuning is a one-line change with a reason.
BLACK_MIN_SECONDS = 0.5  # a black stretch shorter than this is a cut, not a defect
BLACK_EDGE_SECONDS = 0.6  # black this close to the start/end is a fade, not a hole
BLACK_PIXEL_THRESHOLD = 0.10  # luma below this counts as black
SILENCE_MIN_SECONDS = 2.5  # narration breathes; 2.5s+ of nothing mid-video does not
SILENCE_EDGE_SECONDS = 1.5  # dead air at the very start/end
SILENCE_NOISE_DB = -50
FREEZE_MIN_SECONDS = 4.0
LOUDNESS_TOO_QUIET_LUFS = -26.0  # streaming norms are -14 to -16; below -26 is a whisper
LOUDNESS_TOO_LOUD_LUFS = -9.0
TRUE_PEAK_CLIP_DBFS = -0.1
ASPECT_TOLERANCE = 0.02
MIN_DURATION_SECONDS = 1.0


class QAError(RuntimeError):
    """QA could not run at all (missing file/ffmpeg) - distinct from "video is bad"."""


@dataclass(frozen=True)
class Finding:
    severity: Severity
    code: str
    message: str
    at: float | None = None  # seconds into the video, when it has a place
    duration: float | None = None


@dataclass
class QAReport:
    path: str
    facts: dict[str, Any] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """No `error` findings. Warnings are advice, not failure."""
        return not any(f.severity == "error" for f in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "path": self.path,
            "facts": self.facts,
            "findings": [asdict(f) for f in self.findings],
        }


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    except OSError as exc:  # ffmpeg missing / not executable
        raise QAError(f"could not run {argv[0]!r}: {exc}") from exc


def _fraction(value: str | None) -> float | None:
    if not value or "/" not in value:
        return None
    num, _, den = value.partition("/")
    try:
        return float(num) / float(den) if float(den) else None
    except ValueError:
        return None


def probe(path: Path) -> dict[str, Any]:
    """Facts about the file, from ffprobe. Raises `QAError` if it cannot read it."""
    result = _run(
        [ffprobe_exe(), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    )
    if result.returncode != 0:
        raise QAError(f"ffprobe could not read {path.name}: {result.stderr.strip()[-300:]}")
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = data.get("format", {})
    duration = float(fmt.get("duration") or (video or {}).get("duration") or 0.0)
    return {
        "duration": round(duration, 3),
        "size_bytes": int(fmt.get("size") or 0),
        "has_video": video is not None,
        "has_audio": audio is not None,
        "width": int(video["width"]) if video else None,
        "height": int(video["height"]) if video else None,
        "fps": round(_fraction(video.get("avg_frame_rate")) or 0.0, 3) if video else None,
        "video_codec": video.get("codec_name") if video else None,
        "pixel_format": video.get("pix_fmt") if video else None,
        "audio_codec": audio.get("codec_name") if audio else None,
        "audio_channels": int(audio["channels"]) if audio and "channels" in audio else None,
    }


# ── the single analysis pass ────────────────────────────────────────────────

_BLACK = re.compile(r"black_start:(?P<s>[\d.]+)\s+black_end:(?P<e>[\d.]+)\s+black_duration:(?P<d>[\d.]+)")
_SIL_START = re.compile(r"silence_start:\s*(?P<s>-?[\d.]+)")
_SIL_END = re.compile(r"silence_end:\s*(?P<e>-?[\d.]+)\s*\|\s*silence_duration:\s*(?P<d>[\d.]+)")
_FREEZE_START = re.compile(r"freeze_start:\s*(?P<s>[\d.]+)")
_FREEZE_DUR = re.compile(r"freeze_duration:\s*(?P<d>[\d.]+)")
_LUFS = re.compile(r"^\s*I:\s*(?P<v>-?[\d.]+)\s*LUFS", re.MULTILINE)
_LRA = re.compile(r"^\s*LRA:\s*(?P<v>-?[\d.]+)\s*LU", re.MULTILINE)
_TRUE_PEAK = re.compile(r"Peak:\s*(?P<v>-?[\d.]+|-inf)\s*dBFS")


def _analysis_pass(path: Path, *, has_audio: bool, check_freeze: bool) -> str:
    vfilters = [f"blackdetect=d={BLACK_MIN_SECONDS}:pix_th={BLACK_PIXEL_THRESHOLD}"]
    if check_freeze:
        vfilters.append(f"freezedetect=n=-60dB:d={FREEZE_MIN_SECONDS}")
    argv = [ffmpeg_exe(), "-hide_banner", "-nostats", "-i", str(path), "-vf", ",".join(vfilters)]
    if has_audio:
        argv += ["-af", f"silencedetect=n={SILENCE_NOISE_DB}dB:d={SILENCE_MIN_SECONDS / 2},ebur128=peak=true"]
    argv += ["-f", "null", "-"]
    result = _run(argv)
    if result.returncode != 0:
        raise QAError(f"ffmpeg analysis of {path.name} failed: {result.stderr.strip()[-300:]}")
    return result.stderr


def _floats(pattern: re.Pattern[str], text: str, group: str = "v") -> list[float]:
    out: list[float] = []
    for m in pattern.finditer(text):
        raw = m.group(group)
        out.append(-math.inf if raw == "-inf" else float(raw))
    return out


def analyze_video(
    path: str | Path,
    *,
    expect_aspect: str | None = None,
    expect_duration: float | None = None,
    check_freeze: bool = False,
) -> QAReport:
    """Measure `path` and return what is wrong with it, if anything.

    `expect_aspect` ("9:16", "16:9") and `expect_duration` (seconds) turn
    "this is a video" into "this is the video that was asked for".
    """
    video = Path(path)
    if not video.is_file():
        raise QAError(f"no such file: {video}")

    facts = probe(video)
    report = QAReport(path=str(video), facts=facts)
    add = report.findings.append

    if not facts["has_video"]:
        add(Finding("error", "no_video_stream", "The file has no video stream."))
        return report
    if facts["duration"] < MIN_DURATION_SECONDS:
        add(Finding("error", "too_short", f"Duration is {facts['duration']}s - effectively empty."))
        return report
    if not facts["has_audio"]:
        add(Finding("error", "no_audio_stream", "The file has no audio stream - the narration is missing."))

    width, height = facts["width"], facts["height"]
    if width % 2 or height % 2:
        add(Finding("warn", "odd_dimensions", f"{width}x{height} has an odd side; many players reject it."))
    if facts["pixel_format"] not in (None, "yuv420p", "yuvj420p"):
        add(Finding("warn", "pixel_format", f"Pixel format {facts['pixel_format']} is not widely playable (want yuv420p)."))

    if expect_aspect:
        aw, _, ah = expect_aspect.partition(":")
        want, got = int(aw) / int(ah), width / height
        if abs(got - want) / want > ASPECT_TOLERANCE:
            add(Finding("error", "wrong_aspect", f"Expected {expect_aspect}, got {width}x{height}."))
    if expect_duration and abs(facts["duration"] - expect_duration) > max(1.0, expect_duration * 0.1):
        add(Finding("warn", "unexpected_duration", f"Expected about {expect_duration:.1f}s, got {facts['duration']}s."))

    log = _analysis_pass(video, has_audio=facts["has_audio"], check_freeze=check_freeze)
    total = facts["duration"]

    for m in _BLACK.finditer(log):
        start, end, dur = float(m["s"]), float(m["e"]), float(m["d"])
        at_edge = start <= BLACK_EDGE_SECONDS or end >= total - BLACK_EDGE_SECONDS
        if at_edge and dur <= 2.0:
            continue  # a fade in/out
        add(Finding("error" if not at_edge else "warn", "black_frames",
                    f"Black video from {start:.1f}s to {end:.1f}s ({dur:.1f}s).", at=start, duration=dur))

    if facts["has_audio"]:
        starts = [float(m["s"]) for m in _SIL_START.finditer(log)]
        ends = list(_SIL_END.finditer(log))
        for i, m in enumerate(ends):
            dur, end = float(m["d"]), float(m["e"])
            start = starts[i] if i < len(starts) else max(0.0, end - dur)
            if dur < SILENCE_MIN_SECONDS:
                continue
            edge = start <= 0.05 or end >= total - 0.05
            if edge and dur < SILENCE_EDGE_SECONDS:
                continue
            add(Finding("warn", "silence", f"{dur:.1f}s of silence from {start:.1f}s.", at=start, duration=dur))
        if len(starts) > len(ends):  # silence that runs to the end of the file
            start = starts[-1]
            if total - start >= SILENCE_EDGE_SECONDS:
                add(Finding("warn", "silence", f"Silence from {start:.1f}s to the end.", at=start, duration=total - start))

        lufs = _floats(_LUFS, log)
        if lufs and math.isfinite(lufs[-1]):
            level = lufs[-1]  # the summary block is printed last
            facts["loudness_lufs"] = round(level, 1)
            lra = _floats(_LRA, log)
            if lra:
                facts["loudness_range_lu"] = round(lra[-1], 1)
            if level < LOUDNESS_TOO_QUIET_LUFS:
                add(Finding("warn", "too_quiet", f"Integrated loudness {level:.1f} LUFS is very quiet (aim near -14 to -16)."))
            elif level > LOUDNESS_TOO_LOUD_LUFS:
                add(Finding("warn", "too_loud", f"Integrated loudness {level:.1f} LUFS is very loud."))
        elif lufs:
            add(Finding("warn", "no_audible_audio", "The audio track is entirely silent."))
        peaks = _floats(_TRUE_PEAK, log)
        if peaks and math.isfinite(peaks[-1]):
            facts["true_peak_dbfs"] = round(peaks[-1], 1)
            if peaks[-1] > TRUE_PEAK_CLIP_DBFS:
                add(Finding("warn", "clipping", f"True peak {peaks[-1]:.1f} dBFS - the audio is clipping."))

    if check_freeze:
        for start, dur in zip(_floats(_FREEZE_START, log, "s"), _floats(_FREEZE_DUR, log, "d"), strict=False):
            add(Finding("info", "frozen_frames", f"Picture is static for {dur:.1f}s from {start:.1f}s.", at=start, duration=dur))

    return report
