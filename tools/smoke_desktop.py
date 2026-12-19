#!/usr/bin/env python3
"""Smoke-test the BUILT artifacts - what unit tests cannot see.

A frozen Python server and a packaged Electron app fail in ways the source
tree never does (a module PyInstaller missed, a path that only exists
unpackaged). This runs after `tools/build_desktop.py`, on the OS that built:

    python tools/smoke_desktop.py server   # dist/avg-server: handshake, API, health, clean exit
    python tools/smoke_desktop.py app      # release/*-unpacked: window loads our server, no orphan after a hard kill
    python tools/smoke_desktop.py render   # dist/avg-server renders a real project into a valid video (QA-checked)
    python tools/smoke_desktop.py mcp      # dist/avg-server: create an agent, connect, call a tool, revoke it live

Config/library paths are redirected to a temp dir (`XDG_*` win on every OS -
see avg/config/platform_paths.py), so nothing touches the real profile.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIN = sys.platform == "win32"
EXE = ".exe" if WIN else ""
DEBUG_PORT = 9333
TIMINGS: list[str] = []  # surfaced in the CI annotation: a log of a passing run is not readable


def isolated_env() -> dict[str, str]:
    tmp = Path(tempfile.mkdtemp(prefix="avg-smoke-"))
    env = dict(os.environ)
    env.update({
        "XDG_CONFIG_HOME": str(tmp / "cfg"), "XDG_CACHE_HOME": str(tmp / "cache"),
        "XDG_DOCUMENTS_DIR": str(tmp / "docs"), "XDG_VIDEOS_DIR": str(tmp / "vid"),
        "AVG_OUTPUT_ROOT": str(tmp / "out"),
    })
    return env


def get(url: str, headers: dict[str, str] | None = None, timeout: float = 10):
    return urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=timeout)


def fail(msg: str) -> None:
    print(f"SMOKE FAIL: {msg}", flush=True)
    if os.environ.get("GITHUB_ACTIONS"):
        # Annotations are readable through the REST API; step logs are not.
        flat = msg.replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        print(f"::error title=smoke test::{flat}", flush=True)
    raise SystemExit(1)


def _server_pids() -> list[int]:
    """Processes whose *executable* is the packaged avg-server.

    Deliberately not `pgrep -f`: that matches command-line text, so it also
    matches any shell or test runner whose own command line mentions the path.
    """
    pids: list[int] = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                if os.readlink(entry / "exe").endswith("resources/avg-server/avg-server"):
                    pids.append(int(entry.name))
            except OSError:
                pass
    return pids


def server_running() -> bool:
    if WIN:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq avg-server.exe"], check=False, capture_output=True, text=True).stdout
        return "avg-server.exe" in out
    return bool(_server_pids())


def kill_servers() -> None:
    if WIN:
        subprocess.run(["taskkill", "/F", "/IM", "avg-server.exe"], check=False, capture_output=True)
    else:
        for pid in _server_pids():
            os.kill(pid, 9)


def smoke_server() -> None:
    binary = ROOT / "dist" / "avg-server" / f"avg-server{EXE}"
    if not binary.is_file():
        fail(f"{binary} not found - run tools/build_desktop.py first")
    t0 = time.time()
    # If anything hangs, the server dumps every thread's stack to stderr (which
    # we report) well before the per-call timeouts below give up.
    env = {**isolated_env(), "AVG_FAULTHANDLER_SECONDS": "90"}
    # Same launch contract as desktop/src/server.ts: POSIX gets a stdin pipe,
    # Windows gets stdin ignored plus --parent-pid (never a blocking stdin pipe).
    argv = [str(binary), "--parent-pid", str(os.getpid())] if WIN else [str(binary)]
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL if WIN else subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        line = p.stdout.readline().strip()  # type: ignore[union-attr]
        if not line.startswith("AVG_READY "):
            fail(f"no handshake; got {line!r}; stderr: {p.stderr.read()[-800:]}")  # type: ignore[union-attr]
        info = json.loads(line.split(" ", 1)[1])
        # Drain both pipes from here on. A child writing into a full pipe
        # blocks forever (Windows pipes are small), which would look exactly
        # like a hung server; Electron drains them too (desktop/src/server.ts).
        tails: dict[str, list[str]] = {"stdout": [], "stderr": []}

        def _drain(name: str, stream) -> None:
            for text in stream:
                tails[name].append(text.rstrip())
                del tails[name][:-400]

        for name, stream in (("stdout", p.stdout), ("stderr", p.stderr)):
            threading.Thread(target=_drain, args=(name, stream), daemon=True).start()

        def diagnostics() -> str:
            # A faulthandler dump is long, and its interesting part - the
            # frames at the top of the stuck thread - comes first. Show the
            # head of the dump, not the tail.
            err = tails["stderr"]
            start = next((i for i, ln in enumerate(err) if ln.startswith("Timeout")), 0)
            return "\n--- server stderr (from first stack dump) ---\n" + "\n".join(err[start:start + 70]) + \
                   "\n--- server stdout (tail) ---\n" + "\n".join(tails["stdout"][-10:])

        TIMINGS.append(f"ready: {time.time() - t0:.1f}s")
        print(f"ready in {time.time() - t0:.1f}s on port {info['port']}")
        base = f"http://127.0.0.1:{info['port']}"
        auth = {"X-AVG-Token": info["token"]}
        def timed(label: str, url: str, headers: dict[str, str] | None = None, timeout: float = 20):
            t = time.time()
            try:
                resp = get(url, headers, timeout=timeout)
                body = resp.read()
            except OSError as exc:
                fail(f"{label}: {exc} after {time.time() - t:.1f}s (limit {timeout:.0f}s){diagnostics()}")
            TIMINGS.append(f"{label}: {time.time() - t:.1f}s")
            print(f"  {TIMINGS[-1]}")
            return resp, body

        resp, _ = timed("settings schema", f"{base}/api/settings/schema", auth)
        if resp.status != 200:
            fail("authenticated API call failed")
        _, index = timed("web UI index", f"{base}/")
        if b"<div id=\"root\"" not in index:
            fail("web UI index not served (web/dist missing from the bundle?)")
        # Health runs ffmpeg and imports every component: legitimately slower
        # on a cold machine (antivirus scans the 180 MB ffmpeg on first run).
        _, health = timed("health check", f"{base}/api/health", auth, timeout=240)
        bad = [c for c in json.loads(health)["components"] if c["required"] and not c["ok"]]
        if bad:
            fail("required health components failing: " + "; ".join(f"{c['name']}: {c['detail']}" for c in bad))
        if WIN:
            p.terminate()  # no stdin to close; the app test covers the parent-pid watcher
            p.wait(timeout=20)
        else:
            p.stdin.close()  # type: ignore[union-attr]
            if p.wait(timeout=20) != 0:
                fail(f"server exited {p.returncode} after stdin closed")
        print("server OK: handshake, auth, UI, health, clean exit")
    finally:
        if p.poll() is None:
            p.kill()


def unpacked_app() -> list[str]:
    if WIN:
        exe = ROOT / "release" / "win-unpacked" / "AVG Studio.exe"
        cmd = [str(exe)]
    else:
        exe = ROOT / "release" / "linux-unpacked" / "avg-studio"
        cmd = [str(exe), "--no-sandbox", "--disable-gpu"]
    if not exe.is_file():
        fail(f"{exe} not found - run tools/build_desktop.py first")
    return [*cmd, f"--remote-debugging-port={DEBUG_PORT}"]


def _wait_for_window(p: subprocess.Popen) -> str:
    deadline, url = time.time() + 90, ""
    while time.time() < deadline and p.poll() is None:
        try:
            pages = [t for t in json.load(get(f"http://127.0.0.1:{DEBUG_PORT}/json", timeout=2)) if t["type"] == "page"]
            url = pages[0]["url"] if pages else ""
        except OSError:
            url = ""
        if url.startswith("http://127.0.0.1:") and "token=" in url:
            return url
        time.sleep(1)
    fail(f"window never reached the app (last page url: {url!r}, app exited: {p.poll()})")
    return ""


def _hard_kill(p: subprocess.Popen) -> None:
    # A HARD kill, not a polite quit: the contract is that the server follows
    # its parent even when the parent dies without any cleanup.
    if p.poll() is None:
        if WIN:
            # No /T: that would take the child down too and hide a leak.
            subprocess.run(["taskkill", "/F", "/PID", str(p.pid)], check=False, capture_output=True)
        else:
            p.kill()


def smoke_app() -> None:
    env = isolated_env()
    xvfb = None
    if not WIN and not os.environ.get("DISPLAY"):
        # Our own virtual display rather than `xvfb-run`: the process we kill
        # must be Electron itself, not a wrapper standing in front of it.
        if not shutil.which("Xvfb"):
            fail("no DISPLAY and no Xvfb")
        xvfb = subprocess.Popen(["Xvfb", ":97", "-screen", "0", "1280x800x24"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        env["DISPLAY"] = ":97"
        time.sleep(2)
    p = subprocess.Popen(unpacked_app(), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        url = _wait_for_window(p)
        print("window loaded the bundled server:", url.split("?")[0])
        if not server_running():
            fail("page loaded but no avg-server process found")
        _hard_kill(p)
        for _ in range(20):
            if not server_running():
                break
            time.sleep(1)
        else:
            fail("avg-server was orphaned after the app was killed")
        print("app OK: window loads, server cleans up after a hard kill")
    finally:
        _hard_kill(p)
        kill_servers()  # never leave a stray server behind, pass or fail
        if xvfb is not None:
            xvfb.kill()


def smoke_render() -> None:
    """The frozen server renders a real project: the check that matters most.

    The pre-render project (brief, script, images, narration, plans, captions)
    is built here from source with the golden harness's fake network - the one
    thing a frozen binary cannot be given - then the PACKAGED binary renders it
    with the app's real render phase, and the video is inspected with the same
    QA module the app ships.
    """
    binary = ROOT / "dist" / "avg-server" / f"avg-server{EXE}"
    if not binary.is_file():
        fail(f"{binary} not found - run tools/build_desktop.py first")
    sys.path.insert(0, str(ROOT))
    from avg.media.qa import analyze_video
    from tests.e2e import golden

    env = isolated_env()
    # (variety, engine): the fast path, the everyday moviepy hand-off, and
    # moviepy forced - so the bundled moviepy is exercised for certain.
    cases = [("simple", "auto"), ("varied", "auto"), ("varied", "moviepy")]
    projects = {}
    for variety in ("simple", "varied"):
        with golden.fake_network(variety):
            project, events = golden.build_project(Path(env["AVG_OUTPUT_ROOT"]) / f"library-{variety}", through_render=False)
        problems = golden.failures(events)
        if problems:
            fail(f"could not build the {variety} pre-render project: {problems}")
        projects[variety] = project

    for variety, engine in cases:
        project = projects[variety]
        started = time.time()
        done = subprocess.run(
            [str(binary), "--render-project", str(project.folder), "--setting", "fps=12",
             "--setting", f"render_engine={engine}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=600, check=False,
        )
        took = time.time() - started
        label = f"{variety}/{engine}"
        line = next((ln for ln in done.stdout.splitlines() if ln.startswith(("AVG_RENDERED ", "AVG_ERROR "))), "")
        if done.returncode != 0 or not line.startswith("AVG_RENDERED "):
            fail(f"frozen render [{label}] failed (exit {done.returncode}): {line or '(no result line)'}\n"
                 f"--- stderr tail ---\n{done.stderr[-1500:]}")
        output = Path(json.loads(line.split(" ", 1)[1])["output"])
        report = analyze_video(output, expect_aspect=project.aspect_ratio)
        bad = [f for f in report.findings if f.severity == "error"]
        if bad or not (report.facts["has_audio"] and report.facts["has_video"]):
            fail(f"frozen render [{label}] produced a broken video: {[f'{f.code}: {f.message}' for f in report.findings]}")
        TIMINGS.append(f"render {label}: {took:.1f}s -> {report.facts['duration']:.1f}s, "
                       f"{report.facts['width']}x{report.facts['height']}, {report.facts['loudness_lufs']} LUFS")
        print("render OK:", TIMINGS[-1])


def smoke_mcp() -> None:
    """The PACKAGED server's agent endpoint, through a whole agent lifecycle.

    Uses the frozen binary for everything it would do in real life - mint the
    credential with its CLI, serve the endpoint, accept the revocation made by
    a second process - and a real MCP client (from source) as the agent.
    """
    import asyncio  # noqa: PLC0415

    binary = ROOT / "dist" / "avg-server" / f"avg-server{EXE}"
    if not binary.is_file():
        fail(f"{binary} not found - run tools/build_desktop.py first")
    sys.path.insert(0, str(ROOT))
    from mcp import ClientSession  # noqa: PLC0415
    from mcp.client.streamable_http import streamable_http_client  # noqa: PLC0415
    from mcp.shared._httpx_utils import create_mcp_http_client  # noqa: PLC0415

    from avg.config.settings import SettingsDoc, save_settings  # noqa: PLC0415

    env = isolated_env()
    with socket.socket() as s:  # a free port, so a busy 8757 on a dev machine cannot fail the test
        s.bind(("127.0.0.1", 0))
        mcp_port = s.getsockname()[1]
    os.environ.update({k: env[k] for k in env if k.startswith("XDG_") or k == "AVG_OUTPUT_ROOT"})
    save_settings(SettingsDoc(values={"mcp_port": mcp_port}))

    def cli(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(binary), "mcp", *args], capture_output=True, text=True, env=env, timeout=60, check=False)

    made = cli("--json", "agent", "create", "smoke", "--scopes", "read")
    if made.returncode != 0:
        fail(f"packaged CLI could not create an agent: {made.stderr[-400:] or made.stdout[-400:]}")
    created = json.loads(made.stdout)
    token = created["token"]

    argv = [str(binary), "--parent-pid", str(os.getpid())] if WIN else [str(binary)]
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL if WIN else subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=env)
    try:
        line = proc.stdout.readline().strip()  # type: ignore[union-attr]
        if not line.startswith("AVG_READY "):
            fail(f"no handshake; got {line!r}")
        info = json.loads(line.split(" ", 1)[1])
        if info.get("mcp_port") != mcp_port:
            fail(f"the agent endpoint did not come up on port {mcp_port}: handshake says {info.get('mcp_port')!r}")
        url = f"http://127.0.0.1:{mcp_port}/mcp"
        TIMINGS.append(f"agent endpoint up on {mcp_port}")

        async def as_agent() -> dict:
            client = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
            async with streamable_http_client(url, http_client=client) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    tools = [t.name for t in (await session.list_tools()).tools]
                    result = await session.call_tool("get_capabilities", {})
                    return {"tools": tools, "is_error": result.is_error, "text": result.content[0].text if result.content else ""}

        seen = asyncio.run(as_agent())
        if seen["is_error"] or "get_phase_catalog" not in seen["tools"]:
            fail(f"agent could not use the packaged endpoint: {seen}")
        caps = json.loads(seen["text"])
        if caps["you"]["name"] != "smoke" or caps["phases"][-1] != "render":
            fail(f"unexpected capabilities: {caps}")
        TIMINGS.append(f"agent called get_capabilities ({len(seen['tools'])} tools)")

        def post(tok: str | None):
            import urllib.error  # noqa: PLC0415

            headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
            if tok:
                headers["Authorization"] = f"Bearer {tok}"
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "s", "version": "0"}}}).encode()
            try:
                return urllib.request.urlopen(urllib.request.Request(url, data=body, headers=headers), timeout=10).status
            except urllib.error.HTTPError as exc:
                return exc.code

        if post(None) != 401 or post("avg_wrong") != 401:
            fail("the packaged endpoint accepted a missing or wrong credential")
        if post(token) != 200:
            fail("the valid credential was refused before revocation")
        if cli("agent", "revoke", created["id"]).returncode != 0:
            fail("packaged CLI could not revoke the agent")
        if post(token) != 401:
            fail("a revocation made by a second process did NOT cut off the running packaged server")
        TIMINGS.append("revocation from a second process took effect on the live server")
        print("mcp OK:", "; ".join(TIMINGS[-3:]))
    finally:
        if proc.poll() is None:
            proc.terminate() if WIN else (proc.stdin.close() if proc.stdin else None)  # type: ignore[union-attr]
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()


def _annotate(level: str, mode: str, msg: str) -> None:
    if os.environ.get("GITHUB_ACTIONS"):
        flat = msg.replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        print(f"::{level} title=smoke {mode}::{flat}", flush=True)


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("server", "app", "render", "mcp"):
        raise SystemExit(__doc__)
    mode = sys.argv[1]
    try:
        {"server": smoke_server, "app": smoke_app, "render": smoke_render, "mcp": smoke_mcp}[mode]()
    except SystemExit:
        raise  # fail() already reported
    except BaseException:
        import traceback

        _annotate("error", mode, "crashed:\n" + traceback.format_exc()[-1500:])
        raise
    _annotate("notice", mode, "passed" + ("\n" + "\n".join(TIMINGS) if TIMINGS else ""))
