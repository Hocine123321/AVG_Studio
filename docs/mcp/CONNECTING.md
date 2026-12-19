# Connecting an AI agent to AVG Studio

The app exposes an endpoint on **this computer only** that agents can use to
operate the studio. Nothing can connect without a credential you create, and
every credential has its own permissions and limits. The app must be running.

## 1. Create a credential

    avg-server mcp agent create "grokbot" --scopes read,run

(Packaged app: run the `avg-server` binary from the app's `resources/avg-server/`
folder. From source: `python -m avg.mcp agent create ...`.)

It prints the **token once** - only a hash is kept. Copy it then.

| Scope | Lets the agent |
|---|---|
| `read` | look at channels, projects, takes, settings, health (default) |
| `run` | create projects and run phases *(coming in the next stage)* |
| `settings` | change settings and providers *(coming)* |
| `export` | export finished videos *(coming)* |

Limits are per agent and daily, counted in what is actually scarce - image
generations (the app's text and voice models are free-tier):

    --budget images_per_day=60 --budget renders_per_day=6 \
    --budget concurrent_jobs=2 --budget takes_per_project=8

## 2. Point the agent at it

    URL:     http://127.0.0.1:8757/mcp
    Header:  Authorization: Bearer <the token>

For clients that read an MCP config file:

    {"mcpServers": {"avg-studio": {
        "url": "http://127.0.0.1:8757/mcp",
        "headers": {"Authorization": "Bearer <the token>"}}}}

The port is a setting (**Agent connection port**) and stays the same between
runs. If it is busy the app starts normally without the agent endpoint.
**Let AI agents connect** turns the endpoint off entirely.

## 3. See what it did, and cut it off

    avg-server mcp agent audit --agent ag_1a2b3c4d
    avg-server mcp agent revoke ag_1a2b3c4d

A revocation takes effect on the **running** app immediately. Everything an
agent does is recorded (tool, arguments with secrets removed, success, time).

## What an agent can never see

Provider API keys, and any path on your disk: projects are addressed by id,
never by folder. Requests carrying a web-page `Origin` or a foreign `Host`
header are refused, so a site you visit cannot reach the endpoint.
