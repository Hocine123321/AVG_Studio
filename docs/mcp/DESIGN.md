# AVG Studio as a tool for AI agents - design

Status: **proposal, nothing built yet.** Written 2026-12-13 against branch `electron-ci`.

## 1. The idea

An AI agent (the user's own bots, Claude, others) makes a whole video by
*operating the app*. The app is not a chatbot wrapper; it is a powerful,
deterministic studio the agent drives through tools: it picks a channel and a
topic, runs the pipeline phase by phase, **looks at what each phase produced**,
and decides to proceed, redo with different settings, switch AI provider, or
stop - with the human able to watch, veto and take over at any point.

Two MCP surfaces, because they are different products:

| | **Pipeline MCP** (primary) | **Operator MCP** (second) |
|---|---|---|
| What the agent controls | The studio's *capabilities*: projects, phases, takes, settings, providers, assets, export | The *application UI*: navigate, screenshot, read the screen, click, type |
| Level | Semantic ("run Director 1 with provider X") | Visual / UI ("open Settings, click App Health") |
| Lives in | The Python server, mounted on the existing FastAPI app | Electron main process (it owns the window) |
| Use | Producing videos, unattended | QA of the UI, guided help, anything the API lacks |
| Default | On, scoped, authenticated | **Off**, opt-in, read-only mode available |

The pipeline surface does the real work; the operator surface is the safety net
and the testing tool. Do not make agents click through the UI to do what a tool
can do directly.

## 2. What the code already gives us (verified)

- A complete REST+WS API (`avg/api/`): projects, **takes** (alternate versions of
  a video, with `POST .../takes/preview` returning what would re-run vs. be
  kept), per-take **artifacts** (`.../artifact/{key}`), images, thumbnails,
  video, jobs, costs, health, channels, keys (booleans only), live list.
- A runner that can already run **exactly one phase** (`run(only=<key>)`) or
  resume from any phase (`start_from`), persisting after every phase change.
  Eight phases: brief, script, director1, visuals, voice, director2,
  screen-text, render. This is the agent's stepping mechanism - **no new
  pipeline machinery is needed for "do one phase, then let the agent look".**
- Typed events (`PhaseStarted/Finished/Failed`, `JobStep`, `PipelineFinished`,
  ...) on `/ws/events`.
- A machine-readable catalogue of every user setting
  (`avg/core/settings_schema.py`, `GET /api/settings/schema`). An agent can
  *discover* what it may tune - this is what makes "more control and more
  variety" cheap to expose.
- Provider cooldown tracking and model health (`avg/config/provider_health.py`,
  `/api/health`), cost tables (`/api/costs`).

What does **not** exist yet: any human/agent approval gate between phases; stable
credentials for outside callers (today's token is minted per run and dies with
it); a way to turn an artifact into something an LLM can *judge* (images and
audio are files); automated checks that a rendered video is actually good.

## 3. Architecture

```
 agent (stdio client)        agent (HTTP client)         claude.ai / cloud bots
        |                           |                            |
   avg-mcp shim  ------------>  http://127.0.0.1:PORT/mcp  <--- tunnel + OAuth (phase 4)
                                    |
                      ┌─────────────┴──────────────┐
                      │  FastAPI app (avg.server)  │
                      │  /api/*  /ws/events  /mcp  │   one process, one event bus,
                      │  MCP tools = thin adapters │   one source of truth
                      └─────────────┬──────────────┘
                                    | (Electron main, separate)
                              Operator MCP  (webContents: screenshot / snapshot / input)
```

Decisions and why:

1. **MCP is mounted *inside* the running app's FastAPI process** (`/mcp`,
   streamable HTTP), not a second program. The agent then drives the *same*
   jobs, takes and event stream the human sees; there is no state to sync.
2. **Tools are thin adapters over the existing API**, called in-process through
   an ASGI client. The API stays the single source of truth; nothing is
   re-implemented, so a bug fixed in a route is fixed for agents too.
3. **A stdio shim (`avg-mcp`)** for clients that only speak stdio (Claude
   Desktop and many bots). It just forwards to the running app's `/mcp`.
4. **Long work is jobs, never a blocking call.** `start_*` returns a job id;
   `wait_for_job(id, timeout)` returns progress or the result; progress
   notifications are a bonus. A 6-minute render must not hold a tool call open.
5. **The app must be running** for v1 (it is the host). A headless
   `avg-server --mcp-only` mode (no window, runs as a service) is a natural
   follow-up and is what makes "AI makes videos while I sleep" real.

### Auth and safety (non-negotiable, designed before any tool exists)

- **Agent credentials**: named, revocable, long-lived, stored hashed; created in
  an "Agent access" screen. Each has **scopes** (`read`, `run`, `settings`,
  `export`) and **budgets**. Default for a new agent: `read` only.
- **Budgets are measured in what is actually scarce.** The app's text/voice
  models are free-tier only (paid models are unsupported), so there are no
  dollars to cap; **image generation is the token-limited resource**. Per agent:
  max image generations per day, max renders per day, max concurrent jobs,
  max takes per project. The cap is enforced server-side where images are
  generated, not by the agent's good behaviour. Starting defaults (tunable per
  agent): 60 images/day (~3-4 short videos), 6 renders/day, 2 concurrent jobs,
  8 takes/project; autonomy `supervised`.
- **Secrets never cross the boundary.** `list_keys` returns booleans (as the API
  does today). No tool returns, accepts-for-readback, or logs a provider key.
- **Spend control**: every costed action has an estimate first
  (`estimate_cost`); actions over a per-agent threshold need human confirmation
  in the UI; hard daily cap enforced server-side, not by the agent's good
  behaviour.
- **No filesystem paths in or out.** Artifacts are addressed by
  `(project, take, key)` and returned as content (text/JSON, downscaled images,
  transcripts). Prevents path traversal and leaking where the library lives.
- **Local exposure**: bind loopback only; validate `Origin`/`Host` (DNS
  rebinding is a real attack on localhost MCP servers); token on every request.
- **Prompt injection is the main threat model.** Text from the web, scripts or
  captions can reach the agent and try to make it call tools. Scopes, budgets,
  confirmation thresholds and the audit log are the defence; the agent's
  judgement is not.
- **Audit log ("flight recorder")**: every tool call, who, args (redacted),
  result, cost - stored with the project and shown as a timeline in the UI.
  Anything an agent does is visible and **undoable through takes** (an agent
  works in a new take; the user's selected take is untouched until promoted).
- **Operator MCP**: opt-in per session, optional read-only (screenshot +
  snapshot only), refuses to act on or capture secret-entry fields, screenshots
  are not persisted unless asked.

## 4. Pipeline MCP - tool surface (v1 proposal)

Discover
- `get_capabilities` - providers + health + cooldowns, models, cost table, limits
- `list_channels`, `get_channel`, `list_projects`, `get_project`
- `list_settings(scope?)`, `describe_setting(id)` - from the schema catalogue
- `get_phase_catalog` - each phase, what it produces, which settings affect it

Create and drive
- `create_project(topic, channel?, overrides?)` (does not auto-run)
- `run_phase(project, phase, take?)`  -> job   *(the stepping primitive)*
- `run_until(project, phase)` / `resume(project, from_phase)` -> job
- `cancel(project)`, `wait_for_job(job, timeout)`
- `set_overrides(project, {...})`, `switch_provider(project, phase, provider, model?)`
- `preview_take(...)` (what re-runs, estimated cost) then `create_take(overrides, reroll_from)`
- `select_take(take)`, `export_take(take, format)`

Inspect and review  *(this is what lets an agent judge its own work)*
- `get_artifact(project, take, key)` - structured JSON for brief/script/director plans
- `get_review_pack(project, take, phase)` - see §5
- `qa_report(project, take)` - objective checks, see §6
- `get_events(project, since)` - recent events/errors for diagnosis
- `get_costs(project?)`

MCP **prompts/resources** carry the *playbook*: a `director_playbook` prompt (the
workflow, a quality rubric per phase, when to re-roll vs. switch provider) so any
agent starts competent, and `avg://projects/{id}` resources for passive context.

## 5. The review loop (screenshots after each phase)

After every phase the app builds a **review pack** an LLM can actually judge:

| Phase | Pack contents |
|---|---|
| brief / script | text + word count, pacing (words/sec at chosen voice), hook strength fields |
| director1 | scene table: role, beat, duration, image prompt |
| visuals | **contact sheet** (all scene images in one downscaled grid) + per-scene thumbs, flagged duplicates/near-duplicates, prompt-vs-image notes |
| voice | transcript with timings, per-line duration, loudness, silences, clipping |
| director2 / screen-text | timeline JSON + caption preview frames |
| render | keyframes grid, ffprobe facts, QA report (§6), poster frame |

Delivered by `get_review_pack` and pushed as a notification when a phase ends.
(Audio is not sent as audio - most agents cannot hear it; transcript + measured
facts are more useful than a waveform image.)

The agent then chooses: **proceed**, **re-roll** (new take from a scene/phase),
**change provider/model**, **edit overrides**, or **escalate to the human**.
Autonomy is a per-agent/per-project setting:

- `manual`   - agent proposes, human approves each phase in the UI
- `supervised` - agent runs; review pack shown to the human with a veto window
- `autonomous` - agent runs to the end within its budget

## 6. Reliability - the prerequisite, not an afterthought

An agent amplifies whatever the app does; flaky rendering becomes flaky videos at
scale, unattended. Before (and alongside) MCP:

1. **Golden-path end-to-end test in CI on both OSes** - *built* (2026-12-14):
   `tests/e2e/golden.py` fakes only the network (a mock `httpx` transport under
   the real provider code, text models routed by model name), runs all eight
   phases and the real render, and `avg.media.qa` inspects the mp4. It
   immediately found that **no render could succeed**: moviepy had been removed
   from the dependencies, but `render_project` imports it first thing (and the
   ffmpeg engine hands directional pans, slide/whip transitions, vignette and
   grain to it anyway). Fixed; `tools/smoke_desktop.py render` repeats the
   check against the *frozen* binary via `avg-server --render-project`.
2. **`avg/media/qa.py` - objective video QA** with no model needed: black
   frames, frozen frames, silence gaps, loudness (LUFS) and clipping, caption
   timing vs. transcript, scene-length variance, aspect/resolution. Exposed as
   `qa_report` - the agent's first, cheapest line of review.
3. Provider failover and resumability already exist (cooldowns, write-through
   persistence) - exercise them in the golden path (kill mid-run, resume).

## 7. Roadmap

| Phase | Deliverable | Done when |
|---|---|---|
| 0 | Golden-path E2E + `qa.py` | CI produces and validates a real mp4 on Linux **and** Windows |
| 1 | MCP core: `/mcp`, stdio shim, agent credentials + scopes + audit log, async jobs, discover/create/run/take tools | Claude Code / Claude Desktop makes a video through tools only; in-memory MCP client tests in CI |
| 2 | Review packs, autonomy levels, cost governor, playbook prompt | agent completes a run in `supervised` mode and catches a deliberately broken phase |
| 3 | Operator MCP (Electron) | agent screenshots/navigates the UI; read-only mode; secret fields blocked |
| 4 | Remote access (tunnel + OAuth), notifications/webhooks, headless mode | claude.ai-style and cloud bots can connect; completion pings to chat apps |
| 5 | Publish pack + upload, series/batch, in-app agent, app-as-MCP-*client* | see backlog |

## 8. Backlog of ideas (unprioritised)

- **One tool layer, two users**: the in-app Editing-page assistant uses the same
  tools as external agents - build it once.
- **App as MCP *client* too**: plug in stock-footage search, music libraries,
  web research, other image/voice providers as MCP servers. "More variety"
  becomes installable instead of coded.
- **Scene-level surgery**: re-roll image N, re-voice line M, swap the music,
  re-time one caption - tools over the existing take/`reroll_from` machinery.
- **Variants and selection**: N hooks / thumbnails / titles per video; agent
  scores against a rubric and picks. Publish pack = title, description, tags,
  thumbnail, chapters.
- **Publish tool** (YouTube etc.) behind a human-confirm scope.
- **Series/batch mode**: a channel content plan; agent produces a week of videos
  within a budget.
- **Performance feedback loop**: feed analytics (retention, CTR) back as a
  resource so the agent refines the channel's style lock over time.
- **Playground/dry-run mode** with cheap or fake providers so an agent can test a
  plan for pennies before the real run.
- **Role-scoped multi-agent crews**: a writer, an art director and a QA reviewer
  with different credentials (e.g. QA cannot spend).
- **Replayable runs**: the audit log doubles as a recipe - re-run a successful
  video's exact tool sequence on a new topic.
- **Notifications** to Telegram/Discord/etc. for the user's bots.

## 9. Decisions (2026-12-13)

1. **Agents run on the same machine for now** (grokbot, openbot): stdio shim +
   loopback HTTP is enough. A public secure URL is planned later for the Claude
   chat use case (phase 4: tunnel + OAuth); nothing in v1 should preclude it.
2. **Defaults left to the implementer** - see the budgets in section 3. Models
   are free-only; the image-generation cap is the real limiter.
3. **Phase 0 and Phase 1 are built together.**
4. **No headless mode.** The window-first app is the host.

Still open: which MCP transports openbot and grokbot actually speak (stdio vs
streamable HTTP) - the shim covers both, but confirm before building auth UX.
