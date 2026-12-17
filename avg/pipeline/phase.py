"""The phase contract every pipeline phase implements, and the context
threaded through it.

A phase is a `Protocol`, not a base class, on purpose: `avg.pipeline.registry`
owns the concrete phase objects (stubs today, real implementations from Task
3 onward), and nothing here needs to know which one is running. `PhaseContext`
is the ONLY channel between a phase and the runner (`avg.pipeline.runner`) -
a phase must never hold a reference back to the runner, the registry, or any
other phase. If a phase needs something beyond what's on this context, that
something belongs here, not as a new back-reference.

`CancellationToken` is deliberately a thin wrapper around `threading.Event`
rather than a bare `Event`: the runner only ever checks it BETWEEN phases
(see that module's docstring for why), and giving it a named type here keeps
that "cooperative, not preemptive" contract self-documenting at every call
site instead of a bare `.is_set()` that reads like it could mean anything.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable, Protocol, runtime_checkable

from avg.config.channels import Channel
from avg.core.models import ProjectDoc


class CancellationToken:
    """A cooperative stop signal shared across one pipeline run.

    `cancel()` is safe to call from any thread at any time - matching
    `avg.media.engine.MediaEngine.cancel()`'s "safe even if nothing is
    running" contract - and is typically called from the request-handling
    thread while the run itself executes on a background worker thread (see
    `avg.api.app`'s existing render-thread pattern, which the pipeline
    runner is designed to be driven the same way).
    """

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


@dataclass
class PhaseContext:
    """Everything one phase needs to do its work, and nothing more.

    `project` is the live `ProjectDoc` - a phase reads its inputs from it and
    (for real phases, from Task 3 on) writes its outputs onto disk under
    `project.folder`; it must NOT mutate `project.phases` itself, that
    bookkeeping belongs to the runner alone. `channel` is the active
    channel's resolved settings (`avg.config.channels.Channel`) - the only
    place creative settings live (see that module's docstring). `router` is
    whatever provider router this phase needs (Slice 3's text/image/voice
    routers all differ in shape, so this is intentionally untyped here -
    a real phase narrows it to what it expects). `emit` reports a
    progress/status event without the phase knowing who's listening or how
    (the runner is what turns these into yielded events - see
    `avg.pipeline.runner`). `cancel_token` lets a long-running phase check
    for a requested stop; today's stub phases never touch it.
    """

    project: ProjectDoc
    channel: Channel
    router: Any
    emit: Callable[[Any], None]
    cancel_token: CancellationToken
    #: Every scope="channel" setting, already resolved (Slice 19 §2.3) -
    #: `channel`'s own document if it had the key, else the app-wide
    #: defaults, else the SettingSpec default. A phase reads settings from
    #: HERE, never from `channel.settings` directly - the latter is only
    #: what THIS channel happens to have written, which is exactly the
    #: unresolved, no-fallback view the old per-reader `.get(id) or
    #: literal_default` pattern was quietly reinventing, once per call
    #: site, with a different literal each time.
    channel_values: dict[str, Any]
    #: The take's run log (`avg.core.take_log.TakeLog`), or `None` in unit
    #: contexts that build a bare context. A phase logs the DETAIL behind its
    #: events here - a model it fell back to, a file it could not read -
    #: without that detail having to become an event the UI would then need to
    #: decide what to do about.
    log: Any = None
    #: The app's error store (`avg.core.error_store.ErrorStore`), or `None` in
    #: unit contexts. A phase never touches it directly - it calls
    #: `avg.core.errors.report_degradation`, which is what keeps "this run came
    #: out worse than you asked" on the same screen as real failures without
    #: any phase reaching into `app.state`.
    errors: Any = None
    #: The app's render lease (a `threading.Lock`), or `None` in unit contexts
    #: and in any run that cannot collide with another.
    #:
    #: Slice 16 lets several pipelines run at once, but rendering still spawns
    #: a child process per render, and two of those at a time would contend for
    #: the same cores and the same vendored ffmpeg. The Render phase is the one
    #: place that has to line up, so it holds this lock for the whole of its
    #: work - see `avg.pipeline.phases.render`.
    #:
    #: It arrives here rather than being read from `app.state` for the same
    #: reason `log` and `errors` do: `avg/pipeline/` is below the API layer and
    #: must not reach up into it. `None` means "nothing to wait for", which is
    #: what a unit test or a single-run context wants.
    render_lease: Any = None


@runtime_checkable
class Phase(Protocol):
    """One pipeline phase. `id`/`key`/`name` mirror the old app's
    `$script:VAF_PHASES` entries (`D:\\AI_Video_Gen\\modules\\pipeline.ps1`)
    but here they live on the phase object itself rather than a parallel
    `[PSCustomObject]` row an ad-hoc registry keeps in sync by hand -
    `avg.pipeline.registry.REGISTRY` is the only place instances of this
    protocol are ever ordered.

    `id` is this phase's fixed position in `REGISTRY` (0-7, contiguous) -
    the runner uses it to compute the resume pointer
    (`avg.pipeline.registry.next_phase_id`), but a phase itself should never
    assume anything about a neighbour beyond its own `id`/`key`.
    """

    # Exposed as read-only properties, not plain field annotations: a plain
    # `id: int` here would make the Protocol require a SETTABLE attribute,
    # which a frozen dataclass (every real phase, stub or otherwise) can
    # never satisfy under strict structural typing - mypy rejects it with
    # "expected settable variable, got read-only attribute". Properties
    # match both a frozen dataclass's fields and a hand-written class's
    # read-only attributes.
    @property
    def id(self) -> int: ...

    @property
    def key(self) -> str: ...

    @property
    def name(self) -> str: ...

    @property
    def description(self) -> str:
        """One sentence: what this phase does and what it writes.

        Shown by the Studio artifact panel when the phase has not run yet,
        where there are no artifacts to show and the panel would otherwise
        be empty. Lives on the phase - and so in
        `avg.pipeline.registry.REGISTRY` - because that is where phase
        identity lives; `web/src/phases.ts` is already duplication of this
        registry and must not be given prose to duplicate as well.
        """
        ...

    def inputs_ready(self, ctx: PhaseContext) -> bool:
        """Whether this phase's required inputs already exist for
        `ctx.project` - what a bare `only=<key>` re-run (this app's fast
        iteration loop, the old "Preview a Phase") checks before doing any
        work. Every stub phase in this task returns `True` unconditionally;
        a real phase (Tasks 3-5) checks for the actual files/fields it
        reads.
        """
        ...

    def run(self, ctx: PhaseContext) -> None:
        """Do the phase's work.

        Raise `avg.core.errors.AvgError` for a classified provider/media
        failure, or `avg.core.errors.PhaseCancelled` when the user stopped a
        phase that was already under way - a cancel the runner reports the
        same way it reports one noticed between phases, never as a failure.
        Any other exception propagates and is treated as a bug. Either way the
        runner turns it into a typed event and halts the run rather than
        crashing its caller. Must not return a value: progress and any other
        reporting go through `ctx.emit`, never a return channel.
        """
        ...
