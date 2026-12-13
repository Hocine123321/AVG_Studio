/**
 * The bridge from this page back into the Electron shell that hosts it
 * (`desktop/`; its preload exposes `window.avgDesktop`).
 *
 * Optional: the browser dev server (`tools/dev_serve.py` + `npm run dev`)
 * and a plain browser tab have no shell, so every caller treats the result
 * as nullable. Nothing else in `web/` should read the global directly.
 */
declare global {
  interface Window {
    avgDesktop?: { pickFolder?: () => Promise<string | null> };
  }
}

/** A native "choose a folder" dialog, or `null` when this page is not hosted by the desktop shell. */
export function folderPicker(): (() => Promise<string | null>) | null {
  if (typeof window === "undefined") return null;
  return window.avgDesktop?.pickFolder ?? null;
}
