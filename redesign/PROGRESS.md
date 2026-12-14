# Redesign progress — Neutral dark studio (SPEC.md §9 order)

Working subfolder: `redesign/` (handoff reference copy in `redesign/handoff-ref/`,
screenshots in `redesign/screenshots/`). App edits happen in place in `web/`
per SPEC ("implement in the app's existing React components"); this folder only
holds the redesign ledger/artifacts so the checkout diff stays readable.

Local git only (this checkout arrived without `.git`); nothing is pushed.
Baseline tracks `web/` + `redesign/` only — `avg/` was deliberately left
untracked, which matters for one test below.

## Commits (SPEC §9 order) — all done
1. `c7c3f08` Tokens + Inter + palette hook/storage + first-paint script
2. `4a8846a` Base: type, buttons, inputs, selects, toggles, badges, chips, cards, tabs, focus; blobs/shadows/sheen/wash removed
3. `3825ab3` Shell: rail, top bar with status pill, transport
4. `3d67638` Home (hero live card, project cards, overview)
5. `76adb48` Create (single form card, labelled grid; no invented right column)
6. `93d219f` Studio (phase card grid, spine nodes, flat artifact panels, takes)
7. `b61ae6c` Channels + App health
8. `a2e8a7a` Settings restyle + Appearance palette picker + cross-instance palette sync
9. `67eb562` Quick panel + Live List + Welcome
10. `65f040f` Fix legacy token refs (`--sage`/`--bad`/`--dim`) in Transport/TakeStrip inline styles
11. overview chip stretch fix (visual-pass) + this ledger update

## Verification (SPEC §10)
- `npm run build` + `npm run lint` in `web/`: pass (final build after commit 10).
- `python -m pytest tests -q` (venv `.venv-redesign`, Python 3.14): **1220 passed,
  14 skipped, 1 failed** — `test_no_new_setting_ships_without_a_backend_reader`.
  That test shells out to `git grep -- avg/`; this checkout's `avg/` is untracked in
  the local git created for the redesign, so the grep finds nothing and every
  setting reads as unwired. With `avg/` temporarily indexed (`git add avg tests`,
  then reset — no backend files changed), the file passes 5/5. Pre-existing
  environment artefact, not a redesign regression; on the real repo (where `avg/`
  is tracked) it passes as before. CLAUDE.md's "671 tests" figure predates this
  checkout's 1235.
- Palette tokens in `web/src/tokens.css` checked programmatically against
  `tokens/palettes.json`: all 35 tokens × 4 palettes match; Mono Noir also on
  `:root`; `--media`/`--on-media` defined once (palette-independent).
- Handoff `contrast_results.json`: 37 checks/palette, 0 failures (unchanged values).
- In-browser computed styles at 1440×900 (dev server + real local data): body
  `#0A0A0B`/Inter 13px, h1 24/32/600, primary button `#F5F5F7` on `#0A0A0B`,
  radius 6, no shadow. All four palettes verified in-browser via a throwaway
  harness page in `web/dist` (deleted after): body/panel/primary colours match
  `palettes.json` exactly in mono/midnight/orchid/daylight, and `--media` stays
  `#0E0F11` in Daylight.
- Leftover sweeps: no `#e08a4e`/Caprasimo references outside comments; no `.blob`
  nodes left in TSX (CSS keeps `.blob{display:none}` harmlessly); no drop shadows
  (only inset rings + the topic-focus glow + caption shadow, per SPEC); radii
  ≤10px; one `btn--primary` per view except mutually exclusive states (Channels
  header button stays visible-but-disabled while the create form's primary is
  active — pre-existing structure, left as-is); no native `<select>`; the one
  checkbox input is the hidden `.select-dot` pattern. Custom-property sweep:
  every `var(--x)` used in `web/src` is defined (sole exception `--ink`, only in
  a comment).

## Screenshot pass — done on retry (browser pane drawn)
1440×900 captures in `redesign/screenshots/`: Home, Create, Studio, Channels,
App health, Settings, Settings-Appearance, Quick panel in Mono Noir, plus
Home/Studio/Settings in Midnight, Orchid Noir and Daylight. Driven live
through the real UI: Appearance picker clicks switch palettes (Selected mark
updates), and the rail day/night round-trip Midnight → Daylight → back to
Midnight was verified (lastDark). Fixes from the visual pass: commit 11
(overview chip stretching full card width).
Known capture artefacts (demo data/env, not app defects): the seeded demo
project's thumbnail 404s ("No images yet") because this dev checkout has no
vendored ffmpeg for thumbnail extraction, its render player errors on the
missing final.mp4, and Script/Render phase rows read pending because the
seed carries no script/render substate. App health likewise honestly reports
ffmpeg/moviepy missing in this venv-less dev environment.

## Conflicts / deviations found (SPEC: keep app behaviour, report)
- **Top-bar channel chip omitted** (§4.1): App.tsx holds no channel state;
  SPEC says leave it out rather than add API calls for it. Breadcrumb + status
  pill are in. (Overview.tsx already fetches the label for its own card.)
- **Status pill now shows its label** (and WS percent when reported): the
  component previously painted icon-only and carried the label in aria only.
  States, detail panel, docked logic and aria labels unchanged; docked now
  reads "Ready" in-bar instead of the floating pull-tab sliver.
- **Settings scope control**: kept the existing switch (role/aria/disabled
  identical) inside a segmented-style track, per §4.5's "either" allowance.
- **`chip--amber` remapped to `--warn`**: it previously meant running/manual/
  needs-review at once. Running → `chip--accent` (Studio), partial and
  needs-review → warn, queued → neutral, Live List "Added by you" → accent.
- **Studio cost card (§5.3) not built**: the app has no per-take text/image/
  voice cost breakdown to fill it with (header spend chip + per-phase strip
  already show real figures); inventing rows would violate §0.
- **Phase thread**: single continuous line kept per §4.9; it cannot show
  per-segment done colouring without new markup, so it stays `--line-strong`
  while nodes carry done/running/failed/warn state.
- **Project card thumbnails** are the mockup's uniform 164px crop (aspect tag
  rides on the thumb) instead of the app's true-aspect masonry heights (§5.1).
- **`theme` backend setting** still written (daylight→"day", dark→"night") so
  the settings document stays valid (§6.5); schema untouched.
- **Demo project for verification** (`redesign-screenshot-demo` in the local
  library) was created for the Home screenshot check and deleted afterwards;
  no generation/API calls were made (no live provider calls, per repo rules).

## Screenshots
- `redesign/screenshots/` — 17 captures (see above), taken on the dev server
  (`tools/dev_serve.py`, token devtoken) at 1440×900 against the local library
  plus the since-deleted `redesign-screenshot-demo` seed project.
