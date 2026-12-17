"""The tool surface agents see.

Every tool goes through `guarded`, which is the whole security story in one
place: it identifies the caller from the verified bearer token, re-reads that
agent from the store *on every call* (so revocation and scope changes take
effect immediately, even on a connection that is already open), enforces the
scope, writes the audit entry whether the call succeeded or not, and turns any
failure into a message an agent can act on without leaking internals.

Tools return plain JSON-able data, never filesystem paths or credentials
(see `avg.mcp.api_client.public`).
"""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from avg.mcp.agents import Agent, AgentStore, UsageLedger
from avg.mcp.api_client import ApiError, StudioApi, public
from avg.mcp.audit import AuditLog
from avg.pipeline.registry import REGISTRY

log = logging.getLogger("avg.mcp")
T = TypeVar("T")

#: What each phase produces, for an agent deciding which one to run or re-run.
PHASE_DESCRIPTIONS = {
    "brief": "Creative brief: tone, emotional arc and angle for the topic.",
    "script": "Narration text, then its split into scenes with an image idea per scene.",
    "director1": "Plan per scene: role, beat, how many images; the shape of the video.",
    "visuals": "One generated image per scene. Image generation is the scarce, capped resource.",
    "voice": "Narration audio per scene with word timings; dead air stripped.",
    "director2": "Motion, transitions and colour grade per scene.",
    "screen_text": "Captions and on-screen text cards.",
    "render": "Assembles everything into the final video.",
}


@dataclass
class Deps:
    api: StudioApi
    store: AgentStore
    ledger: UsageLedger
    audit: AuditLog


def _caller(deps: Deps) -> Agent:
    token = get_access_token()
    if token is None:
        raise ToolError("Not authenticated.")
    agent = deps.store.get(token.client_id)
    if agent is None or not agent.active:
        raise ToolError("This agent's credential has been revoked.")
    return agent


def guarded(deps: Deps, scope: str) -> Callable[[Callable[..., Awaitable[T]]], Callable[..., Awaitable[T]]]:
    def decorate(fn: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> T:
            agent = _caller(deps)
            started = time.monotonic()

            def audit(ok: bool, error: str | None = None) -> None:
                deps.audit.record(
                    agent_id=agent.id, agent_name=agent.name, tool=fn.__name__, args=kwargs, ok=ok, error=error,
                    duration_ms=int((time.monotonic() - started) * 1000),
                )

            if scope not in agent.scopes:
                message = f"This agent does not have the '{scope}' scope, which '{fn.__name__}' needs."
                audit(False, message)
                raise ToolError(message)
            try:
                result = await fn(*args, **kwargs)
            except ToolError as exc:
                audit(False, str(exc))
                raise
            except ApiError as exc:
                audit(False, str(exc))
                raise ToolError(f"The studio refused that ({exc.status}): {exc.detail}") from exc
            except Exception as exc:
                log.exception("tool %s failed", fn.__name__)
                audit(False, f"{type(exc).__name__}")
                raise ToolError(f"'{fn.__name__}' failed inside the studio ({type(exc).__name__}); see the app log.") from exc
            audit(True)
            return result

        return wrapper

    return decorate


def _project_summary(item: dict[str, Any]) -> dict[str, Any]:
    """Explicit, not pass-through: a project row carries its absolute folder path."""
    return {
        "id": item.get("id"),
        "title": item.get("title"),
        "aspect_ratio": item.get("aspect_ratio"),
        "created": item.get("created"),
        "archived": bool(item.get("archived")),
        "has_video": bool(item.get("master_output")),
        "current_take_id": item.get("current_take_id"),
        "take_count": len(item.get("takes") or []) or None,
        "phases": {
            key: {"status": ph.get("status"), "duration_ms": ph.get("duration_ms"), "error": ph.get("error")}
            for key, ph in (item.get("phases") or {}).items()
        },
    }


# NOTE: every tool returns ONE JSON object, never a bare list. The MCP SDK turns a
# list return into one content block per element, which clients handle unevenly.
def _setting_row(spec: dict[str, Any]) -> dict[str, Any]:
    return {k: spec.get(k) for k in ("id", "group", "label", "help", "type", "default", "scope", "choices")}


def register_tools(mcp: MCPServer, deps: Deps) -> None:
    read = guarded(deps, "read")

    @mcp.tool()
    @read
    async def get_capabilities() -> dict[str, Any]:
        """Start here. What this agent may do, its budgets and what it has used today, and whether the studio's components are healthy."""
        agent = _caller(deps)
        health = await deps.api.get("/api/health")
        components = health.get("components", [])
        return {
            "you": {
                "name": agent.name,
                "scopes": agent.scopes,
                "budgets": agent.budgets,
                "used_today": {
                    "images": deps.ledger.used(agent.id, "images"),
                    "renders": deps.ledger.used(agent.id, "renders"),
                },
            },
            "phases": [p.key for p in REGISTRY],
            "components_ok": all(c.get("ok") for c in components if c.get("required")),
            "components_failing": [
                {"name": c.get("name"), "detail": c.get("detail")} for c in components if c.get("required") and not c.get("ok")
            ],
        }

    @mcp.tool()
    @read
    async def get_phase_catalog() -> dict[str, Any]:
        """The eight pipeline phases in order, with what each one produces."""
        return {
            "phases": [
                {"order": p.id, "key": p.key, "name": p.name, "produces": PHASE_DESCRIPTIONS.get(p.key, "")} for p in REGISTRY
            ]
        }

    @mcp.tool()
    @read
    async def list_channels() -> dict[str, Any]:
        """The channels (named presets of style and provider settings) available for new videos."""
        data = await deps.api.get("/api/channels")
        return public(data)

    @mcp.tool()
    @read
    async def list_projects(limit: int = 20, include_archived: bool = False) -> dict[str, Any]:
        """Recent projects (videos), newest first, with each phase's status. Use `get_project` for one."""
        limit = max(1, min(int(limit), 100))
        data = await deps.api.get("/api/projects")
        rows = [_project_summary(p) for p in data.get("projects", []) if include_archived or not p.get("archived")]
        rows.sort(key=lambda r: r.get("created") or "", reverse=True)
        return {"count": len(rows), "projects": rows[:limit]}

    @mcp.tool()
    @read
    async def get_project(project_id: str) -> dict[str, Any]:
        """One project: its phase statuses, take count and whether a finished video exists."""
        data = await deps.api.get("/api/projects")
        for item in data.get("projects", []):
            if item.get("id") == project_id:
                return _project_summary(item)
        raise ToolError(f"No project with id {project_id!r}. Use list_projects to see ids.")

    @mcp.tool()
    @read
    async def list_takes(project_id: str) -> dict[str, Any]:
        """A project's takes (alternate versions of the video), with what changed between them."""
        data = await deps.api.get(f"/api/projects/{project_id}/takes")
        return {"takes": [
            {
                "id": t.get("id"), "label": t.get("label"), "created": t.get("created"),
                "rerolled_from": t.get("rerolled_from"), "changed_ids": t.get("changed_ids"),
                "phases": {k: v.get("status") for k, v in (t.get("phases") or {}).items()},
            }
            for t in data.get("takes", [])
        ]}

    @mcp.tool()
    @read
    async def list_settings(group: str | None = None) -> dict[str, Any]:
        """Every tunable setting (id, label, help, type, default, allowed choices). Filter by group, e.g. 'creative'. Provider keys are not listed."""
        data = await deps.api.get("/api/settings/schema")
        rows = [s for s in data.get("settings", []) if s.get("type") != "secret"]
        if group:
            rows = [s for s in rows if s.get("group") == group]
        return {"count": len(rows), "settings": [_setting_row(s) for s in rows]}

    @mcp.tool()
    @read
    async def describe_setting(setting_id: str) -> dict[str, Any]:
        """Everything known about one setting: what it does, its type, default and allowed values."""
        data = await deps.api.get("/api/settings/schema")
        for spec in data.get("settings", []):
            if spec.get("id") == setting_id and spec.get("type") != "secret":
                return _setting_row(spec)
        raise ToolError(f"No setting {setting_id!r}. Use list_settings to see the ids.")

    @mcp.tool()
    @read
    async def list_jobs() -> dict[str, Any]:
        """Work currently queued or running in the studio."""
        return public(await deps.api.get("/api/jobs"))
