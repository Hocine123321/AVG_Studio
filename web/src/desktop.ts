/**
 * The bridge from this page back into the desktop shell that hosts it.
 *
 * Two shells have existed: Electron (`desktop/`, preload exposes
 * `window.avgDesktop`) and the older pywebview window (`avg/shell.py`,
 * `window.pywebview.api`). Both are optional - the dev server and a plain
 * browser tab have neither - so every caller treats the result as nullable.
 * Nothing else in `web/` should read either global directly.
 */
declare global {
  interface Window {
    avgDesktop?: { pickFolder?: () => Promise<string | null> };
    pywebview?: { api?: { browse_folder?: () => Promise<string | null> } };
  }
}

/** A native "choose a folder" dialog, or `null` when this page is not hosted by a shell that has one. */
export function folderPicker(): (() => Promise<string | null>) | null {
  if (typeof window === "undefined") return null;
  return window.avgDesktop?.pickFolder ?? window.pywebview?.api?.browse_folder ?? null;
}
