"""`avg-server mcp ...`: what a person at a terminal sees, and what it leaves on disk."""

from __future__ import annotations

import json

import pytest

from avg.mcp.agents import AgentStore
from avg.mcp.cli import main


@pytest.fixture(autouse=True)
def own_profile(tmp_path, monkeypatch):
    """The CLI reads and writes the per-user config directory, and the suite's
    profile isolation is shared across tests - so each test here gets its own."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def run(capsys, *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_create_shows_the_token_once_with_ready_to_paste_connection_details(capsys):
    code, out, _ = run(capsys, "agent", "create", "grokbot", "--scopes", "read,run")
    assert code == 0
    token = next(w for w in out.split() if w.startswith("avg_"))
    assert "SHOWN ONCE" in out and "http://127.0.0.1:8757/mcp" in out and f"Bearer {token}" in out
    assert json.loads(out[out.index("{") :])["mcpServers"]["avg-studio"]["url"].endswith("/mcp")
    assert AgentStore().authenticate(token).scopes == ["read", "run"]  # a real, working credential


def test_the_token_is_never_shown_again(capsys):
    _, out, _ = run(capsys, "agent", "create", "once")
    token = next(w for w in out.split() if w.startswith("avg_"))
    _, listing, _ = run(capsys, "agent", "list")
    _, as_json, _ = run(capsys, "--json", "agent", "list")
    assert token not in listing and token not in as_json and "token_hash" not in as_json


def test_json_create_is_machine_readable(capsys):
    code, out, _ = run(capsys, "--json", "agent", "create", "bot", "--budget", "images_per_day=5")
    doc = json.loads(out)
    assert code == 0 and doc["token"].startswith("avg_") and doc["budgets"]["images_per_day"] == 5


def test_list_says_so_when_there_are_no_agents(capsys):
    assert "No agents yet" in run(capsys, "agent", "list")[1]


def test_revoke_works_and_a_second_revoke_says_no(capsys):
    _, out, _ = run(capsys, "--json", "agent", "create", "x")
    agent_id = json.loads(out)["id"]
    assert run(capsys, "agent", "revoke", agent_id)[0] == 0
    code, out, _ = run(capsys, "agent", "revoke", agent_id)
    assert code == 1 and "No such active agent" in out
    assert "REVOKED" in run(capsys, "agent", "list")[1]


@pytest.mark.parametrize(
    "argv",
    [("agent", "create", "x", "--scopes", "root"), ("agent", "create", ""), ("agent", "create", "x", "--budget", "images_per_day"),
     ("agent", "create", "x", "--budget", "images_per_day=lots"), ("agent", "create", "x", "--budget", "gold=5")],
)
def test_bad_input_is_a_clean_error_not_a_traceback(capsys, argv):
    code, out, err = run(capsys, *argv)
    assert code == 2 and err.startswith("error:") and "Traceback" not in err and not AgentStore().list()


def test_audit_lists_what_an_agent_did(capsys):
    from avg.mcp.audit import AuditLog

    AuditLog().record(agent_id="ag_1", agent_name="grokbot", tool="run_phase", args={}, ok=False, error="out of budget", duration_ms=7)
    out = run(capsys, "agent", "audit")[1]
    assert "grokbot" in out and "run_phase" in out and "out of budget" in out and "ERR" in out


def test_avg_server_dispatches_the_mcp_subcommand_before_its_own_arguments(capsys):
    from avg.server import main as server_main

    assert server_main(["mcp", "agent", "list"]) == 0
    assert "No agents yet" in capsys.readouterr().out
