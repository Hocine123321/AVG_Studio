"""An append-only record of what agents did ("flight recorder").

One JSON object per line. Everything an agent does through MCP is written
here - who, which tool, with what (redacted) arguments, whether it worked, how
long it took - so a person can always answer "what did the AI do?", and so a
run can later be replayed as a recipe (docs/mcp/DESIGN.md section 8).

Secrets never get in: argument keys that look like credentials are replaced,
and long strings are cut, before anything is written. The log is bounded: at
`max_bytes` the file rotates to a single `.1` backup, replacing the previous
one, so it cannot grow without limit.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from avg.config.platform_paths import config_root

_SECRETISH = re.compile(r"key|token|secret|password|authorization|credential", re.IGNORECASE)
_MAX_STRING = 500
_MAX_DEPTH = 6


def default_audit_path() -> Path:
    return config_root() / "AVG Studio" / "agent_audit.jsonl"


def redact(value: Any, _depth: int = 0) -> Any:
    """A copy of `value` safe to write down: credential-like keys blanked, long text cut."""
    if _depth > _MAX_DEPTH:
        return "[too deep]"
    if isinstance(value, dict):
        return {
            str(k): "[redacted]" if _SECRETISH.search(str(k)) else redact(v, _depth + 1) for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(v, _depth + 1) for v in value[:50]]
    if isinstance(value, str) and len(value) > _MAX_STRING:
        return value[:_MAX_STRING] + f"...[{len(value) - _MAX_STRING} more characters]"
    return value


class AuditLog:
    def __init__(self, path: Path | None = None, max_bytes: int = 5_000_000) -> None:
        self.path = Path(path) if path is not None else default_audit_path()
        self.max_bytes = max_bytes
        self._lock = threading.Lock()

    def record(
        self,
        *,
        agent_id: str,
        agent_name: str,
        tool: str,
        args: dict[str, Any] | None = None,
        ok: bool,
        error: str | None = None,
        duration_ms: int = 0,
    ) -> None:
        entry = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "agent_id": agent_id,
            "agent": agent_name,
            "tool": tool,
            "args": redact(args or {}),
            "ok": ok,
            "error": (error or None) and str(error)[:_MAX_STRING],
            "duration_ms": duration_ms,
        }
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with self._lock, contextlib.suppress(OSError):  # an unwritable log must not break the work itself
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size + len(line) > self.max_bytes:
                os.replace(self.path, self.path.with_suffix(self.path.suffix + ".1"))
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)

    def recent(self, limit: int = 100, agent_id: str | None = None) -> list[dict[str, Any]]:
        """Newest last. Reads the current file only (older history is in the `.1` backup)."""
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out: list[dict[str, Any]] = []
        for raw in lines:
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if agent_id is None or entry.get("agent_id") == agent_id:
                out.append(entry)
        return out[-limit:]
