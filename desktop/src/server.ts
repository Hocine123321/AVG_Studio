/**
 * Owns the Python server child process.
 *
 * Contract (see avg/server.py): the child prints one `AVG_READY {"port","token"}`
 * line on stdout once it answers requests, or `AVG_ERROR {"message"}` and exits
 * 1. The token travels only over that pipe. Closing the child's stdin is the
 * shutdown signal that works the same on every OS.
 */
import { ChildProcess, spawn } from "node:child_process";
import * as fs from "node:fs";
import * as path from "node:path";
import { createInterface } from "node:readline";

export interface ServerInfo {
  port: number;
  token: string;
}

const READY = "AVG_READY ";
const FAILED = "AVG_ERROR ";
const START_TIMEOUT_MS = 30_000;

/** Where the server binary/interpreter lives: packaged resources, else the dev venv. */
function command(repoRoot: string, resourcesPath: string, packaged: boolean): { cmd: string; args: string[] } {
  if (packaged) {
    const exe = process.platform === "win32" ? "avg-server.exe" : "avg-server";
    return { cmd: path.join(resourcesPath, "avg-server", exe), args: [] };
  }
  const venvPy =
    process.platform === "win32"
      ? path.join(repoRoot, ".venv", "Scripts", "python.exe")
      : path.join(repoRoot, ".venv-linux", "bin", "python");
  const py = process.env.AVG_PYTHON ?? (fs.existsSync(venvPy) ? venvPy : "python3");
  return { cmd: py, args: ["-m", "avg.server"] };
}

export class PythonServer {
  private child: ChildProcess | null = null;

  constructor(
    private readonly repoRoot: string,
    private readonly resourcesPath: string,
    private readonly packaged: boolean,
  ) {}

  start(): Promise<ServerInfo> {
    const { cmd, args } = command(this.repoRoot, this.resourcesPath, this.packaged);
    const child = spawn(cmd, args, {
      cwd: this.packaged ? undefined : this.repoRoot,
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
    });
    this.child = child;

    return new Promise<ServerInfo>((resolve, reject) => {
      let settled = false;
      let stderrTail = "";
      const fail = (message: string) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        this.stop();
        reject(new Error(message));
      };
      const timer = setTimeout(
        () => fail(`The server did not start within ${START_TIMEOUT_MS / 1000}s.${stderrTail ? `\n${stderrTail}` : ""}`),
        START_TIMEOUT_MS,
      );

      child.on("error", (err) => fail(`Could not launch the server (${cmd}): ${err.message}`));
      child.on("exit", (code) =>
        fail(`The server exited early (code ${code}).${stderrTail ? `\n${stderrTail}` : ""}`),
      );
      child.stderr?.on("data", (chunk: Buffer) => {
        stderrTail = (stderrTail + chunk.toString()).slice(-2000);
      });
      createInterface({ input: child.stdout! }).on("line", (line) => {
        if (line.startsWith(READY)) {
          try {
            const info = JSON.parse(line.slice(READY.length)) as ServerInfo;
            if (settled) return;
            settled = true;
            clearTimeout(timer);
            resolve(info);
          } catch {
            fail("The server sent an unreadable ready message.");
          }
        } else if (line.startsWith(FAILED)) {
          try {
            fail((JSON.parse(line.slice(FAILED.length)) as { message: string }).message);
          } catch {
            fail("The server failed to start.");
          }
        }
      });
    });
  }

  /** Ask politely (close stdin), then insist if it has not gone in 5s. */
  stop(): void {
    const child = this.child;
    this.child = null;
    if (!child || child.exitCode !== null) return;
    child.stdin?.end();
    const force = setTimeout(() => child.kill(), 5000);
    child.once("exit", () => clearTimeout(force));
  }
}
