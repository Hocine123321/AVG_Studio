import { useCallback, useEffect, useRef, useState } from "react";
import { getSettingsValues, saveSettingsValues } from "./api";

/**
 * Colour palettes (design handoff 2026-12-13, SPEC.md §6). Replaces the old
 * night/day `useTheme`: the palette is `data-palette` on `<html>`
 * (mono | midnight | orchid | daylight), persisted in localStorage
 * `avg.palette`, with `avg.palette.lastDark` remembering the last dark
 * palette for the rail's day/night button. Mono Noir is the default and is
 * deliberately NOT derived from `prefers-color-scheme` — the same judgement
 * the old night default made: the surround is about judging footage, not
 * about the OS preference.
 *
 * Migration: an install that only has the legacy `avg.theme` ("day"/"night")
 * starts in Daylight / Mono Noir respectively. The backend settings schema
 * still only offers `theme` choices night/day, so the write-back maps
 * Daylight → "day" and every dark palette → "night"; the schema itself is
 * unchanged (SPEC §6.5).
 */

export type Palette = "mono" | "midnight" | "orchid" | "daylight";
/** Legacy night/day vocabulary, kept only as a compatibility shim. */
export type Theme = "night" | "day";

export const PALETTE_ORDER: Palette[] = ["midnight", "orchid", "mono", "daylight"];
export const DEFAULT_PALETTE: Palette = "mono";

const KEY = "avg.palette";
const LAST_DARK_KEY = "avg.palette.lastDark";
const LEGACY_KEY = "avg.theme";

export function isPalette(value: unknown): value is Palette {
  return value === "mono" || value === "midnight" || value === "orchid" || value === "daylight";
}

export function isDaylight(p: Palette): boolean {
  return p === "daylight";
}

function storedPalette(): Palette | null {
  try {
    const p = localStorage.getItem(KEY);
    if (isPalette(p)) return p;
    // First run after the redesign: carry the old night/day choice over.
    const legacy = localStorage.getItem(LEGACY_KEY);
    if (legacy === "day") return "daylight";
    if (legacy === "night") return "mono";
  } catch {
    /* storage unavailable: the default stands */
  }
  return null;
}

function storedLastDark(): Palette {
  try {
    const p = localStorage.getItem(LAST_DARK_KEY);
    if (isPalette(p) && p !== "daylight") return p;
  } catch {
    /* storage unavailable */
  }
  return "mono";
}

/** Writes `data-palette` (and the legacy `data-theme` mirror) onto `<html>`. */
export function applyPalette(p: Palette): void {
  document.documentElement.dataset.palette = p;
  document.documentElement.dataset.theme = p === "daylight" ? "day" : "night";
}

/**
 * Applies a `motion_scale` setting value to the document: the numeric
 * `--motion-scale` custom property every duration in `tokens.css` multiplies
 * by, and a `data-motion` attribute for the handful of rules that cannot be
 * expressed as a duration at all - `motion_scale: "none"` mapping to `0`
 * turns a division like `1.3s / max(var(--motion-scale), 0.01)` into a
 * 130 second animation rather than no animation, which for a fill that
 * starts translated outside its own clipped track means the user who asked
 * for the least motion sees nothing move into place at all. `data-motion`
 * lets a rule opt out of the arithmetic entirely and just freeze in its
 * resting position.
 *
 * Shared by `usePalette` (the boot-time application, covering every screen
 * from launch) and `Settings.tsx` (the live-preview write while the user is
 * on that screen) so the mapping is defined once.
 */
export function applyMotionScale(rawScale: unknown): void {
  const scale = String(rawScale ?? "full");
  const numeric = scale === "none" ? "0" : scale === "reduced" ? "0.5" : "1";
  document.documentElement.style.setProperty("--motion-scale", numeric);
  if (scale === "none") {
    document.documentElement.setAttribute("data-motion", "none");
  } else {
    document.documentElement.removeAttribute("data-motion");
  }
}

export interface PaletteState {
  palette: Palette;
  setPalette: (p: Palette) => void;
  /** Rail day/night button: dark → Daylight, Daylight → last dark palette. */
  toggleDayNight: () => void;
  isDaylight: boolean;
}

const PALETTE_EVENT = "avg:palette-changed";

/** Broadcasts a palette choice to every other `usePalette` instance (the
 * Settings Appearance card mounts its own, beside App's, and the two must
 * not diverge - the rail icon reads App's state, the picker reads its
 * own). Same-module instances only; the document attribute + localStorage
 * writes in the effect below remain the cross-reload truth. */
function broadcastPalette(p: Palette): void {
  window.dispatchEvent(new CustomEvent<Palette>(PALETTE_EVENT, { detail: p }));
}

export function usePalette(): PaletteState {
  const [palette, setPaletteState] = useState<Palette>(() => storedPalette() ?? DEFAULT_PALETTE);
  const lastDark = useRef<Palette>(storedLastDark());
  // Suppresses the write-back for the one state change that came FROM the
  // settings document, so loading never turns straight into a save.
  const hydrating = useRef(true);

  // Keep sibling instances in step (see broadcastPalette). The listener
  // only sets state - the effect below re-applies the same values, which
  // is idempotent, and does not re-broadcast, so there is no loop.
  useEffect(() => {
    const onChange = (e: Event) => {
      const next = (e as CustomEvent<Palette>).detail;
      if (isPalette(next)) setPaletteState(next);
    };
    window.addEventListener(PALETTE_EVENT, onChange);
    return () => window.removeEventListener(PALETTE_EVENT, onChange);
  }, []);

  useEffect(() => {
    getSettingsValues()
      .then((values) => {
        // Only adopt the settings document's night/day when the user has
        // not already chosen a palette in localStorage (an Appearance
        // click during the fetch must win over the stale document value).
        let hasStored = false;
        try {
          hasStored = isPalette(localStorage.getItem(KEY));
        } catch {
          hasStored = false;
        }
        if (!hasStored) {
          const stored = values.app.theme;
          if (stored === "day") setPaletteState("daylight");
          else if (stored === "night") setPaletteState("mono");
        }
        // `motion_scale` rides the same boot-time fetch as the palette, for
        // the same reason it rode the theme fetch: Settings' own effect only
        // applies it once the user opens that screen, which left every other
        // screen running at full motion from launch. Settings' effect stays
        // too, as the live-preview writer while the user is on that screen.
        applyMotionScale(values.app.motion_scale);
      })
      .catch(() => {
        /* Offline, or before onboarding has written a settings file: the
           local value stands. */
      })
      .finally(() => {
        hydrating.current = false;
      });
  }, []);

  useEffect(() => {
    applyPalette(palette);
    try {
      localStorage.setItem(KEY, palette);
      if (palette !== "daylight") {
        lastDark.current = palette;
        localStorage.setItem(LAST_DARK_KEY, palette);
      }
    } catch {
      /* storage unavailable: the in-session choice still stands */
    }
    if (hydrating.current) return;
    // Fire and forget: a failed save costs the preference at next launch,
    // never the palette the user just picked in this session. The backend
    // schema still speaks night/day, hence the mapping (SPEC §6.5).
    saveSettingsValues({ theme: palette === "daylight" ? "day" : "night" }).catch(() => {});
  }, [palette]);

  const setPalette = useCallback((p: Palette) => {
    setPaletteState(p);
    broadcastPalette(p);
  }, []);
  const toggleDayNight = useCallback(() => {
    setPaletteState((cur) => {
      const next = cur === "daylight" ? lastDark.current : "daylight";
      broadcastPalette(next);
      return next;
    });
  }, []);

  return { palette, setPalette, toggleDayNight, isDaylight: palette === "daylight" };
}

/**
 * Compatibility shim over `usePalette` for any caller still speaking
 * night/day: "day" is Daylight, "night" is Mono Noir. Prefer `usePalette`.
 */
export function useTheme(): { theme: Theme; setTheme: (t: Theme) => void; toggle: () => void } {
  const { palette, setPalette, toggleDayNight } = usePalette();
  return {
    theme: palette === "daylight" ? "day" : "night",
    setTheme: (t) => setPalette(t === "day" ? "daylight" : "mono"),
    toggle: toggleDayNight,
  };
}
