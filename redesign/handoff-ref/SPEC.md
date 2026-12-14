# AVG Studio — UI overhaul spec ("Neutral dark studio")

Design handoff for **Hocine123321/AVG_Studio**, branch **electron-ci**. Prepared 2026-12-13.
Approved by Hocine: the layout and style in \`mockups/\`, with **Mono Noir** as the default palette.

---

## 0. How to read this package

| Path | What it is |
|---|---|
| \`mockups/01-home.png\` … \`mockups/07-quick-panel.png\` | The approved screens, **Mono Noir** (default). 2880×1800 = 1440×900 @2x; \`06-settings.png\` is 2880×2480 (1440×1240) because the Appearance card sits below the fold. |
| \`mockups/*.html\` + \`mockups/styles.css\` | The same screens as static HTML/CSS. **This is the reference to match**: every size, colour, radius and spacing value is in \`styles.css\`. Open the HTML files in a browser (they work offline). |
| \`palettes/<id>/01-home.png, 03-studio.png, 06-settings.png\` | Home, Studio and Settings in each of the four palettes (\`mono\`, \`midnight\`, \`orchid\`, \`daylight\`). |
| \`palettes/palettes-compare.png\` | Home in all four palettes, side by side. |
| \`overview.png\` | All seven Mono Noir screens plus the token summary. |
| \`tokens/tokens.css\` | Drop-in token layer: all four palettes, Mono Noir as \`:root\`, type/spacing/radius vars, and aliases for the old Organic Night token names. |
| \`tokens/palettes.json\` | The same palette values as data (names, mode, descriptions, tokens). |
| \`contrast_results.json\` | WCAG contrast results per palette (0 failures). |
| \`tools/\` | The scripts that generated the mockups (\`gen.py\`, \`palettes.py\`, \`render.sh\`, \`contrast_check.py\`). Not needed to implement; useful to regenerate or re-check. |

**Mockups are the visual reference; the app's code is the behavioural reference.**
Rebuild the look inside the app's existing React structure (\`web/src/*.tsx\`, classes styled in \`web/src/tokens.css\`). Do **not** paste the static mockup HTML into the app.

**Sample data.** Every number and name in the mockups (costs such as \`$4.820\`, \`642 MB\`, \`68%\`, \`01:42\`, project titles, health results, model names, "Deep History Shorts") is placeholder. Always render the real data the app already has. If the app has no data for something a mockup shows, leave it out rather than inventing it (see §8).

---

## 1. Goal and non-goals

**Goal.** Replace the current "Organic Night" look (warm brown-black \`#1c1a16\`, terracotta \`#e08a4e\`, Caprasimo + Figtree, big radii, shadows, decorative blobs) with the neutral dark studio look in the mockups, and add a palette picker with four palettes in Settings.

**Non-goals.**
- No behaviour changes. Every screen, control, state, API call, WebSocket event, job state and keyboard shortcut keeps working exactly as today.
- No backend changes (\`avg/\`), no Electron changes (\`desktop/\`) beyond what styling needs (it should need none).
- No new features apart from the palette picker in **Settings → Appearance** and the palette-aware rail day/night button.
- No route/navigation changes. The app has no router; screens are the \`Screen\` union in \`web/src/App.tsx\`.
- Do not remove existing functionality that the mockups happen not to show (for example the bottom **Transport** bar, the **Archived** view, bulk select, take rename/delete, the status pill's detail panel, the quick panel's drag and resize). Restyle it to match the new look instead.

---

## 2. Current code map

Stack: Electron (\`desktop/\`) + FastAPI (\`avg/\`) + React 19 / Vite (\`web/\`). All UI styling lives in one stylesheet, \`web/src/tokens.css\` (~5,000 lines, imported once in \`web/src/main.tsx\`). Components carry class names; there are no CSS modules.

| Area | Files |
|---|---|
| Tokens, base styles, every component style | \`web/src/tokens.css\` |
| App shell, screen switching, quick panel open state | \`web/src/App.tsx\` (renders \`.app-shell\` → \`Rail\`, \`.app-shell__main\` → content, \`Transport\`, \`StatusBar\`, and \`QuickPanel\`) |
| Theme (night/day) | \`web/src/theme.ts\` (\`useTheme\`, \`data-theme\` on \`<html>\`, localStorage \`avg.theme\`, settings key \`theme\`) |
| Left rail | \`web/src/Rail.tsx\` |
| Icons | \`web/src/Icons.tsx\` (hand-written inline SVGs) |
| Status pill (top-right activity indicator + detail panel) | \`web/src/StatusBar.tsx\` |
| Bottom render bar | \`web/src/Transport.tsx\` |
| Phase names/order | \`web/src/phases.ts\` — Brief, Script (Draft · Segmentation), Director I, Visuals, Voice & audio, Director II, Screen Text, Render (Base video · Overlays & captions) |
| First-run screens | \`web/src/Welcome.tsx\` (not in the mockups; see §8.8) |

Old tokens in use today (\`:root\` = night, \`[data-theme="day"]\` = day): \`--canvas\`, \`--panel\`, \`--surface\`, \`--surface-2\`, \`--line\`, \`--line-2\`, \`--text\`, \`--muted\`, \`--dim\`, \`--accent\`, \`--accent-soft\`, \`--accent-deep\`, \`--sage\`, \`--sage-deep\`, \`--bad\`, \`--bad-deep\`, \`--radius-sm/‑/lg/xl\`, \`--shadow-sm/md/lg\`, \`--top-sheen\`, \`--font-heading\`, \`--font-body\`, \`--font-mono\`, density vars \`--pad/--gap/--cardmin/--row\`, \`--motion-scale\`. \`tokens/tokens.css\` in this package aliases the old names to the new ones so the first commit can swap the token layer without breaking any rule.

---

## 3. Design tokens

### 3.1 Palette table

Tokens map 1:1 to CSS custom properties (\`--bg\`, \`--panel\`, …). Values are exactly those in \`tokens/palettes.json\` and \`mockups/styles.css\`.

| Token | Mono Noir \`mono\` **(default)** | Midnight \`midnight\` | Orchid Noir \`orchid\` | Daylight \`daylight\` (light) |
|---|---|---|---|---|
| \`bg\` app background, rail, top bar | \`#0A0A0B\` | \`#0E1320\` | \`#17101B\` | \`#F4F2EE\` |
| \`panel\` cards, popovers | \`#131315\` | \`#151B2B\` | \`#201727\` | \`#FFFFFF\` |
| \`raised\` secondary buttons, hover fill of rail items, selected rows | \`#1C1C1F\` | \`#1D2538\` | \`#2B2034\` | \`#EFECE6\` |
| \`inset\` inputs, wells | \`#070708\` | \`#0B101B\` | \`#120C16\` | \`#F8F7F4\` |
| \`stage\` outside the app frame / letterbox | \`#000000\` | \`#080B13\` | \`#0C070F\` | \`#DEDAD2\` |
| \`hover\` button hover | \`#2A2A2E\` | \`#27304A\` | \`#382A44\` | \`#E3DFD7\` |
| \`line\` hairline borders, dividers | \`rgba(255,255,255,.08)\` | \`rgba(255,255,255,.08)\` | \`rgba(255,255,255,.08)\` | \`rgba(27,31,42,.12)\` |
| \`line-strong\` button/secondary borders | \`rgba(255,255,255,.14)\` | \`rgba(255,255,255,.14)\` | \`rgba(255,255,255,.14)\` | \`rgba(27,31,42,.22)\` |
| \`line-input\` input, select, toggle-off borders | \`rgba(255,255,255,.38)\` | \`rgba(255,255,255,.38)\` | \`rgba(255,255,255,.38)\` | \`rgba(27,31,42,.58)\` |
| \`text\` | \`#F5F5F6\` | \`#EEF2FA\` | \`#F6EEF8\` | \`#1B1F2A\` |
| \`muted\` secondary text, icons | \`#A0A0A8\` | \`#98A3BD\` | \`#B3A0BC\` | \`#565C6B\` |
| \`faint\` tertiary icons (unticked star) | \`#7C7C85\` | \`#7A86A3\` | \`#8C7897\` | \`#757B89\` |
| \`accent\` | \`#F5F5F7\` | \`#86A8FF\` | \`#EE82D6\` | \`#0B7285\` |
| \`accent-hover\` | \`#FFFFFF\` | \`#A3BDFF\` | \`#F5A0E2\` | \`#0A5F6F\` |
| \`on-accent\` text/icon on accent | \`#0A0A0B\` | \`#0A1230\` | \`#2A0725\` | \`#FFFFFF\` |
| \`accent-media\` accent on footage (captions, scrubber) | \`#F5F5F7\` | \`#86A8FF\` | \`#EE82D6\` | \`#5CD1E6\` |
| \`accent-bg\` | \`rgba(245,245,247,.10)\` | \`rgba(134,168,255,.10)\` | \`rgba(238,130,214,.10)\` | \`rgba(11,114,133,.09)\` |
| \`accent-line\` | \`rgba(245,245,247,.40)\` | \`rgba(134,168,255,.40)\` | \`rgba(238,130,214,.40)\` | \`rgba(11,114,133,.45)\` |
| \`accent-dim\` | \`rgba(245,245,247,.25)\` | \`rgba(134,168,255,.25)\` | \`rgba(238,130,214,.25)\` | \`rgba(11,114,133,.25)\` |
| \`accent-glow\` focus halo on the topic textarea | \`rgba(245,245,247,.22)\` | \`rgba(134,168,255,.22)\` | \`rgba(238,130,214,.22)\` | \`rgba(11,114,133,.22)\` |
| \`done\` | \`#5FD68F\` | \`#5FD3A0\` | \`#62D69A\` | \`#2F7D32\` |
| \`done-bg\` | \`rgba(95,214,143,.10)\` | \`rgba(95,211,160,.10)\` | \`rgba(98,214,154,.10)\` | \`rgba(47,125,50,.09)\` |
| \`failed\` | \`#FF6B5E\` | \`#F2706F\` | \`#FF6A4D\` | \`#C23B2E\` |
| \`failed-bg\` | \`rgba(255,107,94,.10)\` | \`rgba(242,112,111,.10)\` | \`rgba(255,106,77,.10)\` | \`rgba(194,59,46,.09)\` |
| \`failed-line\` | \`rgba(255,107,94,.35)\` | \`rgba(242,112,111,.35)\` | \`rgba(255,106,77,.35)\` | \`rgba(194,59,46,.40)\` |
| \`warn\` **warning uses this, never the accent** | \`#F0B93E\` | \`#E9B949\` | \`#F0B93E\` | \`#8F5A00\` |
| \`warn-bg\` | \`rgba(240,185,62,.10)\` | \`rgba(233,185,73,.10)\` | \`rgba(240,185,62,.10)\` | \`rgba(143,90,0,.10)\` |
| \`tint\` neutral badge / count chip fill | \`rgba(255,255,255,.06)\` | \`rgba(255,255,255,.06)\` | \`rgba(255,255,255,.06)\` | \`rgba(27,31,42,.06)\` |
| \`tint-2\` progress track | \`rgba(255,255,255,.08)\` | \`rgba(255,255,255,.08)\` | \`rgba(255,255,255,.08)\` | \`rgba(27,31,42,.09)\` |
| \`tint-faint\` table header fill | \`rgba(255,255,255,.02)\` | \`rgba(255,255,255,.02)\` | \`rgba(255,255,255,.02)\` | \`rgba(27,31,42,.03)\` |
| \`scrim\` behind the quick panel | \`rgba(10,10,11,.72)\` | \`rgba(14,19,32,.72)\` | \`rgba(23,16,27,.72)\` | \`rgba(244,242,238,.62)\` |
| \`color-scheme\` | dark | dark | dark | light |

**Fixed media colours (same in every palette):** \`--media: #0E0F11\`, \`--on-media: #F2F3F5\`, thumbnail tag fill \`rgba(14,15,17,.78)\`. Footage thumbnails, the video frame, captions, the scrubber and the tags on thumbnails **stay dark in Daylight too**.

Palette descriptions (used on the swatch cards):
- **Mono Noir** — "True black and pure neutrals with a white accent. The chrome disappears; only footage and status carry colour." Badge: **Default**.
- **Midnight** — "Blue-black ink with a cool periwinkle accent. Calm and cinematic; warm and cool footage both pop."
- **Orchid Noir** — "Plum-black with a hot orchid accent. Expressive and a little editorial, like a colour-grading suite."
- **Daylight** — "Warm paper white with a deep teal accent. For bright rooms and daytime editing; footage keeps its dark letterbox." Badge: **Light**.

### 3.2 Colour rules
- One accent per palette. The accent marks the primary action, the current/active item, live progress, focus and selection.
- Status colours are independent of the accent: done = \`--done\`, failed = \`--failed\`, warning / needs review = \`--warn\`. In Mono Noir the accent is white, so status colours are the only hues in the chrome; keep them.
- Queued / not started / cancelled are neutral (\`--muted\` on \`--tint\`). A cancel is not a failure.
- No gradients on chrome, no glows, **no drop shadows** (the only exceptions in the mockup are the focus halo on the Create topic textarea and the caption text-shadow on footage). Remove the Organic blobs (\`.blob\`), the top sheen and the image "wash" filter (\`.washed\`) — footage is shown as-is.

### 3.3 Typography
- **Inter** everywhere (variable font, weights 400–700 used). Self-host it like the current fonts: put it in \`web/public/fonts/\` and declare \`@font-face\` in \`tokens.css\`. \`mockups/fonts/Inter.ttf\` is Inter 4.x variable (opsz, wght); convert to woff2 if you like. Do not load fonts from the network. Headings use Inter too — Caprasimo goes away.
- Tabular numbers everywhere (\`font-variant-numeric: tabular-nums\` on \`body\`), so percentages, timecodes, costs and sizes don't jitter.
- Base: 13px / 20px, weight 400. Antialiased.

| Role | Size / line | Weight | Notes |
|---|---|---|---|
| Big percentage (live render, Studio render) | 40 / 40 | 600 | \`-.03em\`, colour \`--accent\` |
| Page title \`h1\`, overview card value | 24 / 32 | 600 | \`-.015em\` |
| Section title (live render title) | 18 / 24 | 600 | |
| Card title, project card title, settings group title | 14 / 20 | 600 | |
| Body, buttons, inputs, rows | 13 / 20 | 400–500 | buttons 500, primary 600 |
| Meta, help, chips, small buttons, labels above fields | 12 / 16 | 400–500 | \`--muted\` |
| Kicker, uppercase labels (\`.lbl\`), badges, table headers | 11 / 16 | 600 | uppercase, \`letter-spacing: .08em\`, \`--muted\` |

Type scale is **11 / 12 / 13 / 14 / 18 / 24 / 40**. Two small exceptions exist in the mockups: 16px for the channel card name and the topic textarea, 10px for badges inside take chips.

### 3.4 Spacing, radii, borders
- 8px grid with a 4px half-step: \`--s1 4 · --s2 8 · --s3 16 · --s4 24 · --s5 32\`. Page padding 24px; gap between cards 16px; card inner padding 16px.
- Radii: **6px** (\`--r-s\`) for buttons, inputs, selects, badges, chips, rail items, thumbnails; **10px** (\`--r-m\`) for cards, panels, popovers and the quick panel; 4px for tiny tags on thumbnails, checkboxes and count chips. Pills/circles only for dots, toggle knobs and the round theme button.
- Borders are 1px hairlines: \`--line\` for cards and dividers, \`--line-strong\` for secondary buttons, \`--line-input\` for inputs. No shadows.

### 3.5 Icons
- **Lucide** icons, outline, stroke **1.75** (2 for 12px icons), round caps and joins, \`currentColor\`. Default size 16px; 20px in the rail; 12px inside small buttons, badges and chevrons; 14px in uppercase labels.
- \`Icons.tsx\` already holds hand-drawn SVGs with matching names (\`IconPlus\`, \`IconFilm\`, \`IconSliders\`, \`IconMoon\`, \`IconSun\`, \`IconCheck\`, \`IconAlert\`, \`IconChevron\`, \`IconX\`, \`IconChannels\`, \`IconPulse\`, …). Either redraw those to the Lucide paths or add \`lucide-react\`. If you add the dependency, keep it local to the web UI. The mockup HTML contains the exact Lucide paths used, so you can copy paths from there.
- Icons are decorative (\`aria-hidden\`); icon-only buttons keep their existing \`aria-label\`/\`title\`.

---

## 4. Components

Values below come from \`mockups/styles.css\`. Where a component exists in the app under another class name, restyle that class; keep the class name so TSX stays untouched where possible.

### 4.1 App shell, rail and top bar
- **Rail** (\`Rail.tsx\`, \`.rail\`): 64px wide, background \`--bg\`, right border 1px \`--line\`, 16px vertical padding, 8px gap. Top to bottom: logo tile "A" 32×32, radius 6, \`--accent\` fill with \`--on-accent\` letter (on Home it gets a 2px accent outline, offset 3px); quick-panel toggle 32×24 with \`--line-strong\` border and a chevron (turns accent with \`--accent-bg\` fill when open); 24×1 separator; **New video** (+) and **Studio** (film); spacer; **Channels** (rss) and **App health** (activity); the day/night button; **Settings** (sliders).
- Rail items: 40×40, radius 6, icon 20px, colour \`--muted\`. Hover: \`--raised\` fill, \`--text\` icon. Active (\`.rail__item--on\` or equivalent): \`--raised\` fill, \`--accent\` icon, plus a 3×16 accent bar on the rail's left edge.
- Day/night button: 20px circle, \`--raised\` fill, 1px \`--line-strong\`, 12px icon in \`--accent\`. **Sun on Daylight, moon on the three dark palettes.** Behaviour in §9.3.
- **Top bar (new element in the mockups):** 48px tall, background \`--bg\`, bottom border 1px \`--line\`, 24px horizontal padding. Left: breadcrumb "AVG Studio › <screen>" at 12px, \`--muted\` with the current screen in \`--text\` weight 500. Right: active-channel chip (rss icon + channel name) and the status pill.
  - Implementation: add a slim header component inside \`.app-shell__main\`, above the content. Move the existing **StatusBar** pill into the right side of this bar (keep all its states, its detail panel, docked/undocked behaviour and aria labels). Keep the 34px top gutter in \`.app-shell__content\` only if the pill still floats; if the pill lives in the bar, remove the gutter so content starts 24px below the bar as in the mockups.
  - The channel chip shows the active channel's label from \`GET /api/channels\` (\`active_channel_id\`). If you can't get it without new API calls, leave the chip out.
  - Screen names for the breadcrumb: Your videos, New video, Studio, Channels, App health, Settings.
- **Status pill** (mockup \`.pill\`): 28px tall, radius 6, \`--panel\` fill, 1px \`--line-strong\`, 12px text; busy state: border \`--accent-line\`, accent dot, label in \`--text\`, percentage in \`--accent\` 600, chevron. Its detail popover (\`.pilldetail\` in \`07-quick-panel\`: 320px wide, \`--panel\`, \`--line-strong\`, radius 10, progress bar) keeps the current content.
- **Transport** (bottom bar, shown while a render is active): keep it. Restyle: \`--panel\` background, top border \`--line\`, no shadows, progress fill \`--accent\`, buttons per §4.3.

### 4.2 Page header
Kicker (11px uppercase, e.g. "Library", "New video", "Project", "Manage", "Diagnostics", "Configure") above \`h1\` 24/32 600. Actions on the right, aligned to the bottom of the title block, 8px gaps. 24px below the header.

### 4.3 Buttons
| Variant | Default | Hover | Notes |
|---|---|---|---|
| Secondary (\`.btn\`) | height 32, padding 0 12, radius 6, \`--raised\` fill, 1px \`--line-strong\`, \`--text\`, 13/500, icon 16 + 8px gap | \`--hover\` fill | Default button style |
| Primary (\`.btn--primary\`) | \`--accent\` fill, no border, \`--on-accent\` text, 600 | \`--accent-hover\` | **One primary per view** (New video, Start, Run again / Start render, Save changes, Create channel, Re-run everything) |
| Ghost (\`.btn--ghost\`) | transparent, no border, \`--muted\` | \`--raised\` fill, \`--text\` | Cancel, Export, Open |
| Danger | secondary or ghost with \`--failed\` text/icon | as base | Delete, destructive confirms |
| Small (\`.btn--sm\`) | height 28, padding 0 8, 12px | | card actions |
| Icon button | 32×32 (28 small) | | |

States for all buttons: **focus-visible** 2px \`--accent\` outline, offset 2px; **active/pressed** may darken slightly (no movement needed); **disabled** opacity .5, \`cursor: not-allowed\`, no hover change; **toggled on** (\`.btn--on\`, e.g. Archived/Select active) \`--accent-bg\` fill, \`--accent-line\` border, \`--accent\` text. Transitions: background 150ms × \`--motion-scale\`.

### 4.4 Inputs, selects, textarea
- Text input / search (\`.input\`): height 32, padding 0 12, radius 6, 1px \`--line-input\`, \`--inset\` fill, 13px, placeholder \`--muted\`, leading icon \`--muted\`.
- Select (\`Select.tsx\`, \`.sel\` / mockup \`.select\`): same box as input, value left, chevron-down \`--muted\` right. Dropdown menu: \`--panel\`, 1px \`--line-strong\`, radius 6, no shadow (use the border); highlighted option \`--raised\`; selected option shows a check in \`--accent\`.
- Topic textarea (Create): 1px \`--line-input\`, \`--inset\`, radius 6, padding 12×16, **16/24** text. Focus: border \`--accent\` + 3px halo \`--accent-glow\`.
- Focus for inputs/selects: 2px \`--accent\` outline, offset 2px (or the textarea treatment above).
- Labels above fields: 12/16 500 \`--muted\`, 8px below. Help text 12/16 \`--muted\`.

### 4.5 Toggles, segmented controls, checkboxes
- **Toggle** (\`.switch\`): 32×20 track, radius 10. Off: \`--raised\` track, 1px \`--line-input\`, 14px knob \`--muted\`. On: \`--accent\` track, knob \`--on-accent\`. Keep \`role="switch"\` and \`aria-checked\`. (Today the on state is sage; it becomes accent.)
- **Scope control in Settings** (Channel · <name> / Global): the mockup shows a segmented control (\`.seg\`): \`--inset\` fill, 1px \`--line-strong\`, 2px padding, selected segment \`--raised\` with inset 1px \`--line-strong\` ring and \`--text\`. The app implements this as a switch between two labels (\`.settings__scope-toggle\`). Keep its behaviour and aria; restyle either as the segmented control (preferred, matches the mockup) or as a toggle in the new style.
- **Checkbox** (Live List): 16×16, radius 4, 1px \`--line-input\`, \`--inset\`; checked \`--accent\` fill with 12px check in \`--on-accent\`.
- **Star** (favourite): unticked \`--faint\` outline; ticked \`--accent\` filled.

### 4.6 Tags, badges, chips
- **Badge** (status): height 20, padding 0 8, radius 6, 11/600. Neutral: \`--tint\` / \`--muted\`. Done: \`--done-bg\` / \`--done\`. Failed: \`--failed-bg\` / \`--failed\`. Running / accent: \`--accent-bg\` / \`--accent\` with a 6px accent dot. Warning / needs review: \`--warn-bg\` / \`--warn\`. Optional leading 12px icon.
- **Chip** (metadata: "9:16", "1080p", "2 takes"): height 24, padding 0 8, radius 6, 1px \`--line\`, 12px \`--muted\`, bold parts \`--text\` 500. Selected filter chip: \`--accent-bg\`, \`--accent-line\`, \`--accent\`.
- **Thumbnail tag** (aspect, duration on footage): height 20, radius 4, \`rgba(14,15,17,.78)\`, 11/600 \`--on-media\`. Always dark.
- **Count chip**: 11px \`--muted\` on \`--tint\`, radius 4, padding 0 6.

### 4.7 Cards and sections
- Card: \`--panel\`, 1px \`--line\`, radius 10, no shadow. Card header row 48px, padding 0 16, bottom border \`--line\`: title 14/600, optional subtitle 12 \`--muted\`, optional action on the right.
- Section divider (\`.sect\`): uppercase label + hairline running to the right edge + optional count on the far right. The "Rendering now" label is \`--accent\` with an accent dot.
- Selected / active card (active channel, selected project in select mode): border \`--accent-line\` (or \`--accent\`), never a shadow.

### 4.8 Lists and tables
- Rows separated by 1px \`--line\`, no zebra striping. Row hover \`--raised\` only where the row is clickable.
- Table header: 28px, 11px uppercase \`--muted\`, background \`--tint-faint\`.
- App health dependency table: columns icon 20 · component 140 · version 72 · optional flag 112 · detail; row height 32; detail right-aligned 12px \`--muted\`, \`--failed\` when failing.
- Settings rows: grid \`1fr · 240px control · 128px action\`, 24px gaps, 16px padding.

### 4.9 Phase stepper (Studio)
- Left card "Pipeline phases" with "n of 8 done" on the right. Rows 40px, radius 6, 13/500, 12px gap to a 16px status icon; sub-label (12px \`--muted\`) next to the name for Script ("Draft · Segmentation") and Render ("Base · Composite"); duration right-aligned 12px \`--muted\`.
- Done: check-circle in \`--done\`. Running: spinner ring (16px, 2px, \`--accent-dim\` ring with \`--accent\` top), duration in \`--accent\` 600. Failed: \`--failed\` icon. Pending: neutral ring \`--faint\`. Partial: keep the app's existing "partial" state, drawn in \`--warn\`.
- Selected/current phase row: \`--raised\` fill + inset 1px \`--accent-line\` ring.
- Keep the connected spine/sub-phase behaviour (\`.phase-rail__thread\`, \`.subphase\`) — restyle lines to \`--line-strong\`, done segments \`--done\`.

### 4.10 Progress
- Bar: 4px tall, radius 2, track \`--tint-2\`, fill \`--accent\`.
- Eight-segment phase bar (\`.phases\`): done segments \`--done\` at .55 opacity, running \`--accent\`, todo \`--tint-2\`, 2px gaps.
- Video scrubber (on footage): track \`rgba(255,255,255,.2)\`, fill \`--accent-media\`, 12px knob \`--on-media\`.

### 4.11 Tabs
Underline tabs (\`.tabs\`): 32px tall, 13/500 \`--muted\`; active \`--text\` with a 2px \`--accent\` underline inset 8px from each side. Count chips next to labels. Used in Settings categories and Quick panel tabs. (Settings currently uses pill tabs, \`.tabchip\`; change them to underline tabs.)

### 4.12 Popovers, quick panel, slide-overs
- Popover / detail panel: \`--panel\`, 1px \`--line-strong\`, radius 10, no shadow.
- **Quick panel** (\`QuickPanel.tsx\`): mockup shows it 456px wide, 8px from the rail, 8px below the top bar, \`--panel\`, \`--line-strong\`, radius 10; header 48px with title 14/600 and close icon button; tabs row 40px; body padding 16. Keep drag-to-move, corner resize, Escape to close, the saved position/size and the open state in localStorage. The mockup dims the page behind it with \`--scrim\`; the real panel is non-modal and floats over content, so **do not add a scrim** — keep the current non-modal behaviour.
- New-take slide-over (\`NewTakePanel.tsx\`): same surface treatment (\`--panel\`, \`--line-strong\`, radius 10, no shadow).
- Save bar (Settings): bottom bar 56px, \`--panel\`, top border \`--line-strong\`, status dot + text left, Discard (secondary) + Save changes (primary) right.

### 4.13 Palette swatch card (new, Settings → Appearance)
See \`06-settings.png\`. Four cards in a row, 16px gap, 16px padding inside the Appearance card.
- Card: padding 12, radius 10, 1px \`--line-strong\`, \`--inset\` fill, pointer cursor; column gap 8.
- Mini preview (104px tall): a tiny rail (logo square in that palette's accent, two bars) + a tiny main area with a title bar, a primary-button block in the accent, three thumbnail cards using \`deepsea\`, \`voyager\`, \`clockwork\` images, and a progress bar at 68% in the accent. **The preview uses the previewed palette's own colours**, not the current palette's. Build it with CSS and three small thumbnails; it does not need the mockup images specifically — any three existing project thumbnails or neutral placeholders work, but keep it static (no network beyond local assets).
- Name row: radio circle 16px (1.5px \`--line-input\`; selected: \`--accent\` ring with 4px accent dot), name 14/600, optional badge ("Default" accent badge on Mono Noir, "Light" neutral badge on Daylight), and on the selected card "✓ Selected" in 11/600 \`--accent\`.
- Description 12/18 \`--muted\`; five swatches 28×20 radius 4 (bg, panel, accent, done, failed) with 1px \`--line-strong\`.
- Hover: border \`--line-input\`. Selected: border \`--accent\` + 1px \`--accent\` ring, \`--raised\` fill.
- Semantics: \`role="radiogroup"\` labelled "Colour palette", each card \`role="radio"\` with \`aria-checked\`; arrow keys move and select, Tab enters/leaves the group; focus-visible ring on the card.

---

## 5. Page by page

Mockup → real files. Class names listed are the ones to restyle.

### 5.1 Home — \`mockups/01-home.png\` → \`web/src/Home.tsx\`, \`Overview.tsx\`, \`ProjectCard.tsx\`
Classes: \`.home\`, \`.home__header\`, \`.home__kicker\`, \`.home__title\`, \`.home__search\`, \`.overview\`, \`.ovcard*\`, \`.hero*\`, \`.job-stack\`, \`.job-row*\`, \`.project-grid\`, \`.project-card*\`, \`.pill*\`, \`.select-bar\`, \`.select-dot*\`.
- Header: kicker "Library", title "Your videos"; right: **Archived (n)** (only when there are archived projects, as today), **Select**, search "Search topics", **New video** (primary).
- Overview row: four equal cards, 120px tall, 16px padding. Label row (14px icon + uppercase label) with a link on the right ("Models & cost →", "Diagnostics →", "Manage →"). Value 24/600 (channel name 16/600). Note 12 \`--muted\`. Keep the existing links and their targets. Components status shows the real state (badge "All present" in done colours, or the real warning/failure state in \`--warn\`/\`--failed\`).
- "Rendering now": the running job as a wide card, 216px tall: 112×184 thumbnail on the left with aspect tag; title 18/600 with status badge right; meta chips; big 40px accent percentage + step message; 4px progress bar; footer with elapsed / left / phase, and **Open studio** (secondary) + **Cancel** (ghost). Queued jobs keep their queued styling, neutral.
  - The app shows running/queued jobs in \`.job-stack\` / \`.job-row\` and a hero. Use the mockup's live card for the leading running job; additional running or queued jobs stack below it in the same card style, more compact (keep all of them visible and clickable as today).
- "Everything else": grid of project cards, **3 columns** at 1440 wide (keep the grid responsive as today). Card: thumbnail 164px tall on top (aspect tag top-left, duration tag bottom-right when known), body padding 12/16/16: title 14/600 + status badge, meta line 12 \`--muted\` ("9:16 · 1080p · 3 takes · 12 Dec"), actions row: **Open** + **Export** for done, **Resume** + **Open** for failed/incomplete. Keep the whole-card click behaviour, the hover actions, bulk-select dots and the archived view.
- Status badges: Done (\`--done\`), Failed · <phase> (\`--failed\`), Rendering/Queued as today, Incomplete neutral.
- Project card actions that the app overlays on hover may stay as hover overlays if that is simpler, as long as they look like the mockup buttons.

### 5.2 Create — \`mockups/02-create.png\` → \`web/src/Create.tsx\`, \`Select.tsx\`
Classes: \`.create\`, \`.create__header\`, \`.create__topic\`, \`.create__chips\`, \`.create-chip*\`, \`.create__note\`, \`.create__actions\`, \`.create__error\`, \`.create__empty\`.
- Kicker "New video", title "What's it about?".
- Mockup layout: a form card (padding 24) with the topic textarea, helper line + character count, a 2×2 grid of labelled fields (Channel, Format, Length, Tone), the "Research topic" row in an inset box with the toggle on the right, and a footer with **Start →** (primary), **Cancel** (ghost) and the note "Changes here apply to this video only — the channel itself is unchanged." Right column (360px): "Run summary", "Pipeline" (8 phases) and "Start from a recent topic".
- **Keep the real controls.** Today the Channel is a read-only chip and Format/Length/Tone are \`Select\`s inside \`.create-chip\`. Lay them out as the labelled grid in the mockup, but do not turn the channel chip into a channel picker.
- **Right column:** "Run summary" estimates, per-phase estimates and recent topics are **not provided by the app**. Do not invent numbers and do not add API calls. Build the right column only from data the app already has on this screen; otherwise keep Create as a single form column (max-width ≈ 960px, left aligned with the page padding) styled like the mockup's form card. "Draft saves automatically" — only show it if drafts are actually saved.
- **Cancel**: the app has no Cancel on Create. Do not add one unless it simply navigates back to Home; leaving it out is fine.
- Start keeps its disabled state when the topic is empty and its "Starting…" label. Keep the "no active channel" empty state, restyled.

### 5.3 Studio — \`mockups/03-studio.png\` → \`web/src/Studio.tsx\`, \`TakeStrip.tsx\`, \`NewTakePanel.tsx\`, \`PreviewPanel.tsx\`, \`PreviewTab.tsx\`, \`Player.tsx\`, \`VoicePlayer.tsx\`, \`phases.ts\`
Classes: \`.studio*\`, \`.phase-rail*\`, \`.phase-row*\`, \`.subphase*\`, \`.artifact-*\`, \`.shots\`, \`.shot\`, \`.player\`, \`.media-player*\`, \`.take-strip*\`, \`.take-chip*\`.
- Header: back button (icon button, arrow-left) + kicker "Project" + title 24/600; right: chips (aspect · resolution, size, estimated cost) and the primary action (**Run again** / **Start render** / **Cancel**, whatever the current state shows).
- Take strip: chips 32px, radius 6, 1px \`--line\`, \`--muted\`; current take \`--raised\` + \`--line-strong\` + \`--text\`, with small badges ("Done", "Current"). "+ New take" dashed/ghost. Keep rename, delete and confirmations.
- Body grid: left column 320px (phase list card + cost card), right column the selected phase's artifact panel.
- Phase list: §4.9, with the real phase names from \`phases.ts\`.
- Cost card: "Cost · Take n", rows text models / images / voice / estimated total from the existing cost data (\`costs.ts\`).
- Artifact panel: header with phase name + status badge and **Log** toggle on the right. Render view as in the mockup: vertical preview frame on the left (230×408 for 9:16; keep 16:9 correct), step label, 40px percentage, progress bar, sub-steps list (Base video, Overlays & captions), then Aspect / Output / Est. size, then actions (Cancel render, Export to CapCut, Open folder — whichever exist for the state). Scenes strip below: thumbnails with index and timecode, "+ n more" tile, selected scene with 2px accent ring.
- Other phases (Brief, Script, Director I/II, Visuals, Voice & audio, Screen Text) keep their current content and states (idle, running, done, failed, partial), restyled with the same panel, list and badge styles. Failed state: sentence, raw detail, actions; failure in \`--failed\`.
- Captions drawn on the video preview keep their current look, in \`--on-media\`; highlighted words in \`--accent-media\`.
- Log viewer: \`--font-mono\`, \`--inset\` background.

### 5.4 Channels — \`mockups/04-channels.png\` → \`web/src/Channels.tsx\`
Classes: \`.channels*\`, \`.channel-grid\`, \`.channel-card*\`, \`.channel-form\`, \`.field-input\`.
- Kicker "Manage", title "Channels", description line; **New channel** (primary) top-right. The new-channel form appears as an inline row card (name, note, Cancel ghost, **Create channel** primary) as it does today.
- Channel cards grid, 3 columns: name 16/600 + "Active" done badge; note 12 \`--muted\` ("No note." fallback); chips for format/length/personality if available from the channel's settings; "n settings pinned" from the channel's own settings; footer with top border: **Set active** (only for non-active), **Rename**, **Delete** (danger ghost). Active card border \`--accent-line\`.
- **Thumbnail mosaic:** the mockup shows three images per channel. \`ChannelDoc\` has no images and projects carry no channel id, so there is no data for it. **Leave the mosaic out** (don't add backend endpoints). Keep delete confirmation as today.

### 5.5 App health — \`mockups/05-app-health.png\` → \`web/src/AppHealth.tsx\`, \`HealthPanel.tsx\`, \`ErrorLog.tsx\`, \`ModelCacheCard.tsx\`
Classes: \`.settings__header\`, \`.health-stages\`, \`.health-stage*\`, \`.health-check*\`, \`recent errors\` classes, model cache card.
- Kicker "Diagnostics", title "App health"; right: summary badge (e.g. "1 stage fails · 1 needs review", in failed/warn colours; "All clear" in done colours), **Deep check** (secondary), **Re-run everything** (primary).
- Left column: three stage cards (Dependency check, App warmup, Safeguards; plus Deep check when run), each with a numbered tile 24×24 radius 6 (neutral; failed \`--failed-bg\`/\`--failed\`, passed \`--done-bg\`/\`--done\`, needs review \`--warn-bg\`/\`--warn\`), title + detail, status badge and chevron. Keep expand/collapse (\`aria-expanded\`) and the rule that passing stages start collapsed. Failed stage card border \`--failed-line\`. Dependency table per §4.8.
- Right column (360px): keep whatever the app shows there today (e.g. recent errors, model cache), styled as cards with rows. The mockup's "Test providers" card with latencies is **illustrative**; if the app has no provider test with timings, don't add one. Recent errors rows: status badge, message, source · date.
- Status colours: pass \`--done\`, fail \`--failed\`, warning/needs review/optional-missing \`--warn\`.

### 5.6 Settings — \`mockups/06-settings.png\` → \`web/src/Settings.tsx\`, \`SettingsGroup.tsx\`, \`FieldRow.tsx\`, \`ModelsPanel.tsx\`, \`ModelsFieldGroups.tsx\`, \`ModelPicker.tsx\`, \`Slider.tsx\`, \`Select.tsx\`
Classes: \`.settings*\`, \`.tabstrip\`, \`.tabchip\`, \`.settings-group\`, \`.field-row*\`, \`.field-select\`, \`.field-input--num\`, \`.switch*\`, \`.secret-field\`, \`.slider*\`, \`.models-panel\`, \`.spend-card*\`, \`.preview-*\`.
- Kicker "Configure", title "Settings"; scope control top-right (§4.5). Search "Search settings…" 320px + result/pinned count on the right. Category tabs as underline tabs: Creative, Models, Images, Voice, Captions, Render, Paths (keep the real categories and scrollspy).
- Group card: header with group title + "Applies to videos made in this channel" subtitle and **Port to global** ghost button.
- Setting rows per §4.8: title 13/600 + small chips (channel tag, "Edited" accent badge when dirty) ; description 12 \`--muted\`; state line "Pinned to <channel>" (with accent dot) or "Inherited from the app-wide defaults"; control (toggle, select, input, slider, secret field); action **Reset** (ghost) or **Take ownership** (secondary). Keep every field type and behaviour, including blocked/disabled fields and the dirty state.
- **Appearance card (new):** placed after the settings groups, at the bottom of the Settings page, always visible regardless of category tab and search (or shown under the Paths/"app" category — bottom of page is preferred, matching the mockup). Header: "Appearance", subtitle "App-wide · applies to every channel", right side "Saved on this device". Body: the four swatch cards (§4.13) in the order **Midnight, Orchid Noir, Mono Noir, Daylight**. Applies immediately on click; it is not part of the settings save bar.
- Save bar per §4.12 with the real dirty count ("No unsaved changes" / "n unsaved change(s)").
- Models & cost panel, spend card, components table, sliders, secret fields and Live Preview: restyle with the same tokens (flat, hairlines, 6/10 radii).

### 5.7 Quick panel — \`mockups/07-quick-panel.png\` → \`web/src/QuickPanel.tsx\`, \`LiveList.tsx\`, \`QuickSettingsTab.tsx\`, \`PreviewTab.tsx\`, \`RecentErrorsTab.tsx\`
- Surface per §4.12. Tabs: Live List, Quick Settings, Preview, Recent Errors, In work (keep the real tabs; "In work" stays disabled if it is today).
- Live List: header lines ("App-wide list", "Offered in Settings: n of m"), action buttons (secondary, small), sub-tabs for Text models / Image models / Voices with counts, search + "Ticked only", filter chips (All / Provider / Added by me), rows 48px with checkbox, name + provider, tier chip, star. Footer "Favourites are offered first" + "Esc to close".
- Other tabs: same list/row styling.
- Opened from the rail toggle; keep position memory, drag, resize, Escape.

### 5.8 Screens not in the mockups
- **Welcome / first run** (\`Welcome.tsx\`): apply the tokens and component styles (Inter, flat, 6/10 radii, primary button in accent). Remove blobs. Keep content and flow.
- **Loading and error states**, empty states ("No projects yet.", "Nothing archived.", unknown project): restyle with tokens; \`--muted\` text.
- **Transport** bar and **StatusBar** detail panel: §4.1.

---

## 6. Palette switching

1. **Attribute:** the active palette is \`document.documentElement.dataset.palette\` (\`mono | midnight | orchid | daylight\`). CSS: \`tokens/tokens.css\` defines Mono Noir on \`:root\` and each palette on \`html[data-palette="<id>"]\`. Keep the \`html\` prefix: \`:root\` and \`[data-palette]\` have equal specificity, and without the prefix a palette block that comes before \`:root\` loses (this bug appeared while preparing the mockups).
2. **Storage:** localStorage key **\`avg.palette\`** holds the palette id; **\`avg.palette.lastDark\`** holds the last used dark palette (for the rail button). Unknown or missing values → \`mono\`.
3. **Default:** \`mono\`. Do not follow \`prefers-color-scheme\`.
4. **First paint:** set \`data-palette\` before React renders to avoid a flash, e.g. a tiny inline script in \`web/index.html\` that reads \`avg.palette\` and sets the attribute (Mono Noir is the \`:root\` fallback anyway).
5. **Existing theme plumbing:** \`theme.ts\` owns night/day today (\`data-theme\`, \`avg.theme\`, and the \`theme\` setting in the backend settings document, choices \`night\`/\`day\`). Replace \`useTheme\` with a palette hook (e.g. \`usePalette\`) in the same file, keeping \`applyMotionScale\` as it is. Migration on first run: if \`avg.palette\` is missing and the stored theme is \`day\`, start in \`daylight\`; if it is \`night\`, start in \`mono\`. Keep writing \`data-theme="day"\` when Daylight is active and \`"night"\` otherwise **only if** some CSS still keys off \`data-theme\`; otherwise remove the old \`[data-theme="day"]\` block once its values are replaced. Do not change the backend settings schema; if the app writes \`theme\` back to settings, keep that write mapped (daylight → "day", any dark palette → "night") so nothing breaks.
6. **Settings → Appearance:** clicking a swatch card sets the palette immediately and saves it. Choosing a dark palette also updates \`avg.palette.lastDark\`.
7. **Rail day/night button:** icon shows the **current mode** — moon on dark palettes, sun on Daylight. Clicking it:
   - on a dark palette → switch to **Daylight**;
   - on Daylight → switch back to **the last used dark palette** (\`avg.palette.lastDark\`, default \`mono\`).
   Tooltip/aria-label: "Switch to day" on dark palettes, "Switch to night" on Daylight (as today).
8. Palette changes apply instantly; an optional short colour transition is fine but must respect reduced motion.

---

## 7. Accessibility
- Contrast: \`contrast_results.json\` — 37 checks per palette, **0 failures**. Lowest text ratio: Mono Noir 5.51, Midnight 5.17, Orchid Noir 5.35, Daylight 4.54 (requirement 4.5; UI parts 3.0). Keep the token values as given; don't lighten \`--muted\` or \`--faint\`.
- Status is never colour alone: badges carry text ("Done", "Failed · Visuals"), and icons differ per state.
- **Focus visible** on every interactive element: 2px \`--accent\` outline, offset 2px. Don't remove outlines without a replacement.
- Keyboard: swatch cards behave as a radio group; tabs, selects, toggles and dialogs keep their current keyboard behaviour.
- **Reduced motion:** keep the existing \`prefers-reduced-motion\` blocks and the \`motion_scale\` setting (\`--motion-scale\`, \`data-motion="none"\`). The running-phase spinner may keep spinning slowly only if it already does under reduced motion; otherwise show a static ring.
- Text on footage uses \`--on-media\` / \`--accent-media\`, which stay legible in Daylight.

---

## 8. Known differences between the mockups and the app
1. **Top bar** with breadcrumb and channel chip is new; the status pill moves into it (§4.1).
2. **Create** right column (Run summary, Pipeline estimates, recent topics) has no data source — don't fake it (§5.2).
3. **Channels** thumbnail mosaics and "n videos" per channel have no data source — leave them out (§5.4).
4. **App health** "Test providers" card is illustrative — only restyle what exists (§5.5).
5. **Studio** layout in the mockup shows the Render phase running; other phases and states must keep their existing content.
6. Mockup numbers and names are sample data.
7. Home project cards in the mockup show action buttons in the card body; the app shows some actions on hover. Either is acceptable if the styling matches; don't lose any action.
8. Welcome screens are not mocked; restyle with tokens only.

---

## 9. Suggested order of work (small commits)
1. Tokens: add Inter, replace the token layer with \`tokens/tokens.css\`, map palettes, add the palette hook + storage + first-paint script. App should already look neutral.
2. Base: typography, buttons, inputs, selects, toggles, badges, chips, cards, tabs, focus rings; remove blobs, shadows, sheen, wash.
3. Shell: rail, top bar with status pill, transport.
4. Pages: Home → Create → Studio → Channels → App health → Settings → Quick panel → Welcome/states.
5. Settings → Appearance palette picker + rail day/night behaviour.
6. Check all four palettes on every screen.

---

## 10. Done checklist (verify with screenshots at 1440×900, and Settings full-page)
- [ ] \`cd web && npm run build\` passes (\`tsc -b && vite build\`), \`npm run lint\` clean; \`python -m pytest tests -q\` still passes.
- [ ] Default launch with empty localStorage shows **Mono Noir**; reload keeps the chosen palette; no flash of another palette.
- [ ] Each screen side by side with its mockup PNG: same layout, spacing, type sizes, radii, borders; no leftover terracotta, Caprasimo, blobs, big radii or drop shadows.
- [ ] Home, Studio, Settings match \`palettes/<id>/\` renders in Midnight, Orchid Noir and Daylight; footage, captions and thumbnail tags stay dark in Daylight.
- [ ] Settings → Appearance shows four swatch cards in order Midnight, Orchid Noir, Mono Noir (Default), Daylight; selection state, keyboard arrows and "Selected" mark work.
- [ ] Rail button shows a moon on dark palettes and a sun on Daylight; toggles Daylight ↔ last dark palette.
- [ ] Warning / needs-review states use \`--warn\`, not the accent; failures use \`--failed\`; done uses \`--done\`.
- [ ] One primary button per view; focus ring visible on Tab for every control.
- [ ] All existing behaviour intact: create/start, render/cancel/resume, takes, archive/restore, bulk select, export, channels create/rename/delete/activate, settings edit/save/discard/ownership/scope/search, health re-run/deep check, quick panel open/drag/resize/tabs, status pill details, transport, Welcome flow.
- [ ] Real data everywhere; no sample values from the mockups.
- [ ] Reduced motion respected.
