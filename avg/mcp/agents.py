"""Agent credentials, scopes, and budgets.

An *agent* is anything that connects to the MCP endpoint: a bot, Claude, a
script. Each has a name, a bearer token, a set of **scopes**, and **budgets**.

Security properties, each deliberate (rationale: `docs/mcp/DESIGN.md` section 3):

- **Tokens are shown once and stored as a SHA-256 hash.** A token is 32 random
  bytes (256 bits), so a plain fast hash is sufficient - there is nothing to
  brute-force, which is the only reason slow password hashes exist. A stolen
  `agents.json` therefore cannot be used to connect.
- **Default scope is `read`.** Running things, changing settings and exporting
  are each granted explicitly.
- **Revocation is immediate**, including for a connection already open:
  tools re-check the agent on every call, not only at connect time.
- **Budgets are in what is actually scarce.** The app's text and voice models
  are free-tier, so there are no dollars to cap; image generation is the
  token-limited resource. `UsageLedger` counts per agent per UTC day.

Files live in the per-user config directory next to settings. Writes are
atomic (temp file + `os.replace`), so a crash never leaves half a file.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from avg.config.platform_paths import config_root

SCOPES = ("read", "run", "settings", "export")
TOKEN_PREFIX = "avg_"
MAX_NAME = 60

#: Starting budgets for a new agent (docs/mcp/DESIGN.md section 3). All tunable per agent.
DEFAULT_BUDGETS: dict[str, int] = {
    "images_per_day": 60,       # ~3-4 short videos; image generation is the token-limited resource
    "renders_per_day": 6,
    "concurrent_jobs": 2,
    "takes_per_project": 8,
}
_BUDGET_CEILING = 100_000

# last_used_at is a convenience for the UI, not a security record; writing the
# file on every tool call would be wasteful, so it is refreshed at most this often.
_LAST_USED_WRITE_INTERVAL_S = 60.0


class AgentError(ValueError):
    """A request about agents that cannot be honoured (bad name, unknown scope...)."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def default_agents_path() -> Path:
    return config_root() / "AVG Studio" / "agents.json"


def default_usage_path() -> Path:
    return config_root() / "AVG Studio" / "agent_usage.json"


def _atomic_write(path: Path, text: str, *, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        if private:
            with contextlib.suppress(OSError):  # best effort; Windows ACLs differ
                os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


@dataclass
class Agent:
    """What may be shown about an agent. The token hash is never part of this."""

    id: str
    name: str
    scopes: list[str]
    budgets: dict[str, int]
    created_at: str
    last_used_at: str | None = None
    revoked_at: str | None = None

    @property
    def active(self) -> bool:
        return self.revoked_at is None

    def to_public(self) -> dict[str, Any]:
        return {**asdict(self), "active": self.active}


@dataclass
class _Record:
    agent: Agent
    token_hash: str
    # -inf = "never written", so the first use is always recorded. (0.0 would
    # compare against machine uptime and silently skip the write on a fresh boot.)
    _last_flush: float = field(default=float("-inf"), repr=False)


def _validate_scopes(scopes: Any) -> list[str]:
    if isinstance(scopes, str) or not isinstance(scopes, (list, tuple, set)):
        raise AgentError("scopes must be a list")
    unknown = sorted(set(map(str, scopes)) - set(SCOPES))
    if unknown:
        raise AgentError(f"unknown scope(s) {unknown}; valid scopes are {list(SCOPES)}")
    ordered = [s for s in SCOPES if s in set(scopes)]
    if not ordered:
        raise AgentError("an agent needs at least one scope")
    return ordered


def _validate_budgets(budgets: dict[str, Any] | None) -> dict[str, int]:
    merged = dict(DEFAULT_BUDGETS)
    for key, value in (budgets or {}).items():
        if key not in DEFAULT_BUDGETS:
            raise AgentError(f"unknown budget {key!r}; valid budgets are {sorted(DEFAULT_BUDGETS)}")
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _BUDGET_CEILING:
            raise AgentError(f"budget {key!r} must be a whole number from 0 to {_BUDGET_CEILING}")
        merged[key] = value
    return merged


class AgentStore:
    """The set of agents allowed to connect. Thread-safe; persisted on every change."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_agents_path()
        self._lock = threading.RLock()
        self._records: dict[str, _Record] = {}
        self._by_hash: dict[str, str] = {}
        self._loaded_key: tuple[int, int] | None = None
        self._load()

    # -- persistence ---------------------------------------------------------

    def _stat_key(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _refresh_if_changed(self) -> None:
        """Pick up changes another process made to the file (the `mcp agent ...` CLI).

        The running app and the CLI share this one file. Without this, an agent
        created in a terminal would be refused until the app restarted - and,
        far worse, **a revocation made in a terminal would not bite a running
        server.** Called (under the lock) before every read and every write; a
        write rewrites the whole file, so refreshing first is also what stops
        the app erasing an agent the CLI added since the app last looked.
        Two processes writing in the same instant can still race; writes are
        rare and atomic, so a lost update needs both to land within
        milliseconds, and the loser is a "last used" timestamp or a retry.
        """
        if self._stat_key() != self._loaded_key:
            self._records.clear()
            self._by_hash.clear()
            self._load()

    def _load(self) -> None:
        self._loaded_key = self._stat_key()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return  # no file yet, or unreadable: start empty (nothing can connect - fail closed)
        for raw in data.get("agents", []):
            try:
                agent = Agent(
                    id=raw["id"], name=raw["name"], scopes=list(raw["scopes"]), budgets={**DEFAULT_BUDGETS, **raw.get("budgets", {})},
                    created_at=raw["created_at"], last_used_at=raw.get("last_used_at"), revoked_at=raw.get("revoked_at"),
                )
                record = _Record(agent, raw["token_hash"])
            except (KeyError, TypeError):
                continue  # one bad entry must not lock every other agent out
            self._records[agent.id] = record
            self._by_hash[record.token_hash] = agent.id

    def _flush(self) -> None:
        payload = {
            "version": 1,
            "agents": [{**asdict(r.agent), "token_hash": r.token_hash} for r in self._records.values()],
        }
        _atomic_write(self.path, json.dumps(payload, indent=2), private=True)
        self._loaded_key = self._stat_key()  # our own write is not "a change by someone else"

    # -- management ----------------------------------------------------------

    def create(
        self, name: str, scopes: list[str] | tuple[str, ...] = ("read",), budgets: dict[str, int] | None = None
    ) -> tuple[Agent, str]:
        """Make an agent. Returns `(agent, token)`; **the token is not recoverable afterwards**."""
        name = (name or "").strip()
        if not name or len(name) > MAX_NAME:
            raise AgentError(f"name must be 1 to {MAX_NAME} characters")
        valid_scopes = _validate_scopes(scopes)
        valid_budgets = _validate_budgets(budgets)
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        with self._lock:
            self._refresh_if_changed()
            agent = Agent(
                id="ag_" + secrets.token_hex(4), name=name, scopes=valid_scopes, budgets=valid_budgets, created_at=_now()
            )
            record = _Record(agent, hash_token(token))
            self._records[agent.id] = record
            self._by_hash[record.token_hash] = agent.id
            self._flush()
        return agent, token

    def list(self) -> list[Agent]:
        with self._lock:
            self._refresh_if_changed()
            return [r.agent for r in self._records.values()]

    def get(self, agent_id: str) -> Agent | None:
        with self._lock:
            self._refresh_if_changed()
            record = self._records.get(agent_id)
            return record.agent if record else None

    def revoke(self, agent_id: str) -> bool:
        with self._lock:
            self._refresh_if_changed()
            record = self._records.get(agent_id)
            if record is None or not record.agent.active:
                return False
            record.agent.revoked_at = _now()
            self._flush()
            return True

    def update(self, agent_id: str, *, scopes: list[str] | None = None, budgets: dict[str, int] | None = None) -> Agent:
        with self._lock:
            self._refresh_if_changed()
            record = self._records.get(agent_id)
            if record is None:
                raise AgentError(f"no such agent {agent_id!r}")
            if scopes is not None:
                record.agent.scopes = _validate_scopes(scopes)
            if budgets is not None:
                record.agent.budgets = _validate_budgets({**record.agent.budgets, **budgets})
            self._flush()
            return record.agent

    # -- authentication ------------------------------------------------------

    def authenticate(self, token: str) -> Agent | None:
        """The active agent this token belongs to, or `None`."""
        if not token or not token.startswith(TOKEN_PREFIX):
            return None
        digest = hash_token(token)
        with self._lock:
            self._refresh_if_changed()
            agent_id = self._by_hash.get(digest)
            record = self._records.get(agent_id) if agent_id else None
            # Dict lookup by digest is not a timing leak of the token (the
            # attacker would need the digest); the compare is belt and braces.
            if record is None or not hmac.compare_digest(record.token_hash, digest) or not record.agent.active:
                return None
            now = time.monotonic()
            if now - record._last_flush >= _LAST_USED_WRITE_INTERVAL_S:
                record.agent.last_used_at = _now()
                record._last_flush = now
                with contextlib.suppress(OSError):
                    self._flush()
            return record.agent


class UsageLedger:
    """Per-agent, per-UTC-day counters that make budgets real.

    `consume` is check-and-spend in one locked step, so two parallel calls
    cannot both pass a limit with only one unit left.
    """

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_usage_path()
        self._lock = threading.Lock()
        self._days: dict[str, dict[str, dict[str, int]]] = {}  # day -> agent -> counter -> n
        try:
            self._days = json.loads(self.path.read_text(encoding="utf-8")).get("days", {})
        except (OSError, ValueError):
            pass

    def used(self, agent_id: str, counter: str) -> int:
        with self._lock:
            return self._days.get(_today(), {}).get(agent_id, {}).get(counter, 0)

    def consume(self, agent_id: str, counter: str, amount: int, limit: int) -> bool:
        """Spend `amount` if it fits under `limit` today; otherwise change nothing and return False."""
        if amount < 0:
            raise AgentError("cannot consume a negative amount")
        with self._lock:
            today = self._days.setdefault(_today(), {})
            mine = today.setdefault(agent_id, {})
            if mine.get(counter, 0) + amount > limit:
                return False
            mine[counter] = mine.get(counter, 0) + amount
            self._persist()
            return True

    def refund(self, agent_id: str, counter: str, amount: int) -> None:
        """Give back units spent for work that then failed before using the scarce resource."""
        with self._lock:
            mine = self._days.get(_today(), {}).get(agent_id)
            if mine and counter in mine:
                mine[counter] = max(0, mine[counter] - amount)
                self._persist()

    def _persist(self) -> None:
        # Keep a week: enough to answer "what did it spend lately", bounded in size.
        for day in sorted(self._days)[:-7]:
            del self._days[day]
        with contextlib.suppress(OSError):
            _atomic_write(self.path, json.dumps({"days": self._days}))
