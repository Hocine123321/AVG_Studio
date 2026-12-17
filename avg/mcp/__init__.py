"""AVG Studio as a tool for AI agents (Model Context Protocol).

An agent connects to a loopback MCP endpoint with a bearer credential and
operates the studio through tools: discover, create, run phase by phase,
inspect what each phase produced, switch providers. The design and the
reasoning behind every choice here is `docs/mcp/DESIGN.md`.

Modules:

- `agents`  - who may connect: named, revocable credentials with scopes and
  budgets, and the daily usage ledger that enforces the budgets.
- `audit`   - an append-only record of everything an agent did.
- `api_client` - how tools reach the studio: its own HTTP API, never its internals.
- `tools`   - the tool surface.
- `server`  - the MCP server, its bearer-token verifier, and the loopback listener.
- `cli`     - `avg-server mcp ...`: manage agents; the stdio shim.
"""
