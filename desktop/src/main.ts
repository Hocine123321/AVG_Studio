/**
 * AVG Studio desktop shell: a window, a Python server, nothing else.
 *
 * Boots splash-first with the server behind it (as the old pywebview shell did) so the
 * window never sits blank while Python imports. All app logic stays in the
 * server and the web UI; this file must stay thin.
 */
import { app, BrowserWindow, dialog, ipcMain, shell } from "electron";
import * as path from "node:path";
import { PythonServer } from "./server";

const SPLASH_CANVAS = "#1c1a16"; // keep in step with --canvas in web/src/tokens.css
const repoRoot = path.resolve(__dirname, "..", "..");
const server = new PythonServer(repoRoot, process.resourcesPath, app.isPackaged);

let win: BrowserWindow | null = null;
let origin = "";

function splash(message?: string): string {
  const sub = message ? message.replace(/[<>&]/g, "") : "Starting up…";
  const html = `<!doctype html><meta charset="utf-8"><title>AVG Studio</title>
<style>html,body{height:100%;margin:0}body{background:${SPLASH_CANVAS};color:#f2ebdd;display:grid;place-items:center;font-family:system-ui,sans-serif}
.n{font-size:30px;animation:p 2.2s ease-in-out infinite}.s{margin-top:10px;font-size:13px;opacity:.55;text-align:center;white-space:pre-wrap;max-width:560px}
@keyframes p{50%{opacity:.55}}@media(prefers-reduced-motion:reduce){.n{animation:none}}</style>
<body><div><div class="n">AVG Studio</div><div class="s">${sub}</div></div></body>`;
  return "data:text/html;charset=utf-8," + encodeURIComponent(html);
}

async function boot(): Promise<void> {
  win = new BrowserWindow({
    width: 1280,
    height: 820,
    backgroundColor: SPLASH_CANVAS,
    title: "AVG Studio",
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
    },
  });
  win.setMenuBarVisibility(false);

  // The UI may only ever show our own server; anything else opens in the OS browser.
  win.webContents.on("will-navigate", (event, url) => {
    if (!url.startsWith("data:") && !url.startsWith(origin)) {
      event.preventDefault();
      if (/^https?:/.test(url)) void shell.openExternal(url);
    }
  });
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:/.test(url)) void shell.openExternal(url);
    return { action: "deny" };
  });

  await win.loadURL(splash());
  try {
    const { port, token } = await server.start();
    origin = `http://127.0.0.1:${port}`;
    await win.loadURL(`${origin}/?token=${token}`);
  } catch (err) {
    await win?.loadURL(splash(`Could not start: ${err instanceof Error ? err.message : String(err)}`));
  }
}

ipcMain.handle("avg:pick-folder", async (): Promise<string | null> => {
  const opts = { properties: ["openDirectory" as const, "createDirectory" as const] };
  const result = win ? await dialog.showOpenDialog(win, opts) : await dialog.showOpenDialog(opts);
  return result.canceled || result.filePaths.length === 0 ? null : result.filePaths[0];
});

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (win) {
      if (win.isMinimized()) win.restore();
      win.focus();
    }
  });
  app.whenReady().then(boot);
  app.on("window-all-closed", () => app.quit());
  app.on("before-quit", () => server.stop());
}
