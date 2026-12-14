import React, { useState } from "react";
import type { ProjectDoc } from "./api";
import { thumbnailUrl } from "./api";

type CardState = "done" | "failed" | "running" | "incomplete";

interface Resolved {
  state: CardState;
  failedPhase?: string;
}

/**
 * Derives the card's state from the project's phases. Unchanged logic —
 * failed still takes priority over running, because a pipeline that died
 * mid-phase can leave a stale "running" record behind and a dead render
 * must never read as live.
 */
function resolveState(project: ProjectDoc): Resolved {
  const phases = Object.entries(project.phases ?? {});

  const failed = phases.find(([, p]) => p.status === "failed");
  if (failed) return { state: "failed", failedPhase: failed[0] };

  const running = phases.find(([, p]) => p.status === "running");
  if (running) return { state: "running" };

  const allDone = phases.length > 0 && phases.every(([, p]) => p.status === "done");
  if (allDone && project.master_output) return { state: "done" };

  return { state: "incomplete" };
}

function formatCreated(iso?: string): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  const pad = (n: number) => String(n).padStart(2, "0");
  const month = d.toLocaleString("en-US", { month: "short" });
  return `${d.getDate()} ${month} · ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export interface ProjectCardProps {
  project: ProjectDoc;
  onOpen: (id: string) => void;
  onRender: (id: string) => void;
}

/**
 * One project's card (neutral studio layout, SPEC §5.1): a 164px thumbnail
 * strip on top with the aspect tag, then a body with title + status badge,
 * a real-data meta line, and the card's actions as plain secondary buttons.
 * The whole card still opens the project; the buttons stop propagation.
 *
 * The empty state is a drawn frame icon rather than the `▤` glyph.
 */
function ProjectCardImpl({ project, onOpen, onRender }: ProjectCardProps) {
  const { state, failedPhase } = resolveState(project);
  const created = formatCreated(project.created);
  const [thumbBroken, setThumbBroken] = useState(false);
  // A project that predates Slice 5 (or has never been touched via the
  // takes routes yet) reports `takes: []` from `GET /api/projects` - it is
  // still, conceptually, exactly one take, so this never reads as "0
  // takes" (see `avg.core.takes.migrate_to_takes`, which only actually
  // creates that take once Studio's own `GET .../takes` call runs).
  const takeCount = Math.max(project.takes?.length ?? 0, 1);

  const open = () => onOpen(project.id);
  const render = () => onRender(project.id);

  // Status badge in the card body (SPEC 5.1): done/failed carry their
  // status colours, running wears the accent, incomplete stays neutral.
  // The thumbnail itself only carries the aspect tag, always dark.
  let statusChipClass = "chip";
  let statusLabel = "Incomplete";
  if (state === "done") {
    statusChipClass = "chip chip--ok";
    statusLabel = "Done";
  } else if (state === "failed") {
    statusChipClass = "chip chip--bad";
    statusLabel = failedPhase ? `Failed · ${failedPhase}` : "Failed";
  } else if (state === "running") {
    statusChipClass = "chip chip--accent";
    statusLabel = "Rendering";
  }

  // Meta line from real fields only: aspect · resolution (when the project
  // carries short_edge) · takes · day. No resolution is invented when the
  // document has none.
  const day = created ? created.split(" · ")[0] : null;
  const meta = [
    project.aspect_ratio,
    project.short_edge ? `${project.short_edge}p` : null,
    `${takeCount} take${takeCount === 1 ? "" : "s"}`,
    day,
  ]
    .filter((v): v is string => typeof v === "string" && v.length > 0)
    .join(" · ");

  return (
    <article className="project-card" onClick={open}>
      <div className={`project-card__thumb${thumbBroken ? " project-card__thumb--empty" : ""}`}>
        {thumbBroken ? (
          // `GET .../thumbnail` 404s honestly for a project that never
          // generated an image. A grey frame icon reads as a broken image;
          // a sentence says which of the two it actually is.
          <p className="project-card__noimg">No images yet</p>
        ) : (
          <img src={thumbnailUrl(project.id)} alt="" loading="lazy" onError={() => setThumbBroken(true)} />
        )}
        <span className="pill project-card__tag">{project.aspect_ratio}</span>
      </div>

      <div className="project-card__body">
        <div className="project-card__top">
          <h3 className="project-card__title" dir="auto" title={project.title}>
            {project.title}
          </h3>
          <span className={statusChipClass}>{statusLabel}</span>
        </div>
        <p className="project-card__meta">{meta}</p>

        {/* No `.btn--primary` anywhere on a card. Home spends its one
            filled action on "New video"; thirteen filled buttons in a grid
            taught the user nothing about which one to press. The card's
            actions stay the app's own verbs (Play / Run again / Resume /
            Open) - only their placement moved into the card body, per
            SPEC 5.1. */}
        <div className="project-card__act" onClick={(e) => e.stopPropagation()}>
          {state === "done" && (
            <>
              <button type="button" className="btn" onClick={open}>
                Play
              </button>
              <button type="button" className="btn" onClick={render}>
                Run again
              </button>
            </>
          )}
          {state === "failed" && (
            <>
              <button type="button" className="btn" onClick={render}>
                Resume
              </button>
              <button type="button" className="btn" onClick={open}>
                Open
              </button>
            </>
          )}
          {(state === "running" || state === "incomplete") && (
            <button type="button" className="btn" onClick={open}>
              {state === "running" ? "Open studio" : "Open"}
            </button>
          )}
        </div>
      </div>
    </article>
  );
}

/**
 * Wrapped in `React.memo` (Slice 30) - `Home`'s own re-renders (the
 * continuous `GET /api/jobs` poll in `App.tsx` updates `jobs` state
 * unconditionally, which cascades down regardless of whether anything
 * about THIS card's own project changed) no longer force every card in
 * the grid to re-render along with it, as long as its own props
 * (`project`, `onOpen`, `onRender`) stay referentially stable - which
 * `App.tsx`'s `useCallback` wrapping of `openProject`/`openAndRender`
 * (Task 1) is what actually makes true, not this alone.
 */
export default React.memo(ProjectCardImpl);
