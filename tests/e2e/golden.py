"""The golden-path harness: a fake network, canned model replies, and a project builder.

Shared by `tests/e2e/test_golden_path.py` (pytest) and
`tools/smoke_desktop.py render` (which builds a pre-render project here, then
has the FROZEN server render it). Nothing in this module needs pytest.

Everything except the network is real: providers build real requests, parse
real-shaped replies, and write real files. See the test module's docstring.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import subprocess
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from PIL import Image, ImageDraw

from avg.config.channels import Channel
from avg.core.events import PhaseFailed
from avg.core.models import ProjectDoc
from avg.core.settings_schema import get_spec, resolve_channel_settings
from avg.media.environment import ffmpeg_exe
from avg.pipeline import runner
from avg.pipeline.create import new_project, save_project
from avg.pipeline.phase import CancellationToken
from avg.pipeline.registry import REGISTRY
from avg.providers import transport as transport_mod
from avg.providers.text.router import config_from_settings
from avg.providers.voice import providers as voice_providers

NARRATION = (
    "This tiny invention quietly changed how ancient sailors found their way. [pause] "
    "Nobody expected a bronze box of gears to predict the sky decades in advance. [pause] "
    "It tracked the moon, the sun, and even the next eclipse. "
    "Two thousand years later, we are still decoding how it worked."
)
SCENES = [
    ("This tiny invention quietly changed how ancient sailors found their way. [pause]",
     "A weathered bronze mechanism glowing under lantern light", "Hook"),
    ("Nobody expected a bronze box of gears to predict the sky decades in advance. [pause]",
     "Ancient gears turning in golden light", "Reveal"),
    ("It tracked the moon, the sun, and even the next eclipse.",
     "A moon and sun aligned over an ancient sea", "Detail"),
    ("Two thousand years later, we are still decoding how it worked.",
     "Archaeologists studying a corroded bronze fragment", "Payoff"),
]

REPLIES = {
    "mock-brief": json.dumps({
        "emotional_arc": "curiosity to awe", "tone": "warm and curious",
        "angle": "a machine far ahead of its time", "notes": "keep it tight",
    }),
    "mock-script_draft": NARRATION,
    "mock-script_segmentation": "".join(
        f"@@SCENE@@\n{text}\n@@IMAGE@@\n{image}\n@@LABEL@@\n{label}\n" for text, image, label in SCENES
    ),
    "mock-director1": json.dumps({
        "image_count": len(SCENES),
        "scenes": [
            {"scene": i + 1, "role": role, "beat": "none", "visual_intent": "BACKGROUND"}
            for i, role in enumerate(["hook", "reveal", "detail", "payoff"])
        ],
        "zoom_words": [],
        "notes": "one image per scene",
    }),
    "mock-director2": json.dumps({
        "version": 1,
        "grade": {"look": "cinematic"},
        "scenes": [
            {"scene": i + 1, "motion": {"type": "zoom_out", "intensity": 0.3, "ease": "ease_out_cubic"},
             "transition_in": "cut" if i == 0 else "fade"}
            for i in range(len(SCENES))
        ],
    }),
}


# A director plan that uses vocabulary the ffmpeg engine hands to moviepy
# (a directional pan, slide and whip transitions) - the everyday case, not an
# exotic one. `build_project(variety="varied")` uses it.
DIRECTOR2_VARIED = json.dumps({
    "version": 1,
    "grade": {"look": "cinematic"},
    "scenes": [
        {"scene": 1, "motion": {"type": "zoom_out", "intensity": 0.3, "ease": "ease_out_cubic"}, "transition_in": "cut"},
        {"scene": 2, "motion": {"type": "pan_up", "intensity": 0.4, "ease": "ease_out_cubic"}, "transition_in": "slide_left"},
        {"scene": 3, "motion": {"type": "zoom_in", "intensity": 0.3, "ease": "ease_out_cubic"}, "transition_in": "whip"},
        {"scene": 4, "motion": {"type": "pan_up", "intensity": 0.3, "ease": "ease_out_cubic"}, "transition_in": "fade"},
    ],
})


def _png(prompt: str, width: int, height: int) -> bytes:
    """A valid PNG whose colour depends on the prompt, so scenes look different."""
    digest = hashlib.sha256(prompt.encode()).digest()
    image = Image.new("RGB", (width, height), (digest[0], digest[1], digest[2]))
    ImageDraw.Draw(image).rectangle([width // 4, height // 4, 3 * width // 4, 3 * height // 4], fill=(digest[3], digest[4], digest[5]))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _mp3(seconds: float) -> bytes:
    """A real mp3 of `seconds` of speech-like tone, made by the same ffmpeg the app uses."""
    result = subprocess.run(
        [ffmpeg_exe(), "-v", "error", "-f", "lavfi", "-i", f"sine=f=220:d={seconds:.2f},volume=3",
         "-ac", "1", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "96k", "-f", "mp3", "-"],
        capture_output=True, check=True,
    )
    return result.stdout


class FakeNetwork:
    """The only fake: answers the providers' HTTP calls. Records them for assertions."""

    def __init__(self, replies: dict[str, str] | None = None) -> None:
        self.calls: list[str] = []
        self.replies = {**REPLIES, **(replies or {})}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append(f"{request.method} {request.url.host}{request.url.path}")
        if request.url.host == "text.pollinations.ai" and request.url.path == "/openai":
            model = json.loads(request.content)["model"]
            reply = self.replies.get(model)
            if reply is None:
                return httpx.Response(500, json={"error": f"golden path has no canned reply for model {model!r}"})
            return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})
        if request.url.host == "gen.pollinations.ai":
            query = parse_qs(urlparse(url).query)
            prompt = unquote(request.url.path.rsplit("/", 1)[-1])
            width, height = int(query.get("width", ["576"])[0]), int(query.get("height", ["1024"])[0])
            return httpx.Response(200, content=_png(prompt, width, height), headers={"content-type": "image/png"})
        if request.url.host == "api.elevenlabs.io" and "/text-to-speech/" in request.url.path:
            text = json.loads(request.content).get("text", "")
            seconds = max(1.5, len(text.split()) * 0.32)
            audio = _mp3(seconds)
            if request.url.path.endswith("/with-timestamps"):
                step = seconds / max(1, len(text))
                return httpx.Response(200, json={
                    "audio_base64": base64.b64encode(audio).decode(),
                    "alignment": {
                        "characters": list(text),
                        "character_start_times_seconds": [round(i * step, 4) for i in range(len(text))],
                        "character_end_times_seconds": [round((i + 1) * step, 4) for i in range(len(text))],
                    },
                })
            return httpx.Response(200, content=audio, headers={"content-type": "audio/mpeg"})
        return httpx.Response(500, json={"error": f"golden path: unexpected request {request.method} {url}"})


CHANNEL_SETTINGS = {
    "brief_model": "pollinations/mock-brief",
    "script_draft_model": "pollinations/mock-script_draft",
    "script_segmentation_model": "pollinations/mock-script_segmentation",
    "director1_model": "pollinations/mock-director1",
    "director2_model": "pollinations/mock-director2",
    "image_provider": "pollinations",
    "voice_provider": "elevenlabs",
    "fps": 12,
    "render_engine": "auto",
    "ken_burns": False,
}


@contextlib.contextmanager
def fake_network(variety: str = "simple") -> Iterator[FakeNetwork]:
    """Every `Transport()` created inside the block talks to the fake, in live mode.

    Also supplies an ElevenLabs key by patching the voice module's lookup, so
    no secret store (and no OS keyring) is involved - which is what lets this
    run outside pytest, on a CI machine with no keyring at all.
    """
    fake = FakeNetwork({"mock-director2": DIRECTOR2_VARIED} if variety == "varied" else None)
    client = httpx.Client(transport=httpx.MockTransport(fake))
    real_init = transport_mod.Transport.__init__
    real_get_key = voice_providers.get_key

    def init(self, *, mode=None, fixtures_dir=None, client=client, sleep=None):
        kwargs = {"mode": "live", "fixtures_dir": fixtures_dir, "client": client}
        if sleep is not None:
            kwargs["sleep"] = sleep
        real_init(self, **kwargs)

    transport_mod.Transport.__init__ = init  # type: ignore[method-assign]
    voice_providers.get_key = lambda name: "test-key-not-real"  # type: ignore[assignment]
    try:
        yield fake
    finally:
        transport_mod.Transport.__init__ = real_init  # type: ignore[method-assign]
        voice_providers.get_key = real_get_key  # type: ignore[assignment]


def build_project(library: Path, *, through_render: bool) -> tuple[ProjectDoc, list]:
    """Run the pipeline on the fake network and return (project, events).

    `through_render=False` stops before the render phase, leaving a complete
    pre-render project folder (images, narration, plans, captions) - exactly
    what the render phase consumes.
    """
    channel = Channel(id="golden", label="Golden", settings=dict(CHANNEL_SETTINGS))
    values = resolve_channel_settings(channel.settings, {})
    project = new_project("The Antikythera Mechanism", channel, library, video_form="short")
    project.short_edge = 360  # a small frame keeps the real render to seconds
    router = config_from_settings(values, fallback_default=str(get_spec("text_model_default").default))
    phases = REGISTRY if through_render else [p for p in REGISTRY if p.key != "render"]
    events = list(
        runner.run(
            project, channel=channel, channel_values=values, router=router,
            cancel_token=CancellationToken(), phases=phases, on_phase_change=lambda: save_project(project),
        )
    )
    return project, events


def failures(events: list) -> list[tuple[str, str, str]]:
    return [(e.phase, e.message, e.detail) for e in events if isinstance(e, PhaseFailed)]
