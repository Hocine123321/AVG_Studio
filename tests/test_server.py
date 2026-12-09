"""`avg.server` - the headless entry point the Electron shell spawns.

Runs the real module in a real child process: the contract (handshake line,
token never in argv/env, exit when the parent's stdin closes) only means
anything across a process boundary. Config/cache/library paths are pointed at
a tmp dir so nothing touches the real user directories.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from avg.server import READY_PREFIX


def _spawn(tmp_path: Path) -> subprocess.Popen[str]:
    env = {
        **os.environ,
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_DOCUMENTS_DIR": str(tmp_path / "docs"),
        "XDG_VIDEOS_DIR": str(tmp_path / "vid"),
        "AVG_OUTPUT_ROOT": str(tmp_path / "out"),
    }
    return subprocess.Popen(
        [sys.executable, "-m", "avg.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def test_handshake_serves_authenticated_and_exits_on_stdin_eof(tmp_path: Path) -> None:
    proc = _spawn(tmp_path)
    try:
        assert proc.stdout is not None and proc.stdin is not None
        line = proc.stdout.readline().strip()
        assert line.startswith(READY_PREFIX + " "), line
        info = json.loads(line[len(READY_PREFIX) + 1 :])
        assert len(info["token"]) >= 32

        url = f"http://127.0.0.1:{info['port']}/api/settings/schema"
        ok = urllib.request.Request(url, headers={"X-AVG-Token": info["token"]})
        with urllib.request.urlopen(ok, timeout=5) as resp:
            assert resp.status == 200

        bad = urllib.request.Request(url, headers={"X-AVG-Token": "wrong"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(bad, timeout=5)
        assert err.value.code in (401, 403)

        # The parent going away must take the server with it.
        proc.stdin.close()
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                pipe.close()
