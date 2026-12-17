"""FastAPI bridge between the AVG engine and the web UI.

This is the first layer allowed to face outward. Everything below it
(`avg.core`, `avg.config`, `avg.media`) is forbidden from printing or
prompting - they emit typed events, and this layer decides what actually
reaches the user, as an HTTP response or a WebSocket message.

Routes (see the task-7 and task-10.5 briefs for the exact contract):

    GET  /api/projects                          -> {"projects": [ProjectDoc-shaped dict + script_substate + render_substate, ...]}
    POST /api/projects                           -> 201 ProjectDoc (creates + starts the full pipeline)
    POST /api/projects/{project_id}/render       -> 202 {"started": true}
    POST /api/projects/{project_id}/cancel       -> {"cancelled": true}
    GET  /api/projects/{project_id}/thumbnail    -> image/jpeg
    GET  /api/projects/{project_id}/video        -> video/mp4 (honours Range -> 206)
    GET  /api/projects/{project_id}/images       -> {"images": [filename, ...]}
    GET  /api/projects/{project_id}/images/{f}   -> image/* (one file from images/)
    GET  /api/settings                           -> the settings document, plus a "suggestion"
    POST /api/settings                           -> save {"output_root": ...}, set onboarded
    GET  /api/settings/scan?path=                -> {"project_count": N} for an arbitrary path
    WS   /ws/events                              -> a stream of avg.core.events models as JSON

Construction goes exclusively through `create_app(token, output_root)` so
tests (and `avg.server`) can each build a fully isolated instance - no
module-level globals, no shared state between instances.

**The registry/media/provider chain is never imported at this module's
top level.** `avg.pipeline.registry`, `avg.media.engine`,
`avg.pipeline.runner`, `avg.pipeline.phases.render`,
`avg.pipeline.phases.writing` and `avg.providers.text.router` pull in
every phase, every provider backend and the vendored render engine -
about 133ms measured with `-X importtime`, all of it work nothing does
until a project is actually created, rendered or listed. Each stays a
local import inside the route or helper that needs it (`tests/core/
test_startup_cost.py` asserts `avg.pipeline.registry` is absent from
`sys.modules` right after `import avg.api.app`). An earlier version of
this module imported the whole chain here, two lines below where
`avg.config.legacy_import` was deferred for the same reason - which
made that earlier deferral cost nothing, since this module dragged the
identical chain back in immediately after.

One name on that list needs a caveat, so nobody reads more into it than
is true: `avg.providers.text.router` is deferred *here*, but it still
ends up in `sys.modules` anyway, because `avg.api.routes_settings`
imports `avg.providers.probe` at its own top level for the Live List,
and `probe` imports the router and the transport eagerly. Deferring
those is a separate, larger job - `probe`'s functions are monkeypatched
in several tests - and it is worth doing on its own terms rather than
smuggled into this one. What the measured 133ms refers to, and what the
test actually pins, is the registry/media/runner/phase chain above;
none of that chain is reachable from `probe`.
"""

from __future__ import annotations

import asyncio
import hmac
import threading
import traceback
from contextlib import suppress
from pathlib import Path
from collections.abc import Iterable, Iterator
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from avg.config import channels as channels_config
from avg.config.channel_defaults import default_channel_defaults_path, load_defaults
from avg.config.quick_settings import default_quick_settings_path
from avg.config.settings import SettingsDoc, load_settings, save_settings, suggest_output_root
from avg.config.settings import load_render_settings
from avg.config.user_assets import default_errors_path, default_model_prefs_path, default_working_models_path
from avg.core.error_store import ErrorStore, classify
from avg.core.errors import ErrorKind
from avg.core.model_cache import ModelCache
from avg.core.model_prefs import ModelPrefs
from avg.core.take_log import TakeLog, log_path_for
from avg.core.events import JobStarted, JobStep, PhaseFailed, ProgressEvent, RenderCancelled, RenderFinished
from avg.core.jobs import Job, JobRegistry
from avg.core.models import PhaseRecord, ProjectDoc, RenderRequest
from avg.core.settings_schema import (
    SettingValidationError,
    get_spec,
    resolve_channel_settings,
    validate_value,
)
from avg.core.takes import take_root
from avg.core.sysinfo import total_ram_gb as _total_ram_gb
from avg.media.thumbnails import IMAGE_EXTENSIONS, default_cache_dir, list_image_files, thumbnail_for
from avg.media.environment import promote_render_output, render_workspace
from avg.pipeline.create import new_project, save_project
from avg.pipeline.phase import CancellationToken

from .deps import require_token
from .routes_preview import router as preview_router
from .routes_settings import router as settings_router
from .routes_takes import router as takes_router

Event = ProgressEvent | PhaseFailed | RenderCancelled | RenderFinished


def _default_run_pipeline(
    project: ProjectDoc,
    *,
    channel: Any,
    channel_values: dict[str, Any],
    router: Any = None,
    start_from: int = 0,
    only: str | None = None,
    cancel_token: Any = None,
    on_phase_change: Any = None,
    log: Any = None,
    errors: Any = None,
    render_lease: Any = None,
) -> Iterator[Any]:
    """The real `avg.pipeline.runner.run`, behind one more level of
    indirection than every other deferred import in this module.

    Everywhere else, moving an import into the function that needs it is
    the whole fix (see the module docstring). This one cannot be a plain
    local import inside `_start_pipeline_job`'s `_worker`, because
    `tests/api/test_app.py` and `tests/api/test_projects_create.py`
    monkeypatch `avg.api.app.run_pipeline` directly to stub the pipeline out
    - that only works if `run_pipeline` is a genuine module-level attribute
    `_worker` looks up fresh on every call, not a name a local `from ...
    import` statement would shadow. Assigning `run_pipeline =
    _default_run_pipeline` below keeps that attribute real while keeping
    `avg.pipeline.runner` (and the registry chain it pulls in) out of this
    module's own import - the heavy import only happens the first time this
    wrapper is actually called, which monkeypatched tests never do.
    """
    from avg.pipeline.runner import run  # noqa: PLC0415

    return run(
        project,
        channel=channel,
        channel_values=channel_values,
        router=router,
        start_from=start_from,
        only=only,
        cancel_token=cancel_token,
        on_phase_change=on_phase_change,
        log=log,
        errors=errors,
        render_lease=render_lease,
    )


run_pipeline = _default_run_pipeline


class SettingsUpdate(BaseModel):
    """`POST /api/settings`'s body. Module-level (not nested in `create_app`)
    so FastAPI's `from __future__ import annotations`-deferred type
    resolution can actually find it via the module's globals - a class
    defined inside `create_app` is only reachable through the enclosing
    function's locals, which FastAPI's dependant analysis does not see,
    and the route silently degrades to expecting a query parameter instead
    of a JSON body."""

    output_root: str


class ArchiveRequest(BaseModel):
    """`POST /api/projects/archive` - one call for a whole selection.

    `archived` is explicit rather than a toggle: a mixed selection has no
    sensible thing to toggle to, and the caller always knows which of
    "Archive" or "Restore" the user pressed.
    """

    ids: list[str]
    archived: bool = True


class ResumeBody(BaseModel):
    """`POST /api/projects/{id}/resume`'s body.

    `from_phase` is a `avg.pipeline.registry` key, validated against `BY_KEY`
    in the route rather than typed as an enum here, so an unknown key is a 400
    naming the offending value instead of a 422 the user cannot read.
    """

    from_phase: str


class ProjectCreate(BaseModel):
    """`POST /api/projects`'s body: a topic plus any per-video overrides of
    the active channel's creative settings (`avg.core.settings_schema`'s
    `scope="channel"` ids only - anything else is rejected).

    `overrides` never touches the channel document on disk: the route below
    folds it onto a throwaway `Channel.model_copy`, never `save_channel`,
    matching `avg.config.channels`'s "a channel's document is the only
    place its settings live" rule - a per-video choice must not leak back
    into the channel every other video on it will use.
    """

    topic: str
    overrides: dict[str, Any] = Field(default_factory=dict)


# The built web UI (`cd web && npm run build`) - a sibling of `avg/` at the
# repo root, not a package resource, since it is built by npm and gitignored
# (`web/dist` and `web/node_modules`), never committed. `avg/api/app.py` ->
# parents[0] is `avg/api`, parents[1] is `avg`, parents[2] is the repo root.
WEB_DIST = Path(__file__).resolve().parents[2] / "web" / "dist"

# How long a request will wait for the startup library scan before answering
# with whatever it has. Generous: the scan is local filesystem work and this
# is a ceiling, not a delay anyone normally pays.
_LIBRARY_WAIT_S = 30.0


def _library_bytes(projects: Iterable[ProjectDoc]) -> int:
    """Total bytes across every project folder.

    Counts each project's WHOLE folder - every take's subfolder plus any
    legacy top-level artifacts - matching what the Studio header already
    reports per project, so the library total and the per-project figures
    are the same measurement at two scales rather than two different ones.

    A project whose files were removed out-of-band contributes nothing
    rather than raising: this feeds a number on a card, and one missing
    folder must not cost the whole figure.
    """
    total = 0
    for project in projects:
        folder = Path(project.folder)
        if not folder.is_dir():
            continue
        with suppress(OSError):
            total += sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
    return total


def _max_parallel(app_state: Any) -> int:
    """How many jobs may run at once. `1` reproduces this app's original
    single-slot behaviour exactly, which is both the escape hatch when a
    provider starts rate-limiting and the regression test for this change.

    Read fresh off disk on every call, deliberately - the same reasoning as
    `_app_values`'s `verbose_log`: a lowered cap is meant to take effect on
    the NEXT job, not require a restart. Every call site is a job start or a
    job teardown, the latter on a worker thread inside a `finally` - a raise
    here (a settings file that is missing, mid-write, or simply malformed)
    must never abort that promotion, so a read failure falls back to the
    single-slot default rather than propagating.
    """
    try:
        raw = load_settings(app_state.settings_path).values.get(
            "max_parallel_jobs", get_spec("max_parallel_jobs").default  # type: ignore[union-attr]
        )
        return max(1, int(str(raw)))
    except Exception:  # noqa: BLE001 - see docstring
        return 1


def _start_next_queued(app: FastAPI) -> None:
    """Start the oldest queued job, if there is room.

    Called from every teardown, so a slot freeing always moves the queue.
    First started, first served - no priority, no reordering.

    The decision (is there room, which job is oldest, flip its `queued` flag)
    happens inside `JobRegistry.promote_next`'s single lock, not here as a
    sequence of separate calls - see that method's docstring for the race
    three concurrent teardowns used to hit. `thread.start()` itself stays
    out here, deliberately outside the registry lock: only one caller can
    ever win a given job's promotion now, so there is nothing left to race,
    and starting a thread is not registry bookkeeping.
    """
    job = app.state.jobs.promote_next(_max_parallel(app.state))
    if job is not None:
        job.thread.start()


def _current_take_root(project: ProjectDoc) -> Path:
    """Where the project's CURRENT take keeps its files.

    `take_root`, never `project.folder`: a re-run take owns `takes/<id>/`,
    while take 1 and every legacy project store at the project root itself.
    Every route that reaches for a project's artifacts by id has to ask this
    question the same way, or one of them renders the previous take's files
    (`avg.pipeline.phases.render` and `avg.core.take_log` already go through
    `take_root` for exactly this reason).
    """
    if project.current_take_id is None:
        return Path(project.folder)
    return take_root(project, project.current_take_id)


def _build_render_request(
    project: ProjectDoc,
    output_root: Path,
    *,
    channel_settings: dict | None = None,
    folder: Path | None = None,
) -> RenderRequest:
    """Combine a project's folder with the legacy app's render settings.

    `folder` is where the render should actually work, and defaults to
    `project.folder`. It exists because a project's CURRENT TAKE does not
    always live there: a re-run take keeps its artifacts under
    `takes/<id>/` (`avg.core.takes.take_root`), and rendering the project
    root for such a project rendered the previous take's files, then
    published the result as the current take's video - the wrong video,
    reported as the right one.

    Slice 1 has no settings-editing UI yet (that is Task 11's territory),
    so the only `config.json` in play is the legacy one, expected as a
    sibling of `output_root` (mirroring the old app's layout: `<root>/config/
    config.json` next to `<root>/output/`). If it is missing or unreadable
    - which is every test that exercises this bridge, since they all point
    `output_root` at an empty `tmp_path` - fall back to `RenderRequest`'s
    own defaults plus what the imported project doc already knows (aspect
    ratio, short edge).
    """
    # Imported here, not at module scope: `avg.pipeline.phases.render`
    # pulls in `avg.media.engine`, which this route does not need merely to
    # build a request object - see the module docstring's note on why the
    # registry/media chain stays off `avg.api.app`'s own import.
    from avg.pipeline.phases.render import _render_kwargs  # noqa: PLC0415

    render_folder = Path(folder) if folder is not None else Path(project.folder)
    config_path = output_root.parent / "config" / "config.json"
    try:
        settings = load_render_settings(config_path, _total_ram_gb())
    except Exception:
        return RenderRequest(
            project_folder=render_folder,
            aspect_ratio=project.aspect_ratio,
            short_edge=project.short_edge,
            **_render_kwargs(channel_settings or {}),
        )

    # Merged into ONE dict rather than spread after the explicit keywords.
    # Spreading collided: `_render_kwargs` returns `fps`, `codec`,
    # `ken_burns` and `render_engine` too, so any channel that had one of
    # them set raised `RenderRequest() got multiple values for keyword
    # argument 'render_engine'` and every render returned 500. `.update()`
    # keeps the intent - the user's own channel settings win over the
    # legacy config.json, which they cannot edit from this app - without
    # the duplicate-keyword crash.
    kwargs: dict[str, object] = {
        "fps": settings.fps,
        "codec": settings.codec,
        "aspect_ratio": settings.aspect_ratio,
        "ken_burns": settings.ken_burns,
        "short_edge": settings.short_edge,
        "kb_intensity": settings.kb_intensity,
        "kb_mode": settings.kb_mode,
        "render_engine": settings.render_engine,
        "render_opts": settings.render_opts,
    }
    kwargs.update(_render_kwargs(channel_settings or {}))
    return RenderRequest(project_folder=render_folder, **kwargs)  # type: ignore[arg-type]


class _ConnectionManager:
    """Tracks connected `/ws/events` sockets and fans engine events out to them.

    A dead or slow socket must never block delivery to the others and must
    never take the whole broadcast down with it - each send is isolated, and a
    socket that fails to receive is dropped rather than retried.

    **Each socket is remembered with the event loop it was accepted on**, and
    that is the loop its sends are scheduled onto. A background job cannot use
    the loop of the REQUEST that started it: an HTTP request's loop belongs to
    that request, and by the time a render's first event is ready the response
    has long since returned. Scheduling onto it raises "Event loop is closed"
    and the event is silently dropped - which is exactly what happened to
    every event a job emitted after its own start had won a race against the
    response returning (found 2026-07-30, when adding a file write before the
    first emit made the loss deterministic).
    """

    def __init__(self) -> None:
        self._sockets: dict[WebSocket, asyncio.AbstractEventLoop] = {}

    def add(self, ws: WebSocket) -> None:
        # Called from inside the socket's own handler, so this IS its loop.
        self._sockets[ws] = asyncio.get_running_loop()

    def remove(self, ws: WebSocket) -> None:
        self._sockets.pop(ws, None)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        """Send to every socket from within an event loop.

        Kept for callers already running on the loop (the tests, and any
        future in-loop emitter). A background thread must use
        `broadcast_threadsafe` instead.
        """
        for ws in list(self._sockets):
            try:
                await ws.send_json(payload)
            except Exception:
                self._sockets.pop(ws, None)

    def broadcast_threadsafe(self, payload: dict[str, Any]) -> None:
        """Send to every socket from a worker thread.

        Each send is scheduled onto the loop that owns its socket, and
        submission order per loop is FIFO - so a client still sees events in
        the order the job emitted them. Deliberately does NOT wait for
        delivery: blocking a job thread on the event loop being serviced is
        what deadlocks a job that starts between two requests.
        """
        for ws, loop in list(self._sockets.items()):
            if loop.is_closed():
                self._sockets.pop(ws, None)
                continue
            try:
                asyncio.run_coroutine_threadsafe(self._send_one(ws, payload), loop)
            except Exception:
                self._sockets.pop(ws, None)

    async def _send_one(self, ws: WebSocket, payload: dict[str, Any]) -> None:
        try:
            await ws.send_json(payload)
        except Exception:
            self._sockets.pop(ws, None)


def _apply_terminal_event(project: ProjectDoc | None, event: Event) -> None:
    """Reflect a render's outcome in the cached ProjectDoc.

    Projects are imported once at startup (see `create_app`) precisely so
    the home grid never re-walks the output folder - but that means a
    finished/failed/cancelled render has to be folded back into the same
    cached copy by hand, or `GET /api/projects` would show stale state
    forever after the first render.
    """
    if project is None or isinstance(event, ProgressEvent):
        return

    # The phase the event actually names. `RenderFinished`/`RenderCancelled`
    # carry no phase (only Render emits them, and it is the last one), but
    # `PhaseFailed` does - and the pipeline emits it for ANY phase. Recording
    # every failure against `render` marked a run that died at Brief as
    # "Render: failed", and that record then outlived the failure: resuming
    # successfully still showed Render failed until the whole take was rerun.
    key = event.phase if isinstance(event, PhaseFailed) else "render"
    record = project.phases.get(key)
    if record is None:
        record = PhaseRecord(name=key)
        project.phases[key] = record

    if isinstance(event, RenderFinished):
        record.status = "done"
        record.error = None
        project.master_output = event.output
    elif isinstance(event, PhaseFailed):
        record.status = "failed"
        record.error = event.message
    elif isinstance(event, RenderCancelled):
        record.status = "pending"
        record.error = None


def create_app(
    token: str,
    output_root: Path,
    thumb_cache_dir: Path | None = None,
    settings_path: Path | None = None,
    channels_dir: Path | None = None,
    secrets_path: Path | None = None,
    errors_path: Path | None = None,
    model_cache_path: Path | None = None,
    model_prefs_path: Path | None = None,
    channel_defaults_path: Path | None = None,
    quick_settings_path: Path | None = None,
) -> FastAPI:
    """Build one isolated FastAPI instance.

    This is the only construction entry point - tests build a throwaway
    instance per test (see `tests/api/test_app.py`), and `avg.server` builds
    exactly one per process with a freshly generated token and the real
    output folder.

    `thumb_cache_dir` defaults to `avg.media.thumbnails.default_cache_dir()`
    (`%LOCALAPPDATA%/AVG Studio/thumbs`) - the optional override exists so
    tests can point it at a throwaway `tmp_path` instead of writing into the
    real user profile on every test run. `settings_path`, `channels_dir`
    and `secrets_path` are the same idea for `avg.config.settings`'s
    `%APPDATA%/AVG Studio/settings.json`, `avg.config.channels`'s
    `.../channels/` folder, and `avg.config.secrets`'s `.../secrets.dat` -
    all three stay `None` by default so each module resolves its own real
    default path, exactly like `settings_path` already did.
    """
    output_root = Path(output_root)
    app = FastAPI()

    # Imported here, not at module scope - see the module docstring's note
    # on why the registry/media/provider chain stays out of `avg.api.app`'s
    # own import. `MediaEngine` only ever tracks one child process (see its
    # own docstring), so building it once at construction - rather than
    # lazily on first render - keeps `/cancel` able to call `.cancel()`
    # safely no matter whether a render has ever actually started.
    from avg.media.engine import MediaEngine  # noqa: PLC0415

    app.state.token = token
    app.state.output_root = output_root
    app.state.engine = MediaEngine()
    app.state.manager = _ConnectionManager()
    app.state.thumb_cache_dir = Path(thumb_cache_dir) if thumb_cache_dir is not None else default_cache_dir()
    app.state.settings_path = Path(settings_path) if settings_path is not None else None
    app.state.channels_dir = Path(channels_dir) if channels_dir is not None else None
    app.state.secrets_path = Path(secrets_path) if secrets_path is not None else None
    # Errors live under UserAssets/Logs - see avg.config.user_assets for
    # why this default lives there rather than beside ErrorStore itself
    # (avg/core/ cannot import avg/config/). Overridable like every other
    # path so tests never write into the real profile.
    app.state.error_store = ErrorStore(
        Path(errors_path) if errors_path is not None else default_errors_path()
    )
    # Which models a probe proved working. Deliberately NOT under
    # UserAssets - a rebuildable cache, not user data; stays at its
    # pre-Slice-20 %APPDATA% location - see
    # avg.config.user_assets.default_working_models_path. NOT the same
    # file as `avg/providers/models.py`'s `model_cache.json`, which caches
    # what a provider *advertises* - see `avg.core.model_cache`'s
    # docstring.
    app.state.model_cache = ModelCache(
        Path(model_cache_path) if model_cache_path is not None else default_working_models_path()
    )
    # The Live List's user-owned data: ticks, favourites, notes. Under
    # UserAssets/Config, beside settings.json - see
    # avg.config.user_assets.default_model_prefs_path.
    app.state.model_prefs = ModelPrefs(
        Path(model_prefs_path) if model_prefs_path is not None else default_model_prefs_path()
    )
    # The app-wide defaults each scope="channel" setting resolves through
    # per field when the active channel's own document doesn't hold that
    # key (avg.core.settings_schema.resolve_channel_settings, Slice 19).
    # Its own file, beside settings.json, for the same
    # reason the error log and the model cache have theirs - and resolved to
    # a concrete path here, exactly like those two, rather than left `None`
    # for `avg.config.channel_defaults` to default internally. Left `None`
    # was the Slice 12 review's Important 5: `app.state.channel_defaults_path`
    # was useless to any reader that isn't `getattr`-defensive about it, and
    # a test client built without the override would fall through to
    # `default_channel_defaults_path()`'s real `%APPDATA%` - silently, on
    # the first future test that exercises `port-to-global` or a
    # `target: "global"` settings write without knowing to pass this one.
    app.state.channel_defaults_path = (
        Path(channel_defaults_path) if channel_defaults_path is not None else default_channel_defaults_path()
    )
    # The Quick panel's own document - a list of setting ids, resolved to a
    # concrete path here for the exact reason channel_defaults_path just
    # above is: left `None`, a test client built without the override would
    # fall through to `default_quick_settings_path()`'s real `%APPDATA%`
    # silently.
    app.state.quick_settings_path = (
        Path(quick_settings_path) if quick_settings_path is not None else default_quick_settings_path()
    )
    # One probe sweep at a time: it costs a call per model on every keyed
    # provider, and two at once would double that for nothing.
    app.state.probe_thread = None

    # The suggestion run's own single slot - one text call, and two at once
    # would just overwrite each other.
    app.state.suggest_thread = None
    # The last (or in-flight) suggestion run's outcome, surfaced on
    # `GET /api/live-list` - "idle" until the first run. A failed text call
    # is the ordinary case on this account (see CLAUDE.md), and before this
    # was added it was also a silent one. See Important 1 of the 2026-08-06
    # slice-15 review.
    app.state.suggest_status = "idle"
    app.state.suggest_error = None

    # One MONEY-SPENDING preview at a time. Its own lock, deliberately not
    # the render slot: a preview must never block a render, or be blocked by
    # one. Only `preview_voice` (on a paid provider) and `preview_image`
    # claim this - the free routes (`preview_caption`, `preview_overlay`,
    # `preview_takeover`, and `preview_voice` on Edge) claim nothing at all,
    # since they are cheap, idempotent, and routinely fire in the same tick
    # when two settings panels debounce together (Slice 14 review,
    # Important 3: serialising every preview behind one slot made a second
    # free request 409 permanently, because neither panel retries).
    app.state.preview_lock_paid = threading.Lock()

    @app.middleware("http")
    async def _record_unhandled(request: Request, call_next):
        """Every unhandled exception becomes a stored, severity-tagged error.

        Without this a 500 from a packaged build is a dead end: the user
        sees "500 internal server error", the traceback goes to a console
        that a windowed build does not have, and nothing in the app
        remembers what happened.

        Re-raises after recording. This observes; it does not swallow - a
        request that failed must still fail.
        """
        try:
            return await call_next(request)
        except Exception as exc:
            with suppress(Exception):
                app.state.error_store.record(
                    severity=classify(kind=None, status=500, source="api"),
                    source="api",
                    summary=f"{type(exc).__name__}: {exc}",
                    detail="".join(traceback.format_exception(exc)),
                    context={"path": request.url.path, "method": request.method},
                )
            raise

    # Every in-flight job, keyed by project id. Replaces the three singular
    # fields this app used to carry - `render_thread`,
    # `rendering_project_id` and `pipeline_cancel_token` - which between
    # them assumed there could only ever be one. All three are gone
    # deliberately: a leftover "current job" pointer would be silently
    # overwritten by a second job, leaving the first uncancellable.
    app.state.jobs = JobRegistry()
    # One render at a time, whatever the job cap says: `app.state.engine` is
    # a single MediaEngine tracking a single child process, and two renders
    # on one machine would contend for the same cores anyway.
    app.state.render_lease = threading.Lock()
    # The project id whose render currently owns `app.state.engine`, or None.
    # See the cancel route for why the engine's own lack of project identity
    # makes this necessary.
    app.state.engine_project_id = None

    # Imported exactly once, here, at construction time - not per-request,
    # and not behind an ASGI lifespan/startup event: TestClient only runs
    # lifespan handlers when used as a context manager (`with TestClient(...)`),
    # which the brief's own fixture does not do, and the real app only ever
    # calls create_app() once per process anyway. "Once at startup" means
    # here.
    # Scanned on a background thread, NOT here. Reading and parsing every
    # project on disk used to happen inline at construction, which meant the
    # server could not bind, `_wait_until_ready` could not return, and the
    # window could not open until the whole library had been walked - the
    # user stared at nothing for the length of a filesystem scan that has
    # nothing to do with drawing a window.
    #
    # The cost of deferring it is a brief window where the library is empty
    # and a project id is genuinely not found yet. `projects_loading` is
    # what makes that honest rather than indistinguishable from "you have no
    # projects": `GET /api/projects` reports it, and the UI says "Loading"
    # instead of "No projects yet".
    app.state.projects: dict[str, ProjectDoc] = {}
    app.state.projects_loading = True
    # Total bytes across every project folder, for Home's "Storage used"
    # card. Summed once by the background scan that is already walking this
    # tree, rather than per request: it is a full recursive stat of the whole
    # library, which is far too expensive to do on every list call and does
    # not change unless a render or an import does.
    app.state.storage_bytes = 0
    # Set once the first scan has finished, successfully or not. Requests
    # wait on this; the WINDOW never does, which is the whole point.
    app.state.library_loaded = threading.Event()

    def _load_library() -> None:
        """Scan the output root, then warm thumbnails. One thread, in order.

        Sequential and in this order on purpose: the grid needs the project
        list to show anything at all, and a thumbnail is useless before the
        card it belongs to exists.
        """
        try:
            # Imported here, not at module scope: `avg.config.legacy_import`
            # transitively pulls `avg.pipeline.registry` and so every phase,
            # provider and media module - ~0.50s measured with `-X importtime`.
            # This scan already runs on a background thread, so that cost belongs
            # on the thread, not on the path to the first window.
            from avg.config.legacy_import import import_all  # noqa: PLC0415

            report = import_all(output_root)
            app.state.projects = {p.id: p for p in report.imported}
        except Exception:
            # A library that fails to scan leaves the app usable and empty
            # rather than dead. Nothing below the API layer may print, and
            # there is no user yet to tell.
            pass
        finally:
            app.state.projects_loading = False
            # Released BEFORE the size walk below. `GET /api/projects` waits
            # on this event, and a full recursive stat of every project
            # folder is not something the library list should be held up by -
            # it is one card's number, not the grid. Overview shows a dash
            # until it lands, which is already what an absent
            # `storage_bytes` means to it.
            app.state.library_loaded.set()

        with suppress(Exception):
            app.state.storage_bytes = _library_bytes(app.state.projects.values())
        _warm_thumbnails()

    def _warm_thumbnails() -> None:
        """Generate every thumbnail once, in the background, at startup.

        Extraction shells out to ffmpeg and is lazy per request. Without this,
        a first launch loads the grid and fires one cold request per project
        at the same instant - ten ffmpeg processes at once on an 8 GB machine
        - and the images lose the race, so the user's first impression is a
        wall of empty cards that only fills in on a reload.

        Sequential on purpose: warming is background work and must not
        contend with a render for CPU. Failures are per-project and silent
        here; a genuinely missing thumbnail surfaces as the UI's fallback.
        """
        for proj in list(app.state.projects.values()):
            with suppress(Exception):
                thumbnail_for(proj, app.state.thumb_cache_dir)

    threading.Thread(target=_load_library, daemon=True, name="avg-library-load").start()

    def _app_values(_app: FastAPI) -> dict[str, Any]:
        """The app-scope settings document's values, or an empty dict.

        Read fresh off disk per job rather than cached: `verbose_log` is meant
        to be flipped and take effect on the NEXT run, without a restart. A
        failure to read it must never stop a render, hence the tolerance -
        an unreadable settings file simply means non-verbose.
        """
        try:
            return dict(load_settings(app.state.settings_path).values or {})
        except Exception:  # noqa: BLE001 - see docstring
            return {}

    def _library() -> dict[str, ProjectDoc]:
        """The project cache, once the startup scan has had its chance.

        Every by-id lookup goes through this rather than touching
        `app.state.projects` directly. Without it, deferring the scan off
        the startup path would turn "open the app straight into a project"
        into a 404 for as long as the scan took - a real race for anyone
        deep-linking, not just a test artifact.

        Blocking here is safe and blocking at construction was not: this
        waits inside ONE request, while the window and every other route
        carry on.
        """
        app.state.library_loaded.wait(_LIBRARY_WAIT_S)
        return app.state.projects

    @app.get("/api/jobs", dependencies=[Depends(require_token)])
    async def list_jobs() -> dict[str, Any]:
        """Every in-flight job, running or queued.

        A running job announces itself over `/ws/events` as it works, but a
        queued one holds no thread yet and so emits nothing at all - which
        left the screen unable to tell "waiting for a free slot" from "never
        started". Both are ordinary states now that a job over the cap is
        queued rather than refused, so both have to be visible.

        A poll rather than an event because it is a snapshot of a set, not a
        thing that happened: a client that connects late, reloads, or misses a
        broadcast still needs the whole picture, and re-deriving it from a
        stream of deltas is how a UI ends up disagreeing with the backend.
        """
        return {"jobs": app.state.jobs.snapshot()}

    @app.get("/api/projects", dependencies=[Depends(require_token)])
    async def list_projects() -> dict:
        # Waits for the first scan, but only here - a REQUEST may block on
        # the library; the window may not. That split is what makes startup
        # fast without ever answering "you have no projects" to someone who
        # has fifteen. The bound exists so a pathological library cannot
        # hang the route forever; past it, the partial list plus
        # `loading: true` is the honest answer.
        await asyncio.to_thread(app.state.library_loaded.wait, _LIBRARY_WAIT_S)

        # ``script_substate``/``render_substate`` are derived from artifacts
        # at read time, not put on ProjectDoc: the document is persisted,
        # while these display-only values must always reflect the current
        # take's files. The render one answers "base video only" versus
        # "overlays and captions baked in too" - see
        # `avg.pipeline.phases.render.render_substate`.
        #
        # Imported here, not at module scope - see the module docstring's
        # note on why the registry/media/provider chain stays out of
        # `avg.api.app`'s own import. This route pays it on the first list
        # request, well after the window is already showing something real.
        from avg.pipeline.phases.render import render_substate  # noqa: PLC0415
        from avg.pipeline.phases.writing import script_substate  # noqa: PLC0415

        projects = []
        for project in app.state.projects.values():
            # `take_root`, not `take_folder`: take 1 of a project created
            # after Slice 8 stores its artifacts in the project folder
            # itself, so naming `takes/1/` here would look at an empty
            # directory and report every script as pending.
            root = (
                take_root(project, project.current_take_id)
                if project.current_take_id is not None
                else Path(project.folder)
            )
            projects.append(
                {
                    **project.model_dump(mode="json"),
                    "script_substate": script_substate(root / "script"),
                    "render_substate": render_substate(root),
                }
            )
        return {
            "projects": projects,
            "loading": bool(app.state.projects_loading),
            # Zero until the scan finishes, which `loading` is what
            # distinguishes from a genuinely empty library.
            "storage_bytes": int(app.state.storage_bytes),
        }

    @app.post("/api/projects/archive", dependencies=[Depends(require_token)])
    async def archive_projects(body: ArchiveRequest) -> dict:
        """Archive or unarchive a set of projects in one call.

        A set rather than one id per request because Home's select bar acts
        on a selection: five separate PATCHes could half-succeed and leave
        the user looking at a partially-applied bulk action. Unknown ids are
        a 404 naming them, checked before anything is written - so this
        either applies to every id or to none.

        Archiving hides a project from Home's default view and does nothing
        else. No file moves, nothing is deleted, and it is reversible by
        sending the same ids with `archived: false`.
        """
        library = _library()
        unknown = [pid for pid in body.ids if pid not in library]
        if unknown:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail=f"unknown project(s): {unknown}"
            )
        for pid in body.ids:
            project = library[pid]
            project.archived = body.archived
            save_project(project)
        return {"archived": body.archived, "ids": list(body.ids)}

    def _start_pipeline_job(
        project: ProjectDoc,
        *,
        channel: Any,
        router_config: Any,
        start_from: int,
        run_project: ProjectDoc | None = None,
    ) -> None:
        """Run the pipeline against `project` on the single job thread.

        Extracted from `POST /api/projects` so `POST /{id}/resume` runs the
        SAME worker rather than a copy: the two differ only in `start_from`,
        and a copy would let them drift on the parts that matter - the run
        log's lifetime, the failure recording, the take's `master_output`
        hand-off, and the `finally` that frees the job slot.

        `run_project` is what the runner works on, when it is not `project`
        itself. A resume of a take that owns its folder (`storage="own"`)
        hands in a shadow whose `folder` is that take's folder and whose
        `phases` IS the take's own dict; every save still writes the real
        `project`'s `project.json`, which is the only document on disk. This
        is the same split `avg.api.routes_takes.create_take` already makes,
        and for the same reason: otherwise a resume wrote into the project
        root and advanced records belonging to a different take.

        The caller has already checked `app.state.jobs.is_running(project.id)`
        and answered 409 for a repeat of the SAME project; this does not
        re-check, because both callers hold the event loop between that
        check and here, so nothing else can take that project's slot. A
        second, different project may still be starting concurrently now
        that jobs are capped rather than single-slot - that is what
        `app.state.jobs` (added below) exists to track.
        """
        cancel_token = CancellationToken()
        target = run_project if run_project is not None else project

        # Resolved once, here, rather than inside `_worker`: `channel` is a
        # `model_copy` the route already built (`effective_channel` for a
        # fresh project, or the plain active channel for a resume), so this
        # is the one place per run that both halves of `resolve_channel_settings`
        # (Slice 19 §2.3) - the channel's own document and the app-wide
        # defaults document - are both in hand together.
        channel_values = resolve_channel_settings(
            channel.settings, load_defaults(app.state.channel_defaults_path)
        )

        # One run log for this job, on the take the run belongs to. Built here
        # rather than inside the worker so the route can fail loudly if the
        # path is wrong, and closed in the worker's `finally`.
        take_log = TakeLog(
            log_path_for(project, project.current_take_id or 1),
            verbose=bool(_app_values(app).get("verbose_log")),
        )

        def _emit(event: Any) -> None:
            """Broadcast one event from the worker thread.

            Through the manager, which schedules each send onto the loop that
            owns its socket. This used to schedule onto the loop of the
            REQUEST that started the job - a loop that closes the moment the
            201 is returned, after which every event was dropped with "Event
            loop is closed" and nothing said so.
            """
            with suppress(Exception):
                app.state.manager.broadcast_threadsafe(event.model_dump(mode="json"))

        def _log(event: Any) -> None:
            """Log one event, and record it if it is a failure.

            Called from the one place events funnel through, so the log, the
            socket and the error panel cannot describe different runs. Before
            this, TWO call sites fed the error store - the HTTP middleware and
            the UI's own POST - so a phase that failed mid-run left nothing in
            the panel the user opens when something breaks.
            """
            with suppress(Exception):
                take_log.event(event.model_dump(mode="json"))
            if isinstance(event, PhaseFailed):
                with suppress(Exception):
                    app.state.error_store.record(
                        # `.value`, not `str()`: ErrorKind is a str-Enum, so `str()` gives
                        # "ErrorKind.bug" and `classify` matches none of its
                        # names - which silently filed every failure as `low`.
                        severity=classify(kind=event.kind.value, status=None, source="pipeline"),
                        source="pipeline",
                        summary=f"{event.phase} failed: {event.message}",
                        detail=event.detail or "",
                        context={
                            "project_id": event.project_id,
                            "take_id": str(project.current_take_id or ""),
                            "phase": event.phase,
                        },
                    )

        def _worker() -> None:
            # Imported here, not at module scope - see the module docstring's
            # note on why the registry/media/provider chain stays out of
            # `avg.api.app`'s own import. This runs on the background job
            # thread, after the route has already returned its 201/202, so
            # nothing waiting on the response pays for it.
            #
            # `run_pipeline` itself is NOT imported here: it is looked up as
            # a module global below (`avg.pipeline.runner.run` via the
            # `_default_run_pipeline` wrapper near the top of this module),
            # because `tests/api/test_app.py` and `tests/api/
            # test_projects_create.py` monkeypatch `avg.api.app.run_pipeline`
            # directly - a local import here would shadow that name and the
            # patch would silently stop taking effect.
            from avg.providers import transport as transport_mod  # noqa: PLC0415

            # Every outbound provider call this run makes lands on this log -
            # see `avg.providers.transport.CURRENT_TAKE_LOG` for why the handle
            # is module-level rather than threaded through every provider.
            transport_mod.CURRENT_TAKE_LOG = take_log
            try:
                # A pipeline has no preparation step - it starts working
                # immediately - but it still has to say it began, or the
                # status pill has nothing to show until the first phase
                # emits progress.
                take_log.info(
                    "job started",
                    kind="pipeline",
                    project=project.id,
                    take=project.current_take_id,
                    topic=project.title,
                )
                _emit(JobStarted(project_id=project.id, kind="pipeline"))
                # `target` is `project` itself for a fresh run, and a shadow
                # pointing at the resumed take's own folder otherwise.
                # `run_pipeline` mutates `target.phases[key]` records in place
                # (see `avg.pipeline.runner.run`'s own docstring), and that
                # dict IS the take's (`avg.core.takes.alias_root_take_phases`
                # for take 1, the reference `routes_takes.create_take` passes
                # for every other), so a `GET /api/projects` - or this very
                # object - already reflects each phase's outcome as it
                # happens, with no separate `_apply_terminal_event` step.
                for event in run_pipeline(
                    target,
                    channel=channel,
                    channel_values=channel_values,
                    router=router_config,
                    start_from=start_from,
                    cancel_token=cancel_token,
                    on_phase_change=lambda: save_project(project),
                    log=take_log,
                    errors=app.state.error_store,
                    render_lease=app.state.render_lease,
                ):
                    _log(event)
                    _emit(event)
            except BaseException as exc:
                # A worker-thread crash used to vanish: the HTTP middleware
                # only ever saw request exceptions, and this thread has no
                # request. Recorded in both places, then re-raised - this
                # observes, it does not swallow.
                detail = "".join(traceback.format_exception(exc))
                take_log.error(f"{type(exc).__name__}: {exc}", detail=detail)
                with suppress(Exception):
                    app.state.error_store.record(
                        severity="critical",
                        source="pipeline",
                        summary=f"pipeline worker crashed: {type(exc).__name__}: {exc}",
                        detail=detail,
                        context={"project_id": project.id},
                    )
                raise
            finally:
                take_log.info("job finished")
                take_log.close()
                transport_mod.CURRENT_TAKE_LOG = None
                # Take 1 shares `project.phases` by reference (see
                # `avg.core.takes.alias_root_take_phases`), so its phase
                # records are already current. `master_output` is a value,
                # not a dict, so it is copied across here - a take that
                # finished a render must own its output path or the take
                # strip shows a finished take with nothing to play.
                #
                # `target` first: a resumed take's render wrote the path onto
                # the shadow the runner was given, and the real document is
                # only what lands on disk.
                if target is not project and target.master_output is not None:
                    project.master_output = target.master_output
                take = next((t for t in project.takes if t.id == project.current_take_id), None)
                if take is not None and project.master_output is not None:
                    take.master_output = project.master_output
                with suppress(Exception):
                    save_project(project)
                app.state.jobs.remove(project.id)
                _start_next_queued(app)

        cap = _max_parallel(app.state)
        at_capacity = app.state.jobs.count_running() >= cap
        thread = threading.Thread(target=_worker, daemon=True, name=f"avg-pipeline-{project.id}")
        app.state.jobs.add(
            Job(
                project_id=project.id,
                kind="pipeline",
                thread=thread,
                cancel_token=cancel_token,
                queued=at_capacity,
            )
        )
        if not at_capacity:
            thread.start()

    @app.post("/api/projects", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_token)])
    async def create_project(body: ProjectCreate) -> ProjectDoc:
        """Create a project for `body.topic` under the active channel, then
        run the whole pipeline (`avg.pipeline.registry.REGISTRY`, phase 0
        on) against it on a background thread - the exact
        drain-a-generator-and-broadcast pattern `start_render` below already
        uses for `MediaEngine.render()`, reused rather than duplicated (see
        this module's docstring on why that split exists). Returns the
        freshly created `ProjectDoc` immediately, well before the pipeline
        itself finishes, so the caller can navigate to Studio and watch it
        run over `/ws/events`.
        """
        # Imported here, not at module scope - see the module docstring's
        # note on why the registry/media/provider chain stays out of
        # `avg.api.app`'s own import.
        from avg.providers.text.router import config_from_settings  # noqa: PLC0415

        topic = body.topic.strip()
        if not topic:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="topic must not be empty")

        active_id = channels_config.active_channel_id(app.state.settings_path)
        if active_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="no active channel — activate a channel before creating a video",
            )
        channel = channels_config.get_channel(active_id, app.state.channels_dir)
        if channel is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"active channel {active_id!r} no longer exists",
            )

        # Validate every override against the catalogue and fold it onto a
        # THROWAWAY copy of the channel's RESOLVED settings (Slice 19 §2.3) -
        # `channel` itself is never mutated or saved (see `ProjectCreate`'s
        # docstring above). Starting from `resolve_channel_settings`'s
        # output rather than the channel's own raw `.settings` is what the
        # spec's §5.2 footnote named as a real divergence ("`create_project`
        # folds overrides onto `channel.settings` while the Settings screen
        # resolves through `_channel_values`") - without it, a channel that
        # owns no opinion on a key would silently see the SettingSpec's own
        # hardcoded default here while every other surface saw the app-wide
        # `channel_defaults.json` value for that same key.
        resolved = resolve_channel_settings(channel.settings, load_defaults(app.state.channel_defaults_path))
        effective_settings = dict(resolved)
        for setting_id, raw_value in body.overrides.items():
            spec = get_spec(setting_id)
            if spec is None or spec.scope != "channel":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"{setting_id!r} is not a per-video creative setting",
                )
            try:
                effective_settings[setting_id] = validate_value(spec, raw_value)
            except SettingValidationError as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        effective_channel = channel.model_copy(update={"settings": effective_settings})

        # Built here, not inside the worker: a malformed 'provider/model'
        # setting is a bad request, and must be a 400 the user sees rather
        # than a phase that fails minutes later. Until this existed the
        # runner was handed `router=None` and every text phase died on
        # `None.phases` - the whole per-phase routing layer was unreachable.
        try:
            router_config = config_from_settings(
                effective_channel.settings,
                # Channels written before the models group existed have no
                # `text_model_default` key; the catalogue's own default is
                # what they get, not an error.
                fallback_default=str(get_spec("text_model_default").default),  # type: ignore[union-attr]
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        # Only the SAME project is refused now - two runs of one project
        # would fight over the same folder and the same project.json, which
        # `save_project` writes atomically but does not arbitrate. A
        # different project starting concurrently is exactly what the job
        # cap (`app.state.jobs`, `max_parallel_jobs`) now allows.
        project = new_project(
            topic,
            effective_channel,
            app.state.output_root,
            video_form=str(effective_settings.get("video_form", "shortform")),
        )
        if app.state.jobs.has_job(project.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"project {project.id!r} already has work in flight",
            )
        app.state.projects[project.id] = project

        _start_pipeline_job(
            project,
            channel=effective_channel,
            router_config=router_config,
            start_from=0,
        )

        return project

    @app.post(
        "/api/projects/{project_id}/resume",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(require_token)],
    )
    async def resume_project(project_id: str, body: ResumeBody) -> dict[str, Any]:
        """Continue the project's current take, from `from_phase` onward.

        **NOT a clone.** `POST /takes` with `reroll_from` was what the UI
        called for this, and it created a take per press - one project on disk
        carries takes 2 through 6, each holding the same four script files,
        which is the same Continue button pressed five times.

        The distinction the UI was missing: re-running a phase that already
        FINISHED needs a new take, because that take's artifacts are what
        would be overwritten. Continuing a phase that never finished has
        nothing to protect, so it runs in the take the user is looking at.

        Takes the same single job slot as `POST /api/projects` and `/render`,
        so a second press while one runs is a 409.
        """
        # Imported here, not at module scope - see the module docstring's
        # note on why the registry/media/provider chain stays out of
        # `avg.api.app`'s own import.
        from avg.pipeline.registry import BY_KEY  # noqa: PLC0415
        from avg.providers.text.router import config_from_settings  # noqa: PLC0415

        project = _library().get(project_id)
        if project is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such project")

        phase = BY_KEY.get(body.from_phase)
        if phase is None:
            # The key comes from a client and `start_from` is an id into
            # REGISTRY, so an unknown one must be a 400 naming the offender -
            # never a silent run from zero that redoes the whole video.
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"unknown phase {body.from_phase!r}",
            )

        if app.state.jobs.has_job(project.id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"project {project.id!r} already has work in flight",
            )

        # Resolved the same way `POST /api/projects` does it - id first, then
        # the document - rather than through a second helper.
        active_id = channels_config.active_channel_id(app.state.settings_path)
        channel = channels_config.get_channel(active_id, app.state.channels_dir) if active_id else None
        if channel is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="no active channel — activate a channel before resuming",
            )
        try:
            router_config = config_from_settings(
                channel.settings,
                fallback_default=str(get_spec("text_model_default").default),  # type: ignore[union-attr]
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        # A resume continues the CURRENT TAKE, so it has to run in that take's
        # own folder and advance THAT take's records. For take 1 (and every
        # legacy project) that is `project.folder` and `project.phases` -
        # already the same object, via `alias_root_take_phases` - so the real
        # document is used as-is. A take that owns its folder (`storage="own"`,
        # what every re-run gets) is different: the run has to write into
        # `takes/<id>/` and mutate that take's `phases` dict, or "Continue"
        # would fill the project root with another take's leftovers and report
        # progress on records the screen is not showing. This is the same
        # shadow `routes_takes.create_take` builds, and the same split
        # `avg.pipeline.runner` documents for `on_phase_change`.
        current_take = next(
            (t for t in project.takes if t.id == project.current_take_id), None
        )
        run_project: ProjectDoc | None = None
        if current_take is not None and current_take.storage == "own":
            # The take's own aspect ratio, when it recorded one: a re-run can
            # switch video_form, so the project's current value may describe a
            # different take entirely.
            ratio = project.aspect_ratio
            form = current_take.settings_snapshot.get("video_form")
            if isinstance(form, str) and form:
                from avg.pipeline.create import derive_aspect_ratio  # noqa: PLC0415

                ratio = derive_aspect_ratio(form)
            run_project = project.model_copy(
                update={
                    "folder": take_root(project, current_take.id),
                    "phases": current_take.phases,
                    "master_output": current_take.master_output,
                    "aspect_ratio": ratio,
                }
            )

        _start_pipeline_job(
            project,
            channel=channel,
            router_config=router_config,
            start_from=phase.id,
            run_project=run_project,
        )
        return {"take_id": project.current_take_id, "from_phase": body.from_phase}

    @app.get("/api/settings", dependencies=[Depends(require_token)])
    async def get_settings() -> dict:
        # Read straight from disk (not app.state) - this is the one small
        # document this app owns, and there is no in-memory copy to drift
        # from it between requests. `suggest_output_root` is recomputed
        # every call rather than cached, since it does its own directory
        # walk and the welcome screen's whole point is a fresh, honest count.
        doc = load_settings(app.state.settings_path)
        path, count, source = suggest_output_root()
        return {
            **doc.model_dump(),
            "suggestion": {"path": str(path), "project_count": count, "source": source},
        }

    @app.post("/api/settings", dependencies=[Depends(require_token)])
    async def post_settings(body: SettingsUpdate) -> dict:
        root = Path(body.output_root).expanduser()
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"can't use {root} as a library folder: {exc}",
            ) from exc

        doc = SettingsDoc(output_root=str(root), onboarded=True)
        save_settings(doc, app.state.settings_path)

        # Adopt the new root in this already-running process, exactly what
        # create_app does at startup - so "Start" works immediately and
        # never requires relaunching the app to see the chosen library.
        app.state.output_root = root
        from avg.config.legacy_import import import_all  # noqa: PLC0415 - see the scan worker

        report = import_all(root)
        app.state.projects = {p.id: p for p in report.imported}
        app.state.storage_bytes = _library_bytes(app.state.projects.values())
        app.state.projects_loading = False
        threading.Thread(target=_warm_thumbnails, daemon=True, name="avg-thumb-warm-onboard").start()

        return doc.model_dump()

    @app.get("/api/settings/scan", dependencies=[Depends(require_token)])
    async def scan_settings(path: str) -> dict:
        # Powers the live count next to Browse's chosen folder - tolerates a
        # path that doesn't exist yet (import_all does) rather than 404ing,
        # since a not-yet-created folder is a perfectly valid choice (it
        # will be created on accept, see POST /api/settings above).
        from avg.config.legacy_import import import_all  # noqa: PLC0415 - see the scan worker

        count = len(import_all(Path(path).expanduser()).imported)
        return {"project_count": count}

    @app.post(
        "/api/projects/{project_id}/render",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(require_token)],
    )
    async def start_render(project_id: str) -> dict:
        project = _library().get(project_id)
        if project is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown project")

        if app.state.jobs.has_job(project_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"project {project_id!r} already has work in flight",
            )

        # The active channel's render_threads, when a channel is active -
        # a direct /render has no channel context of its own, so it reads
        # the same setting the pipeline's render phase would have used.
        active_id = channels_config.active_channel_id(app.state.settings_path)
        channel = channels_config.get_channel(active_id, app.state.channels_dir) if active_id else None
        # The CURRENT TAKE's own folder, not `project.folder`. A project whose
        # current take is a re-run keeps its images, audio and render plan
        # under `takes/<id>/`; rendering the project root for such a project
        # used the previous take's files and then published the result as the
        # current take's video. Take 1 (and every legacy project) stores at
        # the project root, so `take_root` answers `project.folder` there.
        render_folder = _current_take_root(project)
        req = _build_render_request(
            project,
            app.state.output_root,
            channel_settings=(channel.settings if channel else None),
            folder=render_folder,
        )

        def _emit(event: Any) -> None:
            """Broadcast one event from the worker thread.

            Deliberately does NOT apply `_apply_terminal_event` - that
            function creates a `render` PhaseRecord for anything that is not a
            ProgressEvent, so routing a JobStarted through it would invent a
            render record on a project that has not rendered anything.

            Submitted, never waited on: submission order per socket is FIFO so
            the sequence a client sees is still exact, while blocking on
            delivery would make this worker depend on the loop being serviced
            right now - which deadlocks the moment a job starts between two
            requests.
            """
            with suppress(Exception):
                app.state.manager.broadcast_threadsafe(event.model_dump(mode="json"))

        take_log = TakeLog(
            log_path_for(project, project.current_take_id or 1),
            verbose=bool(_app_values(app).get("verbose_log")),
        )

        def _worker() -> None:
            # Imported here, not at module scope - see the module docstring's
            # note on why the registry/media/provider chain stays out of
            # `avg.api.app`'s own import. This runs on the background job
            # thread, after the route has already returned its 202.
            from avg.providers import transport as transport_mod  # noqa: PLC0415

            transport_mod.CURRENT_TAKE_LOG = take_log
            try:
                # Announced before a single file is touched: preparing the
                # workspace is the part that used to look like a hang.
                take_log.info("job started", kind="render", project=project_id)
                _emit(JobStarted(project_id=project_id, kind="render"))
                _emit(
                    JobStep(
                        project_id=project_id,
                        step="preparing",
                        detail="Preparing the render workspace",
                    )
                )
                # Renders run against a disposable COPY of the project, never
                # the folder itself. render_project writes master_output.mp4
                # into the folder it is given, so rendering in place would
                # overwrite the finished video the user already has - their
                # actual work, with no undo - while the render is still
                # running, and a render that then failed would have destroyed
                # it for nothing.
                #
                # `_drain_render` publishes the finished file back into the
                # real folder the moment the engine reports it, while the
                # workspace still exists, and emits the event naming THAT
                # path. Without that step a successful `/render` reported a
                # finished video and then deleted it with the workspace.
                with render_workspace(req.project_folder) as workspace:
                    finished = _run_render(
                        req.model_copy(update={"project_folder": workspace}),
                        req.project_folder,
                    )
                if finished is not None:
                    # `_apply_terminal_event` already put the published path
                    # on the cached project; a take keeps its own copy of that
                    # value, so it is synced here rather than being left to
                    # show a finished render with nothing to play.
                    project = app.state.projects.get(project_id)
                    if project is not None:
                        take = next(
                            (t for t in project.takes if t.id == project.current_take_id), None
                        )
                        if take is not None:
                            take.master_output = project.master_output
                        with suppress(Exception):
                            save_project(project)
            except BaseException as exc:
                detail = "".join(traceback.format_exception(exc))
                take_log.error(f"{type(exc).__name__}: {exc}", detail=detail)
                with suppress(Exception):
                    app.state.error_store.record(
                        severity="critical",
                        source="pipeline",
                        summary=f"render worker crashed: {type(exc).__name__}: {exc}",
                        detail=detail,
                        context={"project_id": project_id},
                    )
                raise
            finally:
                take_log.info("job finished")
                take_log.close()
                transport_mod.CURRENT_TAKE_LOG = None
                app.state.jobs.remove(project_id)
                _start_next_queued(app)

        def _log_stderr(text: str) -> None:
            """The vendored engine's own diagnosis, straight onto the log.

            This route drives MediaEngine directly rather than through the
            render PHASE, so it needs its own forwarding - without it, a
            /render job's stderr goes nowhere while a pipeline render's is
            recorded.
            """
            take_log.error("render stderr", detail=text)

        def _run_render(req: RenderRequest, real_folder: Path) -> bool:
            """Drain one render in the workspace. True if it published a video.

            `real_folder` is the project's own folder. `req` names the
            disposable workspace, so a finished `master_output.mp4` has to be
            moved out of it before this returns - see `promote_render_output`.
            """
            # One render at a time, however many pipelines are in flight.
            # `MediaEngine` spawns a child process, and two of those would
            # contend for the same cores and the same vendored ffmpeg. The
            # pipeline's own Render phase takes this same lease (see
            # `avg.pipeline.phases.render`), so a `/render` job and a
            # full-pipeline run line up against each other and not just
            # against their own kind.
            #
            # Held across the WHOLE drain and released only by leaving this
            # `with`. Releasing when the last event arrives rather than when
            # the generator finishes would let a second child be spawned
            # while the first was still being joined.
            if app.state.render_lease.locked():
                _emit(
                    ProgressEvent(
                        project_id=project_id,
                        percent=0,
                        message="Waiting for another render to finish...",
                    )
                )
            with app.state.render_lease:
                # Whose render the shared engine is actually driving right
                # now. `MediaEngine` tracks a child process but no project
                # identity, so without this the cancel route below cannot
                # tell "this project's render is the one encoding" from
                # "this project's render is still waiting its turn" - and it
                # would terminate the wrong project's ffmpeg child. Set only
                # inside the lease, cleared in a `finally`, so it is never
                # left naming a render that has finished.
                app.state.engine_project_id = project_id
                try:
                    return _drain_render(req, real_folder)
                finally:
                    app.state.engine_project_id = None

        def _drain_render(req: RenderRequest, real_folder: Path) -> bool:
            """Forward every event, publishing a finished video on the way.

            Returns whether a usable video reached the project folder. A
            plain `for` loop that is never broken out of early - this is what
            guarantees `MediaEngine.render`'s generator (and the child-process
            join in its `finally`) runs to completion even when it ends in
            PhaseFailed or RenderCancelled rather than RenderFinished. Nobody
            else consumes this generator, so if this loop stopped early the
            child would never be joined.
            """
            published = False
            for event in app.state.engine.render(req, project_id, on_stderr=_log_stderr):
                if isinstance(event, RenderFinished):
                    # The engine names a file in the disposable workspace,
                    # which is deleted when this job's `with` closes. Moving
                    # it into the project HERE, while it is still on disk, is
                    # what makes a finished render something the user keeps -
                    # and the event is re-stamped with the path it landed on,
                    # since the workspace one is about to stop existing.
                    target = promote_render_output(req.project_folder, real_folder)
                    if target is None:
                        with suppress(Exception):
                            app.state.error_store.record(
                                severity="needs_review",
                                source="pipeline",
                                summary="render finished but produced no usable video",
                                detail=f"expected {event.output}",
                                context={"project_id": project_id, "phase": "render"},
                            )
                        event = PhaseFailed(
                            project_id=project_id,
                            phase="render",
                            kind=ErrorKind.bug,
                            message="the render finished without producing a usable video",
                            detail="master_output.mp4 was missing or truncated",
                        )
                    else:
                        published = True
                        event = event.model_copy(
                            update={"output": target, "size_bytes": target.stat().st_size}
                        )

                if isinstance(event, PhaseFailed):
                    with suppress(Exception):
                        app.state.error_store.record(
                            # `.value`, not `str()`: ErrorKind is a str-Enum,
                            # so `str()` gives "ErrorKind.bug" and `classify`
                            # matches none of its names - which silently filed
                            # every failure as `low`.
                            severity=classify(kind=event.kind.value, status=None, source="pipeline"),
                            source="pipeline",
                            summary=f"render failed: {event.message}",
                            detail=event.detail or "",
                            context={"project_id": project_id, "phase": "render"},
                        )
                # Both the broadcast and the cached-project update are
                # suppressed: neither may abort this `for` loop early, because
                # that would skip the rest of the drain and leave the child
                # process unjoined.
                #
                # Logged after the re-stamp above, so the run log names where
                # the video actually landed - never the workspace path, which
                # no longer exists by the time anyone reads the log.
                with suppress(Exception):
                    take_log.event(event.model_dump(mode="json"))
                _emit(event)
                with suppress(Exception):
                    _apply_terminal_event(app.state.projects.get(project_id), event)
            return published

        cap = _max_parallel(app.state)
        at_capacity = app.state.jobs.count_running() >= cap
        thread = threading.Thread(target=_worker, daemon=True, name=f"avg-render-{project_id}")
        app.state.jobs.add(
            Job(
                project_id=project_id,
                kind="render",
                thread=thread,
                cancel_token=None,
                queued=at_capacity,
            )
        )
        if not at_capacity:
            thread.start()
        return {"started": True}

    @app.post("/api/projects/{project_id}/cancel", dependencies=[Depends(require_token)])
    async def cancel_render(project_id: str) -> dict:
        if project_id not in _library():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown project")

        # A queued job never started - see `JobRegistry.drop_if_queued`. This
        # is the only thing that actually stops one: a queued `/render` job
        # has no `cancel_token` to set, and a queued pipeline job would still
        # be promoted and run to its first phase boundary before a token
        # would even be checked.
        if app.state.jobs.drop_if_queued(project_id):
            return {"cancelled": True}

        # Looked up per-project now that several jobs can be in flight at
        # once - `app.state.jobs.get` rather than a single process-wide
        # token, so cancelling one project's run can never reach another's.
        job = app.state.jobs.get(project_id)
        if job is None:
            # Already finished, or never existed - nothing to cancel.
            return {"cancelled": True}

        # `app.state.engine` tracks ONE child process for the whole app and
        # is only ever driven by a direct `/render` job (`kind == "render"`)
        # - a full-pipeline run's Render phase spawns and cancels its own
        # local `MediaEngine` instance via `job.cancel_token`, never this
        # one. Calling `.cancel()` unconditionally used to terminate
        # whichever render currently held the lease, including the ffmpeg
        # child of a completely different project than the one this request
        # named - or a project whose own job was a pipeline run that hadn't
        # even reached the render phase yet.
        # ...and only when THIS project's render is the one the shared engine
        # is currently driving. At the default cap of two, a second `/render`
        # job registers as running while it blocks on the lease; cancelling
        # that waiting job used to call `.cancel()` anyway and kill the
        # actively-encoding first project's child. Deterministic, not a race.
        if job.kind == "render" and getattr(app.state, "engine_project_id", None) == project_id:
            app.state.engine.cancel()

        # Best-effort for a full-pipeline run - a no-op for a `/render` job,
        # which is built with `cancel_token=None`. The runner checks this
        # between phases (see `avg.pipeline.runner.run`'s docstring); the
        # render phase itself also checks it per event, which is how a
        # cancel reaches a render already in progress without waiting for
        # the next phase boundary.
        if job.cancel_token is not None:
            job.cancel_token.cancel()
        return {"cancelled": True}

    @app.get("/api/projects/{project_id}/thumbnail", dependencies=[Depends(require_token)])
    def project_thumbnail(project_id: str) -> FileResponse:
        # A plain `def` (not `async def`) - FastAPI runs synchronous path
        # operations in a worker thread automatically, so the blocking
        # ffmpeg/ffprobe subprocess calls inside thumbnail_for() never stall
        # the event loop (and, with it, every other in-flight request,
        # including the WebSocket carrying live render progress).
        project = _library().get(project_id)
        if project is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown project")

        thumb = thumbnail_for(project, app.state.thumb_cache_dir)
        if thumb is None:
            # No master_output.mp4 AND no image in images/ (or ffmpeg itself
            # is missing) - the UI's own placeholder covers this, so a plain
            # 404 is honest rather than synthesizing a fake image.
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no thumbnail available")
        return FileResponse(thumb, media_type="image/jpeg")

    @app.get("/api/projects/{project_id}/video", dependencies=[Depends(require_token)])
    def project_video(project_id: str) -> FileResponse:
        # FileResponse honours an incoming Range header itself (it reads the
        # request headers straight off the ASGI scope) and answers with a
        # real 206 Partial Content + Content-Range - required for a <video>
        # element's seek bar to work at all in WebView2. Verified with an
        # actual ranged request against a real project's master_output.mp4
        # rather than assumed - see the task-10.5 report.
        project = _library().get(project_id)
        if project is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown project")

        if project.master_output is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no video for this project")

        video_path = Path(project.master_output)
        if not video_path.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="video file missing on disk")

        return FileResponse(video_path, media_type="video/mp4")

    @app.get("/api/projects/{project_id}/images", dependencies=[Depends(require_token)])
    def list_project_images(project_id: str) -> dict:
        # Backs Studio's "visuals" panel: real filenames from the project's
        # own images/ folder, not a fabricated per-scene manifest - Slice 1
        # has no generation-progress data per scene, only whichever files
        # have landed on disk so far.
        project = _library().get(project_id)
        if project is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown project")
        files = list_image_files(project.folder / "images")
        return {"images": [f.name for f in files]}

    @app.get("/api/projects/{project_id}/images/{filename}", dependencies=[Depends(require_token)])
    def project_image(project_id: str, filename: str) -> FileResponse:
        project = _library().get(project_id)
        if project is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown project")

        # Belt and suspenders against path traversal: a "/" or "\\" in a
        # single {filename} path segment can't actually reach here (Starlette's
        # router wouldn't match this route for a request path containing an
        # extra segment), but a bare ".." could still resolve upward, so both
        # the character check and the resolved-path containment check below
        # guard independently rather than trusting routing alone.
        if "/" in filename or "\\" in filename or filename in (".", ".."):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")

        images_dir = (project.folder / "images").resolve()
        candidate = (images_dir / filename).resolve()
        if candidate.parent != images_dir or candidate.suffix.lower() not in IMAGE_EXTENSIONS:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")
        if not candidate.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="not found")

        media_type = {
            ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".webp": "image/webp", ".bmp": "image/bmp",
        }[candidate.suffix.lower()]
        return FileResponse(candidate, media_type=media_type)

    @app.websocket("/ws/events")
    async def ws_events(websocket: WebSocket, token: str | None = None) -> None:
        # Browsers cannot set headers on a WebSocket handshake, so the
        # token travels as a query parameter here instead of the
        # X-AVG-Token header the HTTP routes use. Rejecting before accept()
        # denies the handshake outright (the client sees a close, never a
        # connection) rather than accepting and then dropping it.
        if token is None or not hmac.compare_digest(token, websocket.app.state.token):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        await websocket.accept()
        app.state.manager.add(websocket)
        try:
            await websocket.send_json({"type": "hello"})
            while True:
                # The client never needs to send anything; awaiting here is
                # just how this coroutine notices the client disconnecting.
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            app.state.manager.remove(websocket)

    # The settings/channels/keys surface (Task 3) - a separate router kept
    # thin on purpose (validate, delegate to avg.config.*, return; see its
    # own module docstring) rather than folded into this already-large
    # function. Included before the static mount below for the same reason
    # every /api/... route above is defined before it: registration order
    # is match order, and the catch-all mount must never get first crack at
    # an /api/ path.
    app.include_router(settings_router)

    # The takes surface (Slice 5, Task 3) - same reasoning as settings_router
    # above: a separate router kept thin, included before the static mount.
    app.include_router(takes_router)

    # The preview surface (Slice 14) - same reasoning again: a separate
    # router kept thin, included before the static mount.
    app.include_router(preview_router)

    # Serves the built UI. Mounted last and at "/" deliberately: FastAPI
    # matches routes in registration order, so the exact-path routes above
    # (/api/..., /ws/events) are always tried first and this catch-all mount
    # never shadows them - it only ever answers requests nothing above it
    # claimed. `html=True` makes "/" resolve to index.html. Every test in
    # `tests/api/test_app.py` builds `create_app` against a throwaway
    # `tmp_path` with no built UI anywhere near it, and the real repo has no
    # `web/dist` until someone runs `npm run build` (it is gitignored) - so
    # this has to tolerate the directory not existing rather than raising,
    # or every one of those tests (and a fresh clone before its first
    # frontend build) would fail at app construction.
    if WEB_DIST.is_dir():
        app.mount("/", StaticFiles(directory=WEB_DIST, html=True), name="web")

    return app
