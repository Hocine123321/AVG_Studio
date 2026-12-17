"""The takes surface (Slice 5, Task 3): list/preview/create/delete/select/rename.

A project used to be one video; it now owns zero or more `avg.core.models.Take`s
(Task 2), and `avg.core.invalidation` (Task 1) knows which phases a settings
change invalidates. This router is where those two meet the HTTP layer and
the background-job machinery already living in `avg.api.app`:

    GET    /api/projects/{id}/takes            -> {"takes": [...], "current_take_id": N}
    POST   /api/projects/{id}/takes/preview     -> {"rerun": [...], "keeps": [...],
                                                      "estimate_seconds": N|None, "unknown": [...]}
                                                     computes only - creates nothing, starts nothing
    POST   /api/projects/{id}/takes             -> 201 Take - clones and starts the pipeline
    DELETE /api/projects/{id}/takes/{tid}
    POST   /api/projects/{id}/takes/{tid}/select
    PATCH  /api/projects/{id}/takes/{tid}       -> {"label": ...}, rename only
    POST   /api/projects/{id}/takes/{tid}/export -> {"folder": "<path>"}
                                                     assembles a CapCut-ready
                                                     folder from THAT take
                                                     (see `avg.export.capcut`)

Routes stay thin on purpose (see `avg.api.routes_settings`'s own docstring
for the same rule): validate, delegate to `avg.core.takes` / `avg.core.
invalidation`, return. Phase *order* is never restated here beyond a plain
`REGISTRY` id comparison - `avg.pipeline.registry.REGISTRY` remains the only
place that order is declared. The one background-job mechanism this app has
(`app.state.jobs`, a `JobRegistry` capped at `max_parallel_jobs`, `/ws/events`
broadcast, 409 only for a repeat of the SAME project) is reused verbatim from
`avg.api.app.create_project` - this module does not invent a second one.

**Overrides never reach a channel document.** Exactly like
`avg.api.app.ProjectCreate`, a request's `overrides` are validated against
the settings catalogue (`scope="channel"` ids only) and folded onto a
throwaway `Channel.model_copy` - `channels_config.save_channel` is never
called from anywhere in this module.

**The re-run targets the new take's own folder.** Every real phase resolves
its paths from `ctx.project.folder` alone (see `avg.pipeline.phases._common`
and each phase module) - there is no second "which folder" concept for a
phase to know about. So redirecting a re-run into `takes/<id>/` is exactly
one field: the `ProjectDoc` handed to `avg.pipeline.runner.run` is a
`model_copy` of the real project with `folder` swapped for
`avg.core.takes.take_folder(project, new_take.id)` and `phases` swapped for
the new take's own `phases` dict - passed by reference (`model_copy` does
not deep-copy an `update` value), so the runner's in-place `PhaseRecord`
mutations land directly on `Take.phases`, not a throwaway copy of it.
`master_output` is synced back onto the take by hand in the worker's
`finally`, since `RenderPhase.run` only ever writes `ctx.project.
master_output`, not any take object.

**`current_take_id` only advances on success.** The worker below tracks
whether any `PhaseFailed`/`PipelineCancelled` event was seen; only a clean
run (no such event, `to_run` exhausted) calls `_sync_current_take`, mirroring
`ProjectDoc`'s own docstring ("only ever advances to a take once IT finishes
successfully").

**Every mutation here is persisted (Slice 5, Task 3.5).** `avg.pipeline.
create.save_project` is called after `migrate_to_takes` actually creates take
1 (`_migrate_and_persist`), right after `clone_take` registers a new take
(before its pipeline even starts), and after delete/select/rename. The
re-run's own phase-by-phase progress is persisted separately, via the
`on_phase_change` hook passed to `run_pipeline` below - see that call site's
comment for why it closes over `project`, not `shadow_project`.
"""

from __future__ import annotations

import os
import threading
import traceback
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from avg.config import channels as channels_config
from avg.config.channel_defaults import load_defaults
from avg.config.settings import load_settings
from avg.core.artifacts import ARTIFACTS, available, resolve, spec_for
from avg.core.error_store import classify
from avg.core.events import PhaseFailed, PipelineCancelled
from avg.core.jobs import Job
from avg.core.models import ProjectDoc, Take
from avg.core.settings_schema import (
    SettingValidationError,
    get_spec,
    resolve_channel_settings,
    validate_value,
)
from avg.core.take_log import TakeLog, log_path_for
from avg.core.takes import clone_take, delete_take as _delete_take, estimate_seconds, migrate_to_takes, take_folder, take_root
from avg.export.capcut import export_take
from avg.pipeline.create import derive_aspect_ratio, save_project
from avg.pipeline.phase import CancellationToken

from .deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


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
) -> Any:
    """The real `avg.pipeline.runner.run`, wrapped for the same reason
    `avg.api.app._default_run_pipeline` is: `tests/api/test_routes_takes.py`
    monkeypatches `avg.api.routes_takes.run_pipeline` directly to stub the
    pipeline out, which only works if `run_pipeline` stays a genuine
    module-level attribute that `create_take`'s worker looks up fresh on
    every call - a local `from ... import` inside that worker would shadow
    the name instead of being patchable. Assigning `run_pipeline =
    _default_run_pipeline` below keeps that attribute real while keeping
    `avg.pipeline.runner` (and the registry chain it pulls in - see `avg.
    api.app`'s module docstring) out of this module's own import; the heavy
    import only happens the first time this wrapper is actually called,
    which monkeypatched tests never do.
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


class TakeRequest(BaseModel):
    """Body shared by `preview` and the real create route."""

    overrides: dict[str, Any] = Field(default_factory=dict)
    reroll_from: str | None = None


class TakeRename(BaseModel):
    label: str


# --------------------------------------------------------------------------
# Shared helpers - project/take lookup, override validation, and the
# rerun/keep/label plan every one of "preview" and the real create route
# needs identically.
# --------------------------------------------------------------------------


def _get_project(app_state: Any, project_id: str) -> ProjectDoc:
    # The project cache is filled by a background scan at startup (see
    # `avg.api.app`), so a request that arrives during it would otherwise
    # 404 on a project that exists. Waiting inside the request is the point:
    # startup stays fast, correctness does not depend on timing. `getattr`
    # because tests build app states by hand without this event.
    loaded = getattr(app_state, "library_loaded", None)
    if loaded is not None:
        loaded.wait(30.0)
    project = app_state.projects.get(project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown project")
    return project


def _get_take(project: ProjectDoc, take_id: int) -> Take:
    take = next((t for t in project.takes if t.id == take_id), None)
    if take is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="unknown take")
    return take


def _migrate_and_persist(project: ProjectDoc) -> None:
    """`migrate_to_takes`, persisting immediately if it actually created
    take 1 (Slice 5, Task 3.5).

    A no-op project (one that already has takes) must not trigger a write
    on every plain `GET` - `migrate_to_takes` itself is already safe to call
    unconditionally (idempotent), but "safe to call" and "worth persisting"
    are different questions; only a project that just gained its first take
    has anything new to lose to a crash.
    """
    had_takes = bool(project.takes)
    migrate_to_takes(project)
    if not had_takes and project.takes:
        save_project(project)


def _next_take_id(project: ProjectDoc) -> int:
    """The id `clone_take` is about to assign - mirrors `avg.core.takes.
    _next_take_id` (private there) so the label can name the take before
    `clone_take` itself returns it. Reading the same "one past the highest
    existing id" rule twice (here and inside `clone_take`) is safe: nothing
    runs between this call and `clone_take` in `create_take` below that
    could create another take (this route holds the one-job-at-a-time slot
    for the whole request), so the id this computes is exactly the one
    `clone_take` will assign.
    """
    return max((t.id for t in project.takes), default=0) + 1


def _validate_override_ids(overrides: dict[str, Any]) -> None:
    """Reject any override id that isn't a `scope="channel"` catalogue entry.

    Deliberately id-only (no `validate_value` type coercion) - `preview`
    never needs a coerced value, only whether the id is legitimate, and the
    real create route below re-validates with `validate_value` anyway when
    it actually builds the effective settings dict.
    """
    for setting_id in overrides:
        spec = get_spec(setting_id)
        if spec is None or spec.scope != "channel":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"{setting_id!r} is not a per-video creative setting",
            )


@dataclass
class _Plan:
    start_id: int
    override_phase_id: int | None
    reroll_phase_id: int | None
    rerun: list[str]
    keeps: list[str]

    @property
    def reroll_is_dominant(self) -> bool:
        """Whether `reroll_from` (not the overrides) is what actually
        determined the start phase - ties go to the reroll, matching
        `Take.rerolled_from`'s "what actually happened" contract (see this
        module's docstring)."""
        return self.reroll_phase_id is not None and (
            self.override_phase_id is None or self.reroll_phase_id <= self.override_phase_id
        )


def _build_plan(changed_ids: list[str], reroll_from: str | None) -> _Plan:
    """Everything both `preview` and the real create route need, in one
    place: the earlier-of-the-two start phase (rule: "reroll_from and
    overrides may be combined; the start phase is the earlier of the two"),
    and the resulting rerun/keep phase-key lists, entirely from `REGISTRY`
    order - no phase list is restated anywhere else in this module.

    `changed_ids` must already be validated (`_validate_override_ids`) by
    the time this is called - every id here is assumed to be a real
    `scope="channel"` catalogue id, which per Task 1's own map always
    invalidates something, so an empty `changed_ids` is the only way
    `override_phase_id` comes back `None`.
    """
    # Imported here, not at module scope - see `avg.api.app`'s module
    # docstring for why the registry chain stays out of every API module's
    # own import. `avg.core.invalidation` itself imports `avg.pipeline.
    # registry` at ITS module scope (a pure-data module reaching up into
    # the pipeline layer, pre-existing and out of this fix's scope to
    # unwind) - so deferring its import here is what actually keeps the
    # registry chain out of `avg.api.routes_takes`'s own import too.
    from avg.core.invalidation import first_invalid_phase  # noqa: PLC0415
    from avg.pipeline.registry import BY_KEY, REGISTRY  # noqa: PLC0415

    if not changed_ids and reroll_from is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="request must include overrides or reroll_from",
        )

    reroll_phase_id: int | None = None
    if reroll_from is not None:
        phase = BY_KEY.get(reroll_from)
        if phase is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"unknown phase key: {reroll_from!r}",
            )
        reroll_phase_id = phase.id

    override_phase_id = first_invalid_phase(changed_ids)
    candidates = [p for p in (override_phase_id, reroll_phase_id) if p is not None]
    # Non-empty by construction: the guard above already refused a request
    # with no overrides AND no reroll_from, and every validated override id
    # invalidates some phase (see docstring) - so at least one candidate
    # always exists here.
    start_id = min(candidates)

    rerun = [phase.key for phase in REGISTRY if phase.id >= start_id]
    keeps = [phase.key for phase in REGISTRY if phase.id < start_id]
    return _Plan(
        start_id=start_id,
        override_phase_id=override_phase_id,
        reroll_phase_id=reroll_phase_id,
        rerun=rerun,
        keeps=keeps,
    )


def _phase_id_of_setting(setting_id: str) -> int:
    # Imported here, not at module scope - see `avg.api.app`'s module
    # docstring for why the registry chain stays out of every API module's
    # own import.
    from avg.pipeline.registry import BY_KEY  # noqa: PLC0415

    spec = get_spec(setting_id)
    assert spec is not None and spec.invalidates is not None  # validated by _validate_override_ids
    return BY_KEY[spec.invalidates].id


def _auto_label(new_id: int, changed_ids: list[str], reroll_from: str | None, plan: _Plan) -> str:
    """A take names itself from what produced it (spec section 5).

    A dominant reroll (see `_Plan.reroll_is_dominant`) reads `"Take N ·
    re-roll <phase name, lowercased>"`, using `REGISTRY`'s own phase `name`
    - never the phase's key. Otherwise, the earliest-invalidating changed
    setting's catalogue `label` (lowercased) names the take, with `"+K
    more"` appended when more than one setting changed. This function is
    only ever consulted at take-creation time (`clone_take`'s `label=`
    argument); nothing later in this module ever recomputes a take's label,
    which is what makes a user rename via `PATCH` permanent - see this
    module's `rename_take`.
    """
    if plan.reroll_is_dominant:
        # Imported here, not at module scope - see `avg.api.app`'s module
        # docstring for why the registry chain stays out of every API
        # module's own import.
        from avg.pipeline.registry import BY_KEY  # noqa: PLC0415

        assert reroll_from is not None
        phase = BY_KEY[reroll_from]
        return f"Take {new_id} · re-roll {phase.name.lower()}"

    best_id = min(changed_ids, key=_phase_id_of_setting)
    spec = get_spec(best_id)
    assert spec is not None
    label = f"Take {new_id} · {spec.label.lower()}"
    extra = len(changed_ids) - 1
    if extra > 0:
        label += f" +{extra} more"
    return label


def _folder_size_bytes(folder: Path) -> int:
    """Total size, in bytes, of every regular file under `folder` (Task 4:
    the Studio header's disk-usage figure). Walked server-side - the browser
    has no filesystem access in this app's loopback-API architecture, and
    takes are deliberately never auto-pruned (spec section 8), so this
    number is the only way the user learns a project is worth trimming.
    Missing folder (a project whose files were removed out-of-band) is not
    an error - it simply has nothing to count."""
    if not folder.is_dir():
        return 0
    return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())


def _sync_current_take(project: ProjectDoc, take: Take) -> None:
    """Project a take onto `ProjectDoc`'s own canonical fields.

    `ProjectDoc.current_take_id` is what Home's thumbnail, `master_output`
    and the export default key off (see `avg.core.takes`'s module
    docstring) - this is the one place in the app that fulfils "advancing
    it when a take finishes is a pipeline-runner concern (Task 3)" that
    `avg.core.takes` deliberately left undone. `aspect_ratio` is restored
    from the take's own `settings_snapshot` (present since `avg.pipeline.
    create.new_project`/the create route below always records it) rather
    than added as a new field on `Take` - every real phase reads
    `ctx.project.aspect_ratio` directly (see `avg.pipeline.phases._common`),
    so this is what makes an `aspect_ratio` override actually take effect
    for the phases that ran, and what a later `select` of a different take
    restores correctly.
    """
    project.current_take_id = take.id
    project.master_output = take.master_output
    # Same reasoning, same copy: `visual_seed` is the CURRENT take's own lock,
    # copied onto the project when a take finishes (`create_take`'s worker).
    # Left behind here, selecting another take (or deleting the one that owned
    # the lock) kept every later re-run reusing the previous take's seed.
    project.visual_seed = take.visual_seed
    if "aspect_ratio" in take.settings_snapshot:
        # A take snapshotted before Slice 19 still carries its own stored
        # ratio - that value is what actually rendered for it, and must
        # keep winning over anything derived now, or selecting an old take
        # would silently change what its thumbnail claims to be.
        project.aspect_ratio = take.settings_snapshot["aspect_ratio"]
    else:
        project.aspect_ratio = derive_aspect_ratio(str(take.settings_snapshot.get("video_form", "shortform")))


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------


@router.get("/api/projects/{project_id}/takes/{take_id}/artifacts")
async def list_take_artifacts(project_id: str, take_id: int, request: Request) -> dict:
    """What this take actually has on disk, by artifact key.

    Drives the panel's header strip and lets it skip a body whose file was
    never written - a phase that failed halfway leaves some of its
    artifacts and not others, and "the file is not there" is a fact worth
    stating rather than an empty view.
    """
    project = _get_project(request.app.state, project_id)
    files = available(project, take_id)
    # Which keys belong to which phase, so the panel can report "2
    # artifacts" for the phase being looked at rather than the take's
    # total. Sent from here rather than restated in TypeScript: the
    # phase->artifact mapping is `avg/core/artifacts.py`'s, and a second
    # copy of it is exactly the kind of hand-kept duplicate `phases.ts`
    # already is.
    by_phase = {
        phase: [spec.key for spec in specs if spec.key in files]
        for phase, specs in ARTIFACTS.items()
    }
    return {"files": files, "by_phase": by_phase}


@router.get("/api/projects/{project_id}/takes/{take_id}/artifact/{key}")
def get_take_artifact(project_id: str, take_id: int, key: str, request: Request) -> FileResponse:
    # A plain `def`: FileResponse reads the file on a worker thread, and a
    # ranged audio request must not stall the event loop carrying render
    # progress. FileResponse is also what handles Range - it answers 206 +
    # Content-Range straight off the ASGI scope, same as `project_video`.
    project = _get_project(request.app.state, project_id)
    path = resolve(project, take_id, key)
    if path is None or not path.is_file():
        # One 404 for unknown key, unknown take and missing file alike:
        # which of the three it was is not something a file-serving route
        # should tell a client.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such artifact")
    spec = spec_for(key)
    return FileResponse(path, media_type=spec.media_type if spec else "application/octet-stream")


@router.get("/api/projects/{project_id}/takes/{take_id}/artifact/{key}/{name}")
def get_take_artifact_file(
    project_id: str, take_id: int, key: str, name: str, request: Request
) -> FileResponse:
    """One file out of a directory artifact (`images`).

    `name` is validated against the directory's own listing rather than
    sanitised - a name that is not in the listing does not exist, which is
    both the security answer and the honest one.
    """
    project = _get_project(request.app.state, project_id)
    folder = resolve(project, take_id, key)
    if folder is None or not folder.is_dir():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such artifact")
    match = next((f for f in folder.iterdir() if f.is_file() and f.name == name), None)
    if match is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such file")
    return FileResponse(match)


@router.get("/api/projects/{project_id}/takes/{take_id}/artifact-list/{key}")
async def list_take_artifact_dir(project_id: str, take_id: int, key: str, request: Request) -> dict:
    """The filenames inside a directory artifact, sorted.

    A separate path segment from `artifact/{key}` rather than a query
    parameter on it: the two return different things (a listing and a
    file), and one route that returns either depending on a flag is a
    route with two contracts.
    """
    project = _get_project(request.app.state, project_id)
    folder = resolve(project, take_id, key)
    if folder is None or not folder.is_dir():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no such artifact")
    return {"files": sorted(f.name for f in folder.iterdir() if f.is_file())}


@router.get("/api/projects/{project_id}/takes")
async def list_takes(project_id: str, request: Request) -> dict:
    # Imported here, not at module level, matching avg/api/app.py's own
    # handling of these two - "reaches outside pure I/O" is worth keeping
    # visible at the call site for a route file this thin.
    from avg.pipeline.phases.render import render_substate  # noqa: PLC0415
    from avg.pipeline.phases.writing import script_substate  # noqa: PLC0415

    project = _get_project(request.app.state, project_id)
    # Safe on every call (idempotent, a no-op once takes exist) - see
    # `avg.core.takes.migrate_to_takes`'s own docstring. A legacy project
    # that has never touched this API still shows a "Take 1" - and, since
    # Task 3.5, that take 1 is persisted immediately (`_migrate_and_persist`)
    # rather than living only in this process's memory until some later
    # mutation happens to save it.
    _migrate_and_persist(project)
    return {
        "takes": list(project.takes),
        "current_take_id": project.current_take_id,
        # Task 4: the Studio header's disk-usage figure - see
        # `_folder_size_bytes`. The WHOLE project folder (every take's own
        # subfolder plus any legacy top-level artifacts), not one take's
        # slice of it - "how much is this project costing me on disk" is a
        # project-level question, matching the spec's own header placement.
        "disk_bytes": _folder_size_bytes(Path(project.folder)),
        # Slice 27: the SAME two functions `GET /api/projects` already
        # calls for a project's current take, looped over every take here -
        # Studio can view any take, not only the current one, and the
        # "why has my video no captions" question `render_substate`'s own
        # docstring exists to answer applies to whichever take is open.
        # `take_root`, not `take_folder` (see that function's own
        # docstring and app.py's identical choice) - a `storage="root"`
        # take's artifacts live in the project folder itself, and
        # `take_folder` would only ever name the `takes/<id>/` path, empty
        # for such a take.
        "substates": {
            str(take.id): {
                "script": script_substate(take_root(project, take.id) / "script"),
                "render": render_substate(take_root(project, take.id)),
            }
            for take in project.takes
        },
    }


@router.post("/api/projects/{project_id}/takes/preview")
async def preview_take(project_id: str, body: TakeRequest, request: Request) -> dict:
    """Compute-only: no take is cloned, no folder is created, no pipeline
    starts, and `project`/`app.state` are never mutated."""
    project = _get_project(request.app.state, project_id)

    _validate_override_ids(body.overrides)
    changed_ids = list(body.overrides.keys())
    plan = _build_plan(changed_ids, body.reroll_from)

    secs, unknown = estimate_seconds(project, plan.rerun)
    return {"rerun": plan.rerun, "keeps": plan.keeps, "estimate_seconds": secs, "unknown": unknown}


@router.post("/api/projects/{project_id}/takes", status_code=status.HTTP_201_CREATED)
async def create_take(project_id: str, body: TakeRequest, request: Request) -> Take:
    # Imported here, not at module scope - see `avg.api.app`'s module
    # docstring for why the registry/provider chain stays out of every API
    # module's own import.
    from avg.providers.text.router import config_from_settings  # noqa: PLC0415

    app_state = request.app.state
    project = _get_project(app_state, project_id)

    # The exact same-project guard `avg.api.app.create_project`/
    # `start_render` already enforce - a take's pipeline run shares the same
    # `app.state.jobs` registry, never a second job mechanism. Two runs of
    # one project would fight over the same folder and the same
    # `project.json`, so this stays a 409 at any cap.
    if app_state.jobs.has_job(project_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"project {project_id!r} already has work in flight",
        )

    _validate_override_ids(body.overrides)
    changed_ids = list(body.overrides.keys())
    plan = _build_plan(changed_ids, body.reroll_from)

    active_id = channels_config.active_channel_id(app_state.settings_path)
    if active_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="no active channel — activate a channel before creating a take",
        )
    channel = channels_config.get_channel(active_id, app_state.channels_dir)
    if channel is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"active channel {active_id!r} no longer exists",
        )

    # Validate + coerce every override and fold it onto a THROWAWAY copy of
    # the channel's settings dict - `channel` itself is never mutated or
    # saved (see this module's docstring; matches `avg.api.app.
    # ProjectCreate`'s own rule verbatim). Starts from the RESOLVED channel
    # settings (Slice 19 §2.3), not `channel.settings` raw - same fix as
    # `avg.api.app.create_project`, and for the same reason: a key this
    # channel has no opinion on must inherit the app-wide default here too,
    # not just on every other surface that already goes through the resolver.
    effective_settings = dict(resolve_channel_settings(channel.settings, load_defaults(app_state.channel_defaults_path)))
    for setting_id, raw_value in body.overrides.items():
        spec = get_spec(setting_id)
        assert spec is not None and spec.scope == "channel"  # already checked by _validate_override_ids
        try:
            effective_settings[setting_id] = validate_value(spec, raw_value)
        except SettingValidationError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    effective_channel = channel.model_copy(update={"settings": effective_settings})
    # Resolved once, here, alongside `effective_channel` - same override
    # layer both were built from (Slice 19 §2.3): a take's per-video
    # overrides win, else the app-wide defaults document, else the
    # SettingSpec default.
    channel_values = resolve_channel_settings(
        effective_settings, load_defaults(app_state.channel_defaults_path)
    )

    # Built BEFORE the take is cloned and saved: a malformed 'provider/model'
    # must be a 400 with nothing written, not a 400 that leaves an orphan
    # take on disk. Same reasoning as the create route in `avg.api.app`.
    try:
        router_config = config_from_settings(
            effective_channel.settings,
            fallback_default=str(get_spec("text_model_default").default),  # type: ignore[union-attr]
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    # A legacy/never-touched project has no takes yet - this is the one
    # spot in this module allowed to create take 1 (unlike `preview`, this
    # route is already in the business of creating a take).
    _migrate_and_persist(project)
    source_take_id = project.current_take_id
    assert source_take_id is not None  # migrate_to_takes always sets this

    stored_reroll = body.reroll_from if plan.reroll_is_dominant else None
    label = _auto_label(_next_take_id(project), changed_ids, body.reroll_from, plan)

    new_take = clone_take(
        project,
        source_take_id,
        plan.keeps,
        label=label,
        changed_ids=changed_ids,
        rerolled_from=stored_reroll,
        settings_snapshot=effective_settings,
    )
    # Persisted immediately, before the pipeline even starts - a crash
    # between here and the first phase completing must not lose this take's
    # existence, label, or settings snapshot (the per-phase writes below
    # only cover what happens once the runner is actually under way).
    save_project(project)

    # The pipeline runs against the NEW take's own folder, never the
    # project root - see this module's docstring for why swapping `folder`
    # (and sharing `phases` by reference) is all that's needed. `aspect_ratio`
    # is swapped too since (unlike every other creative setting) phases read
    # it straight off `ctx.project`, not `ctx.channel.settings` - see
    # `_sync_current_take`. Derived from `video_form` (Slice 19 Task 7)
    # rather than read as its own setting, which no longer exists.
    shadow_project = project.model_copy(
        update={
            "folder": take_folder(project, new_take.id),
            "phases": new_take.phases,
            "master_output": new_take.master_output,
            "aspect_ratio": derive_aspect_ratio(str(effective_settings.get("video_form", "shortform"))),
        }
    )

    cancel_token = CancellationToken()

    # One run log for THIS take - its own id, never `project.current_take_id`
    # (which stays pointed at whichever take was current before this run
    # even started: it "only advances when a take finishes", per
    # avg.core.takes's own docstring, so while this run is in flight it
    # would silently point at a DIFFERENT take's log file, or clobber take
    # 1's history with a re-roll's entries). Built here, not inside
    # `_worker`, matching avg.api.app's identical reasoning: a bad path
    # fails the route loudly rather than vanishing in the background
    # thread. This route previously constructed no TakeLog at all - every
    # take created through it (every re-roll, new take, and
    # settings-change re-run) had no run history on disk, ever, regardless
    # of whether its phases succeeded - confirmed via a real write-then-
    # read test before writing this fix, not assumed from the bug report.
    # `verbose_log`, read the same tolerant way `avg.api.app`'s own
    # `_app_values` closure does (that function is local to `create_app`,
    # not importable - this replicates its exact fallback rather than
    # reaching for a private closure): fresh off disk per run, since the
    # setting is meant to take effect on the NEXT run without a restart,
    # and a failure to read it must never block a take from starting.
    try:
        _verbose = bool(dict(load_settings(app_state.settings_path).values or {}).get("verbose_log"))
    except Exception:  # noqa: BLE001 - same tolerance _app_values documents
        _verbose = False
    take_log = TakeLog(log_path_for(project, new_take.id), verbose=_verbose)

    def _emit(event: Any) -> None:
        """Broadcast one event from the worker thread.

        Through the manager, which schedules each send onto the loop that owns
        its socket. This used to schedule onto the loop of the REQUEST that
        started the take - a loop that closes the moment the 201 is returned,
        after which every event was dropped with "Event loop is closed" into a
        `suppress(Exception)`, silently: the take ran, and the screen showed
        none of it.
        """
        with suppress(Exception):
            app_state.manager.broadcast_threadsafe(event.model_dump(mode="json"))

    def _log(event: Any) -> None:
        """Log one event, and record it if it is a failure - the exact
        same shape avg.api.app's own `_log` already uses for the other two
        pipeline-run sites, so the log, the socket and the error panel
        describe this run consistently too, not a third dialect."""
        with suppress(Exception):
            take_log.event(event.model_dump(mode="json"))
        if isinstance(event, PhaseFailed):
            with suppress(Exception):
                app_state.error_store.record(
                    severity=classify(kind=event.kind.value, status=None, source="pipeline"),
                    source="pipeline",
                    summary=f"{event.phase} failed: {event.message}",
                    detail=event.detail or "",
                    context={"project_id": event.project_id, "take_id": str(new_take.id), "phase": event.phase},
                )

    def _worker() -> None:
        # Every outbound provider call this run makes lands on this log -
        # see avg.providers.transport.CURRENT_TAKE_LOG for why the handle
        # is module-level rather than threaded through every provider.
        # Imported here, matching this module's own established reason for
        # every other local import: the registry/provider chain stays out
        # of any API module's top-level import.
        from avg.providers import transport as transport_mod  # noqa: PLC0415

        transport_mod.CURRENT_TAKE_LOG = take_log
        success = True
        try:
            take_log.info("job started", kind="pipeline", project=project.id, take=new_take.id, topic=project.title)
            for event in run_pipeline(
                shadow_project,
                channel=effective_channel,
                channel_values=channel_values,
                router=router_config,
                start_from=plan.start_id,
                cancel_token=cancel_token,
                # Closes over the REAL project, not `shadow_project` -
                # `shadow_project.folder` is the take's own folder (there is
                # no `project.json` under `takes/<id>/`, see this module's
                # docstring); `shadow_project.phases` is `new_take.phases` by
                # reference, so the runner's in-place mutations already land
                # on `project.takes[...]` before this callback ever runs -
                # this just needs to write the ONE real `project.json`.
                on_phase_change=lambda: save_project(project),
                log=take_log,
                errors=app_state.error_store,
                # Without this a take run rendered with no lease at all, and
                # a take is the "change a setting and re-run" flow - the most
                # common way this app renders. Two children could overlap.
                render_lease=app_state.render_lease,
            ):
                if isinstance(event, (PhaseFailed, PipelineCancelled)):
                    success = False
                _log(event)
                _emit(event)
        except BaseException as exc:
            # A worker-thread crash used to vanish here too - the same gap
            # avg.api.app's own two sites already closed. Recorded, then
            # re-raised: this observes, it does not swallow.
            detail = "".join(traceback.format_exception(exc))
            take_log.error(f"{type(exc).__name__}: {exc}", detail=detail)
            with suppress(Exception):
                app_state.error_store.record(
                    severity="critical",
                    source="pipeline",
                    summary=f"pipeline worker crashed: {type(exc).__name__}: {exc}",
                    detail=detail,
                    context={"project_id": project.id, "take_id": str(new_take.id)},
                )
            raise
        finally:
            take_log.info("job finished")
            take_log.close()
            transport_mod.CURRENT_TAKE_LOG = None
            # `shadow_project.phases` IS `new_take.phases` (shared by
            # reference), already up to date - only `master_output` needs
            # copying by hand, since `RenderPhase.run` only ever writes
            # `ctx.project.master_output` (the shadow), never the take.
            new_take.master_output = shadow_project.master_output
            # Same reasoning, same fix - VisualsPhase.run only ever writes
            # `ctx.project.visual_seed` (the shadow) too.
            new_take.visual_seed = shadow_project.visual_seed
            if success:
                _sync_current_take(project, new_take)
            # One more write even though `on_phase_change` already persisted
            # every phase along the way: `master_output`/`current_take_id`
            # (on success) are set here, AFTER the last phase's own
            # `on_phase_change` call already fired, so they'd otherwise never
            # reach disk until some unrelated later mutation happened to
            # trigger a save.
            save_project(project)
            app_state.jobs.remove(project_id)
            _start_next_queued(request.app)

    # `_max_parallel` and `_start_next_queued` are imported here rather than
    # at module scope: `avg.api.app` imports THIS module's `router` (see its
    # own docstring), so a top-level import back the other way would be
    # circular. By the time a request reaches this route both modules have
    # already finished loading, so a local import is free.
    from avg.api.app import _max_parallel, _start_next_queued  # noqa: PLC0415

    cap = _max_parallel(app_state)
    at_capacity = app_state.jobs.count_running() >= cap
    thread = threading.Thread(target=_worker, daemon=True, name=f"avg-take-{project_id}-{new_take.id}")
    app_state.jobs.add(
        Job(
            project_id=project_id,
            kind="pipeline",
            thread=thread,
            cancel_token=cancel_token,
            queued=at_capacity,
        )
    )
    if not at_capacity:
        thread.start()

    return new_take


@router.delete("/api/projects/{project_id}/takes/{take_id}")
async def delete_take_route(project_id: str, take_id: int, request: Request) -> dict:
    project = _get_project(request.app.state, project_id)
    _get_take(project, take_id)  # 404 before delete_take's own (ValueError-based) checks

    previous_current = project.current_take_id
    try:
        _delete_take(project, take_id)
    except ValueError as exc:
        # The only ValueError left once existence is already confirmed above
        # is "cannot delete the last remaining take" - a business rule, not
        # a missing-resource error.
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if project.current_take_id != previous_current:
        # The deleted take was the current one, so `delete_take` moved the
        # pointer to the most recent take still standing. `master_output` and
        # `aspect_ratio` on the project are a copy of the current take's,
        # not a lookup - leaving them behind is how Home's thumbnail and the
        # export kept serving the deleted take's video, and kept describing
        # the deleted take's frame.
        current = next(t for t in project.takes if t.id == project.current_take_id)
        _sync_current_take(project, current)

    save_project(project)
    return {"deleted": True, "current_take_id": project.current_take_id}


@router.post("/api/projects/{project_id}/takes/{take_id}/select")
async def select_take_route(project_id: str, take_id: int, request: Request) -> dict:
    project = _get_project(request.app.state, project_id)
    take = _get_take(project, take_id)
    _sync_current_take(project, take)
    save_project(project)
    return {"current_take_id": project.current_take_id}


@router.patch("/api/projects/{project_id}/takes/{take_id}")
async def rename_take_route(project_id: str, take_id: int, body: TakeRename, request: Request) -> Take:
    project = _get_project(request.app.state, project_id)
    take = _get_take(project, take_id)

    label = body.label.strip()
    if not label:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="label must not be empty")

    # A user rename is permanent - nothing else in this module ever
    # recomputes `take.label` after creation (`_auto_label` is only ever
    # consulted inside `create_take`, at the moment `clone_take` is called),
    # so simply overwriting it here can never be clobbered by a later
    # auto-label pass, because there isn't one.
    take.label = label
    save_project(project)
    return take


@router.post("/api/projects/{project_id}/takes/{take_id}/export")
async def export_take_route(project_id: str, take_id: int, request: Request) -> dict:
    """Export the SELECTED take (`take_id`), not whatever the project
    currently treats as canonical - "you export what you are looking at"
    (see `avg.export.capcut` module docstring). No pipeline runs and
    nothing is generated, so this doesn't need the one-job-at-a-time guard
    `create_take` enforces."""
    project = _get_project(request.app.state, project_id)
    _get_take(project, take_id)  # 404 before export_take's own (ValueError-based) checks

    try:
        folder = export_take(project, take_id)
    except ValueError as exc:
        # "no render yet" / "no images" - a business rule, not a missing
        # resource (existence of the take itself is already confirmed above).
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return {"folder": str(folder)}


@router.post("/api/projects/{project_id}/open-folder")
async def open_project_folder_route(project_id: str, request: Request) -> dict[str, str]:
    """Reveal a project's own folder in Explorer (Slice 30, My Videos'
    per-video menu) - the same `os.startfile` + `PYTEST_CURRENT_TEST`
    guard `avg.export.capcut.export_take` already uses to skip actually
    launching Explorer under a test run, mirrored here rather than a
    second convention for the identical need.
    """
    project = _get_project(request.app.state, project_id)
    folder = Path(project.folder)
    if "PYTEST_CURRENT_TEST" not in os.environ:
        with suppress(Exception):
            os.startfile(folder)  # type: ignore[attr-defined]  # Windows-only, by design
    return {"opened": str(folder)}


@router.get("/api/projects/{project_id}/takes/{take_id}/log")
async def get_take_log(
    project_id: str, take_id: int, request: Request, tail: int = 400
) -> dict[str, Any]:
    """The tail of this take's run log.

    Tail rather than the whole file, and lines rather than raw text: a verbose
    log of a long run is megabytes, and the question being asked is almost
    always "what happened at the end". `truncated` tells the UI to say so
    instead of implying it showed everything.

    A take with no log is a 404 - either nothing has run in it yet, or it is a
    take from before the log existed. Both are honestly "there is no log
    here", which is what the panel says.
    """
    project = _get_project(request.app.state, project_id)
    path = log_path_for(project, take_id)
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no log for this take")
    # `errors="replace"`: a log is diagnostic text and a single bad byte -
    # from a provider echoing something odd - must not make it unreadable.
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    limit = max(tail, 1)
    return {"lines": lines[-limit:], "truncated": len(lines) > limit, "total": len(lines)}
