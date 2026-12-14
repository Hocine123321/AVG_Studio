import { IconChannels, IconChevron, IconFilm, IconMoon, IconPlus, IconPulse, IconSliders, IconSun } from "./Icons";
import type { Palette } from "./theme";

export type RailSection = "home" | "studio" | "create" | "channels" | "settings" | "health";

export interface RailProps {
  /** Which section is showing right now. The amber marker names "where you
   * are" — in Organic Night the accent carries identity as well as
   * liveness, so this no longer competes with the render indicator (that
   * one pulses; this one doesn't). */
  active: RailSection;
  onHome: () => void;
  onCreate: () => void;
  /** Opens the latest opened project - App.tsx's own `openStudio`, which
   * already confirms the id still exists and falls back to Home. This
   * component doesn't make that decision, only triggers it. */
  onStudio: () => void;
  onChannels: () => void;
  onSettings: () => void;
  onHealth: () => void;
  /** Owned by `App.tsx` (not this component) so the same choice also
   * applies to the welcome screens, which render before Rail ever mounts. */
  palette: Palette;
  onToggleDayNight: () => void;
  /** The Quick panel's own open/closed state and toggle, per Slice 18
   * spec §1's recorded safe default: the `<` sits at the sidebar's own
   * outer edge, not as one of the 48px `.rail__item` icons in the main
   * column, since it belongs to a different, cross-cutting concern (a
   * global panel toggle) rather than a section of the app. Owned by
   * `App.tsx`, not here or inside `QuickPanel` itself, so `Rail` can
   * render the button without either component reaching into the
   * other's internals (plan decision, Task 9 Step 4). */
  quickPanelOpen: boolean;
  onToggleQuickPanel: () => void;
}

/**
 * The icon rail — present on every screen (mounted once in `App.tsx`).
 *
 * Two changes from the previous build:
 *   - Real Lucide icons at stroke-width 2.75, replacing the Unicode glyphs
 *     (`▤ ＋ ◇ ⚙`), which rendered at whatever weight the font felt like.
 *   - A theme switch above Settings. It is a real control, not a tweak:
 *     Night is the default, Day is a full citizen, and the choice persists.
 *
 * The create wizard (Slice 4, Task 6) is a real screen now, reachable
 * here — the "+" button is no longer disabled. Settings (Slice 2 Task 4)
 * is likewise a real screen, reachable here.
 */
export default function Rail({
  active,
  onHome,
  onCreate,
  onStudio,
  onChannels,
  onSettings,
  onHealth,
  palette,
  onToggleDayNight,
  quickPanelOpen,
  onToggleQuickPanel,
}: RailProps) {
  // The button shows the CURRENT mode: moon on the three dark palettes,
  // sun on Daylight (SPEC §6.7). Clicking toggles Daylight <-> last dark.
  const daylight = palette === "daylight";

  return (
    <nav className="rail" aria-label="Sections">
      {/* The "A" logo is the app's primary navigation, not decoration
          (Slice 19 Task 13) - a real `<button>`, reachable by Tab and
          activatable by Enter/Space, not a `<div aria-hidden>` a screen
          reader would skip and a keyboard could never reach. The separate
          `IconGrid` rail item this replaces is gone entirely, not hidden -
          two controls doing the same job was the defect. */}
      <button
        type="button"
        className="rail__logo"
        onClick={onHome}
        aria-label="Your videos"
        aria-current={active === "home" ? "page" : undefined}
      >
        A
      </button>

      {/* Rendered right after the logo, at the rail's own outer edge, per
          spec §1's recorded safe default - the logo keeps the corner it
          already occupies, and this sits below it rather than fighting it
          for the same spot. */}
      <button
        type="button"
        className="quickpanel-toggle"
        aria-expanded={quickPanelOpen}
        aria-label={quickPanelOpen ? "Close quick panel" : "Open quick panel"}
        onClick={onToggleQuickPanel}
      >
        <IconChevron />
      </button>

      <span className="rail__sep" aria-hidden="true" />

      <button
        type="button"
        className={`rail__item${active === "create" ? " rail__item--on" : ""}`}
        onClick={onCreate}
        title="New video"
        aria-label="New video"
        aria-current={active === "create" ? "page" : undefined}
      >
        <IconPlus />
      </button>

      <button
        type="button"
        className={`rail__item${active === "studio" ? " rail__item--on" : ""}`}
        onClick={onStudio}
        title="Studio"
        aria-label="Studio — your latest opened video"
        aria-current={active === "studio" ? "page" : undefined}
      >
        <IconFilm />
      </button>

      <span className="rail__spacer" />

      <button
        type="button"
        className={`rail__item${active === "channels" ? " rail__item--on" : ""}`}
        onClick={onChannels}
        title="Channels"
        aria-label="Channels"
        aria-current={active === "channels" ? "page" : undefined}
      >
        <IconChannels />
      </button>

      <button
        type="button"
        className={`rail__item${active === "health" ? " rail__item--on" : ""}`}
        onClick={onHealth}
        title="App health"
        aria-label="App health"
        aria-current={active === "health" ? "page" : undefined}
      >
        <IconPulse />
      </button>

      {/* A compact quick-toggle, not a full 48px rail item: switching theme
          is a preference flip, not navigation, and giving it the same weight
          as Library/Settings overstated it. Half height, same width, so it
          still lines up with the column. */}
      <button
        type="button"
        className="rail__item rail__item--mini"
        onClick={onToggleDayNight}
        title={daylight ? "Switch to night" : "Switch to day"}
        aria-label={daylight ? "Switch to night" : "Switch to day"}
        aria-pressed={daylight}
      >
        {/* A filled accent disc: it reads as a switch rather than as
            another place to navigate to. Moon on dark palettes, sun on
            Daylight — the icon names the mode you are IN (SPEC §6.7). */}
        <span className="rail__toggle-disc">{daylight ? <IconSun size={11} /> : <IconMoon size={11} />}</span>
      </button>

      <button
        type="button"
        className={`rail__item rail__settings${active === "settings" ? " rail__item--on" : ""}`}
        onClick={onSettings}
        title="Settings"
        aria-label="Settings"
        aria-current={active === "settings" ? "page" : undefined}
      >
        <IconSliders />
      </button>
    </nav>
  );
}
