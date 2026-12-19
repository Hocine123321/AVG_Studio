"""`avg-server mcp ...` - manage the agents that may connect, from a terminal.

    avg-server mcp agent create "grokbot" --scopes read,run
    avg-server mcp agent list
    avg-server mcp agent revoke ag_1a2b3c4d
    avg-server mcp agent audit --agent ag_1a2b3c4d --limit 20
    avg-server mcp url

Works on the same files the running app reads. A credential created here is
accepted by a running app straight away, and a revocation cuts a running app
off straight away (`AgentStore` re-reads the file when it changes). `--json`
makes every command machine-readable.

A credential's token is printed **once**, at creation, and cannot be shown
again: only its hash is stored. Lose it and make a new one.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from avg.mcp.agents import DEFAULT_BUDGETS, SCOPES, AgentError, AgentStore
from avg.mcp.audit import AuditLog
from avg.mcp.server import DEFAULT_PORT, HOST, MCP_PATH


def _budget_pairs(pairs: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for pair in pairs:
        key, sep, raw = pair.partition("=")
        if not sep:
            raise AgentError(f"--budget expects NAME=NUMBER, got {pair!r}")
        try:
            out[key] = int(raw)
        except ValueError as exc:
            raise AgentError(f"--budget {key}: {raw!r} is not a whole number") from exc
    return out


def _print(obj: Any, as_json: bool, text: str) -> None:
    print(json.dumps(obj, indent=2) if as_json else text)


def _connection_help(token: str, port: int) -> str:
    url = f"http://{HOST}:{port}{MCP_PATH}"
    config = {"mcpServers": {"avg-studio": {"url": url, "headers": {"Authorization": f"Bearer {token}"}}}}
    return (
        f"\nEndpoint: {url}   (this computer only; the app must be running)\n"
        f"Header:   Authorization: Bearer {token}\n\n"
        "For clients that take an MCP config file:\n" + json.dumps(config, indent=2)
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="avg-server mcp", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    sub = parser.add_subparsers(dest="group", required=True)

    sub.add_parser("url", help="print the endpoint agents connect to")

    agent = sub.add_parser("agent", help="manage agent credentials").add_subparsers(dest="action", required=True)
    create = agent.add_parser("create", help="make a credential (its token is shown once)")
    create.add_argument("name")
    create.add_argument("--scopes", default="read", help=f"comma-separated from {','.join(SCOPES)} (default: read)")
    create.add_argument("--budget", action="append", default=[], metavar="NAME=N",
                        help=f"override a budget; names: {', '.join(DEFAULT_BUDGETS)}")
    create.add_argument("--port", type=int, default=DEFAULT_PORT, help="port to show in the connection help")
    agent.add_parser("list", help="list agents")
    revoke = agent.add_parser("revoke", help="cut an agent off immediately")
    revoke.add_argument("agent_id")
    audit = agent.add_parser("audit", help="what agents did, newest last")
    audit.add_argument("--agent", dest="agent_id")
    audit.add_argument("--limit", type=int, default=30)

    args = parser.parse_args(argv)
    store = AgentStore()

    try:
        if args.group == "url":
            _print({"url": f"http://{HOST}:{DEFAULT_PORT}{MCP_PATH}"}, args.json, f"http://{HOST}:{DEFAULT_PORT}{MCP_PATH}")
            return 0

        if args.action == "create":
            scopes = [s.strip() for s in args.scopes.split(",") if s.strip()]
            created, token = store.create(args.name, scopes, _budget_pairs(args.budget))
            if args.json:
                print(json.dumps({**created.to_public(), "token": token}, indent=2))
            else:
                print(f"Created agent {created.name!r} ({created.id}) with scopes {', '.join(created.scopes)}.")
                print("Budgets:", ", ".join(f"{k}={v}" for k, v in created.budgets.items()))
                print("\nTHIS TOKEN IS SHOWN ONCE. Copy it now; only its hash is kept.")
                print(_connection_help(token, args.port))
            return 0

        if args.action == "list":
            agents = store.list()
            lines = [
                f"{a.id}  {'active ' if a.active else 'REVOKED'}  {a.name:<24} scopes={','.join(a.scopes):<28} last used: {a.last_used_at or 'never'}"
                for a in agents
            ] or ["No agents yet. Create one: avg-server mcp agent create NAME"]
            _print([a.to_public() for a in agents], args.json, "\n".join(lines))
            return 0

        if args.action == "revoke":
            done = store.revoke(args.agent_id)
            _print({"revoked": done}, args.json, "Revoked." if done else "No such active agent.")
            return 0 if done else 1

        if args.action == "audit":
            entries = AuditLog().recent(limit=args.limit, agent_id=args.agent_id)
            lines = [
                f"{e['ts']}  {e['agent']:<16} {'ok ' if e['ok'] else 'ERR'} {e['tool']:<20} {e['duration_ms']:>5}ms  {e.get('error') or ''}"
                for e in entries
            ] or ["Nothing recorded yet."]
            _print(entries, args.json, "\n".join(lines))
            return 0
    except AgentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
