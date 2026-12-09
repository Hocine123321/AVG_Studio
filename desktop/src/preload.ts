/** The whole surface the web UI gets from the desktop shell. Keep it this small. */
import { contextBridge, ipcRenderer } from "electron";

contextBridge.exposeInMainWorld("avgDesktop", {
  pickFolder: (): Promise<string | null> => ipcRenderer.invoke("avg:pick-folder"),
});
