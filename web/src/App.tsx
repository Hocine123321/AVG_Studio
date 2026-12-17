import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import {
  apiGet,
  apiPost,
  getJobs,
  getSettings,
  type JobInfo,
  type PhaseRecord,
  type ProjectDoc,
  type ProjectsResponse,
  type SettingsDoc,
} from "./api";
import { beginActivity } from "./activity";
import AppHealth from "./AppHealth";
import Channels from "./Channels";
import Create from "./Create";
import Home from "./Home";
import QuickPanel from "./QuickPanel";
import Rail from "./Rail";
import Settings from "./Settings";
import Studio from "./Studio";
import StatusBar from "./StatusBar";
import TopBar from "./TopBar";
import Transport from "./Transport";
import Welcome from "./Welcome";
import { usePalette } from "./theme";
import { useEvents } from "./useEvents";

type Screen =
  | { name: "home" }
  | { name: "project"; id: string }
  | { name: "create" }
  | { name: "channels" }
  | { name: "settings" }
  | { name: "health" };

// "Latest opened", not latest created and not the current take within a
// project (Slice 27 spec §1's explicit distinction) - every navigation-
// to-Studio path goes through `openProject`, so recording it there covers
// Home's card click, Create's onCreated, and Run again/Resume without
// instrumenting each separately. Module scope, not component-local: a
// pure constant needs no per-render re-declaration, and living here
// removes any question of whether it belongs in a `useCallback`
// dependency array below (Slice 30).
const LAST_PROJECT_KEY = "avg.studio.lastProjectId";

function withPhase(project: ProjectDoc, key: string, patch: Partial<PhaseRecord>): ProjectDoc {
  const existing: PhaseRecord = project.phases[key] ?? { status: "pending" };
  return { ...project, phases: { ...project.phases, [key]: { ...existing, ...patch } } };
}

/**
 * Folds the most recent live WS event onto a project's cached phases, so
 * both the home grid and the Studio header reflect a render's outcome the
 * instant it happens rather than waiting on a fresh `GET /api/projects`.
 * Mirrors exactly what the backend's own `_apply_terminal_event` does to
 * its cached copy (`avg/api/app.py`) - in particular, a cancel reverts the
 * phase to "pending" on both sides, never inventing a "cancelled" status
 * that the server-side truth doesn't have.
 */
function applyLiveState(project: ProjectDoc, events: ReturnType<typeof useEvents>): ProjectDoc {
  const id = project.id;
  if (events.progress?.project_id === id) {
    return withPhase(project, events.phaseStarted?.project_id === id ? events.phaseStarted.phase : "render", {
      status: "running",
    });
  }
  if (events.phaseStarted?.project_id === id) {
    return withPhase(project, events.phaseStarted.phase, { status: "running" });
  }
  if (events.phaseFinished?.project_id === id) {
    return withPhase(project, events.phaseFinished.phase, {
      status: "done",
      duration_ms: events.phaseFinished.duration_ms,
      error: null,
    });
  }
  if (events.failure?.project_id === id) {
    return withPhase(project, events.failure.phase, { status: "failed", error: events.failure.message });
  }
  if (events.pipelineCancelled?.project_id === id) {
    return withPhase(project, events.pipelineCancelled.phase, { status: "pending", error: null });
  }
  if (events.finished?.project_id === id) {
    return { ...withPhase(project, "render", { status: "done", error: null }), master_output: events.finished.output };
  }
  if (events.cancelled?.project_id === id) {
    return withPhase(project, "render", { status: "pending", error: null });
  }
  return project;
}

/**
 * Pulls the JSON `detail` out of `api.ts`'s formatted error message (e.g. a
 * 409 body `{"detail": "a render is already running for project '...'"}`)
 * so the UI can show the server's actual refusal reason instead of the
 * whole "POST /api/... failed: 409 Conflict - {...}" wrapper. Falls back to
 * the raw message when the body isn't shaped like that.
 */
function extractDetail(message: string): string {
  const match = message.match(/"detail"\s*:\s*"([^"]*)"/);
  return match ? match[1] : message;
}

/**
 * Routing, the shared project list, and the one WebSocket for the whole
 * app. `Transport` is mounted here below the content, unconditionally, so
 * it renders on every screen (loading and error states included) - that is
 * the entire point of it: a running render must be ambient, never
 * something the user navigates back to check on.
 */
export default function App() {
  // Lifted here (not left inside Rail, where it lived before) so the
  // stored palette choice applies to Welcome too - Rail doesn't mount at
  // all until onboarding is done, so if this stayed in Rail, a "day"
  // preference from a previous run would silently not apply to any of the
  // three welcome screens and only kick in once the user reached the
  // library.
  const { palette, toggleDayNight } = usePalette();
  const [settings, setSettings] = useState<SettingsDoc | null>(null);
  const [projects, setProjects] = useState<ProjectDoc[] | null>(null);
  // Library-wide bytes, summed by the backend's startup scan. `null` until
  // the first list response lands - Overview shows a dash rather than a
  // confident zero, which on that card would be indistinguishable from a
  // real answer.
  const [storageBytes, setStorageBytes] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [screen, setScreen] = useState<Screen>({ name: "home" });
  const [startError, setStartError] = useState<string | null>(null);
  // The Quick panel's open/closed state (Slice 18 spec §1-2) - lifted here
  // rather than owned inside `QuickPanel` itself, because the `<` toggle
  // that flips it lives in `Rail`, a sibling component (plan decision #1 +
  // Task 9 Step 4). `localStorage` read/write lives alongside it for the
  // same reason: `QuickPanel` no longer owns this piece of state, so it
  // shouldn't own persisting it either.
  const [quickPanelOpen, setQuickPanelOpen] = useState(() => localStorage.getItem("avg.quickpanel.open") === "1");
  useEffect(() => {
    localStorage.setItem("avg.quickpanel.open", quickPanelOpen ? "1" : "0");
  }, [quickPanelOpen]);
  const events = useEvents();
  // Every in-flight job, running or queued (`GET /api/jobs`). A running job
  // already announces itself over `/ws/events`, which is why `events` alone
  // used to be enough - but a queued one holds no thread yet and so emits
  // nothing at all until it starts (see `avg.core.jobs.JobRegistry`'s
  // docstring). This is the only way the screen learns a queued job exists,
  // or where in line it is, which is why it is polled rather than pushed.
  const [jobs, setJobs] = useState<JobInfo[]>([]);

  // The running job's own status-bar activity. Registered from the socket
  // rather than in `api.ts`, because a job is not a request: `POST
  // /render` is over in milliseconds while the job it started runs for
  // minutes, which is why the pill used to say "Ready!" through an entire
  // render. High priority, so nothing else can take the label off it.
  const jobActivity = useRef<(() => void) | null>(null);
  useEffect(() => {
    if (events.jobStarted && jobActivity.current === null) {
      jobActivity.current = beginActivity("Working", "high");
    }
    if (!events.jobStarted && jobActivity.current !== null) {
      jobActivity.current();
      jobActivity.current = null;
    }
  }, [events.jobStarted]);

  // A dropped socket must not leave the pill claiming work forever: the
  // job may well have finished while we were not listening.
  useEffect(() => {
    if (!events.connected && jobActivity.current !== null) {
      jobActivity.current();
      jobActivity.current = null;
    }
  }, [events.connected]);

  // First-run gate: onboarding state decides whether the welcome screen or
  // the real app shell renders at all, so it has to resolve before either
  // does. Nothing else in this effect depends on it - `getSettings` is
  // deliberately the very first network call the app makes.
  useEffect(() => {
    getSettings()
      .then(setSettings)
      .catch((err) => setError(err instanceof Error ? err.message : String(err)));
  }, []);

  /** The one place the project list is (re)loaded. Returned as a promise so
   * a caller that just changed something server-side - a bulk archive, say -
   * can await the refreshed truth instead of guessing at it locally. */
  const reloadProjects = useCallback(async () => {
    try {
      const res = await apiGet<ProjectsResponse>("/api/projects");
      setProjects(res.projects);
      if (typeof res.storage_bytes === "number") setStorageBytes(res.storage_bytes);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => {
    if (!settings?.onboarded) return;
    void reloadProjects();
  }, [settings?.onboarded, reloadProjects]);

  const reloadJobs = useCallback(async () => {
    try {
      const res = await getJobs();
      setJobs(res.jobs);
    } catch {
      // Best-effort, like every other poll in this file (see
      // `ModelCacheCard.tsx`'s own load/poll pair) - a missed tick just
      // tries again on the next one rather than surfacing a toast for a
      // background refresh nobody asked for.
    }
  }, []);

  // Self-rescheduling rather than `setInterval`, the same idiom
  // `ModelCacheCard.tsx` already uses: a `setTimeout` chain can't pile up a
  // second request on top of one that is still in flight the way a fixed
  // interval can. Runs continuously once onboarded (not gated on "is
  // anything running", unlike `ModelCacheCard`'s poll) because a queued job
  // is invisible over the socket for as long as it stays queued - there is
  // no event that would tell this loop to start polling.
  useEffect(() => {
    if (!settings?.onboarded) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    async function loop() {
      await reloadJobs();
      if (!stopped) timer = setTimeout(loop, 2000);
    }
    void loop();
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
    };
  }, [settings?.onboarded, reloadJobs]);

  const startRender = useCallback(async (id: string) => {
    setStartError(null);
    try {
      await apiPost(`/api/projects/${id}/render`);
    } catch (err) {
      setStartError(extractDetail(err instanceof Error ? err.message : String(err)));
    }
  }, []);

  const cancelRender = useCallback((id: string) => {
    // Best-effort: the render's own terminal event (or its absence) is the
    // honest source of truth for whether it actually stopped, not this
    // request's resolution.
    apiPost(`/api/projects/${id}/cancel`).catch(() => {});
  }, []);

  const openProject = useCallback((id: string) => {
    setStartError(null);
    setScreen({ name: "project", id });
    try {
      localStorage.setItem(LAST_PROJECT_KEY, id);
    } catch {
      // Best-effort - a UI convenience, never worth failing navigation over.
    }
  }, []);

  /** The Studio rail item's own handler - opens whichever project was last
   * opened, confirming it still exists first (archived counts, since
   * archiving only hides a project from Home's grid, it doesn't remove
   * it - only a genuinely deleted or never-yet-opened id falls through).
   * No stored id, or a stale one, goes Home instead of a dead click. */
  function openStudio() {
    let lastId: string | null = null;
    try {
      lastId = localStorage.getItem(LAST_PROJECT_KEY);
    } catch {
      lastId = null;
    }
    if (lastId && projects?.some((p) => p.id === lastId)) {
      openProject(lastId);
    } else {
      setScreen({ name: "home" });
    }
  }

  /** `Create`'s `onCreated` - the project already exists and its pipeline
   * is already running server-side (see `avg/api/app.py`'s `POST
   * /api/projects`) by the time this fires, so this only has to fold it
   * into the local cache (so Studio can find it without waiting on a fresh
   * `GET /api/projects`) and navigate there - the running pipeline shows up
   * through the same `/ws/events` wiring every other screen already uses. */
  function handleProjectCreated(project: ProjectDoc) {
    setProjects((prev) => (prev ? [project, ...prev] : [project]));
    setStartError(null);
    setScreen({ name: "project", id: project.id });
  }

  /** What "Run again" (a done project) and "Resume" (a failed one) do:
   * open Studio AND immediately start a fresh render - distinct from Play
   * / Open, which only navigate. */
  const openAndRender = useCallback(
    (id: string) => {
      openProject(id);
      startRender(id);
    },
    [openProject, startRender],
  );

  // First-run gate. Nothing below this - not even the Rail or Transport,
  // per the brief's "no wizard chrome" - renders until onboarding either
  // resolves (skip straight through) or the welcome screen has run and
  // completed. A settings-load failure falls through to the ordinary error
  // panel below instead of getting stuck here forever.
  if (!error && settings === null) {
    return <div className="welcome welcome--loading" />;
  }
  if (settings && !settings.onboarded) {
    return (
      <Welcome
        settings={settings}
        onComplete={(outputRoot) => setSettings({ ...settings, onboarded: true, output_root: outputRoot })}
      />
    );
  }

  let content: ReactNode;
  if (error) {
    content = (
      <div className="home">
        <p className="home__empty">Could not load AVG Studio: {error}</p>
      </div>
    );
  } else if (projects === null) {
    content = (
      <div className="home">
        <p className="home__empty">Loading…</p>
      </div>
    );
  } else {
    const live = projects.map((p) => applyLiveState(p, events));
    if (screen.name === "project") {
      const project = live.find((p) => p.id === screen.id);
      // `Studio`'s header back arrow renders only when `onBack` is passed,
      // and this never passed it - so the one documented way back out of a
      // project, without a relic of the card that opened it, was simply never
      // on screen.
      content = project ? (
        <Studio
          project={project}
          progress={events.byProject[project.id] ?? null}
          activePhase={events.phaseStarted?.project_id === project.id ? events.phaseStarted.phase : null}
          failure={events.failure?.project_id === project.id ? events.failure : null}
          cancelled={events.cancelled?.project_id === project.id ? events.cancelled : null}
          finished={events.finished?.project_id === project.id ? events.finished : null}
          livePhases={events.phases[project.id]}
          startError={startError}
          onStartRender={() => startRender(project.id)}
          onCancel={() => cancelRender(project.id)}
          onBack={() => setScreen({ name: "home" })}
        />
      ) : (
        <div className="home">
          <button type="button" className="btn" onClick={() => setScreen({ name: "home" })}>
            Back
          </button>
          <p className="home__empty">Unknown project: {screen.id}</p>
        </div>
      );
    } else if (screen.name === "create") {
      content = (
        <Create onCreated={handleProjectCreated} onGoToChannels={() => setScreen({ name: "channels" })} />
      );
    } else if (screen.name === "settings") {
      content = <Settings />;
    } else if (screen.name === "health") {
      content = <AppHealth />;
    } else if (screen.name === "channels") {
      content = <Channels />;
    } else {
      content = (
        <Home
          projects={live}
          byProject={events.byProject}
          jobs={jobs}
          onOpen={openProject}
          onRender={openAndRender}
          onCancel={cancelRender}
          onArchived={reloadProjects}
          storageBytes={storageBytes}
          onGoSettings={() => setScreen({ name: "settings" })}
          onGoHealth={() => setScreen({ name: "health" })}
          onGoChannels={() => setScreen({ name: "channels" })}
          onCreate={() => setScreen({ name: "create" })}
        />
      );
    }
  }

  return (
    <div className="app-shell">
      <Rail
        active={
          screen.name === "project"
            ? "studio"
            : screen.name === "create"
              ? "create"
              : screen.name === "channels"
                ? "channels"
                : screen.name === "settings"
                  ? "settings"
                  : screen.name === "health"
                    ? "health"
                    : "home"
        }
        onHome={() => setScreen({ name: "home" })}
        onCreate={() => setScreen({ name: "create" })}
        onStudio={openStudio}
        onChannels={() => setScreen({ name: "channels" })}
        onSettings={() => setScreen({ name: "settings" })}
        onHealth={() => setScreen({ name: "health" })}
        palette={palette}
        onToggleDayNight={toggleDayNight}
        quickPanelOpen={quickPanelOpen}
        onToggleQuickPanel={() => setQuickPanelOpen((v) => !v)}
      />
      <div className="app-shell__main">
        <TopBar screen={screen.name}>
          <StatusBar
            connected={events.connected}
            loading={projects === null}
            activity={events.activity}
            stickyQueue={events.stickyQueue}
            onAcknowledge={events.acknowledgeSticky}
          />
        </TopBar>
        {/* `key` on the screen name, not the content: remounting on a route
            change is what lets the enter transition actually run each time
            rather than only on first paint.

            The animated element is a wrapper INSIDE the scroll container,
            never the container itself. `.screen-enter` animates a
            transform, and a transformed box contributes its shifted
            position to its ancestor's scrollable overflow - with the class
            on `.app-shell__content` the document was 6px taller than the
            viewport for the animation's 0.18s and grew a second scrollbar
            next to the real one. */}
        <div className="app-shell__content">
          <div className="app-shell__screen screen-enter" key={screen.name}>
            {content}
          </div>
        </div>
        <Transport
          events={events}
          projects={projects ?? []}
          jobs={jobs}
          onCancel={cancelRender}
          onOpen={openProject}
        />
      </div>
      {/* Mounted once, at this sibling level - not inside
          `.app-shell__content` - so switching screens never unmounts it or
          loses its tab and drag position (spec §1). */}
      <QuickPanel open={quickPanelOpen} onOpenChange={setQuickPanelOpen} />
    </div>
  );
}
