"""Agent credentials: the properties the design depends on, each demonstrated."""

from __future__ import annotations

import json
import stat
import sys
import threading
from pathlib import Path

import pytest

from avg.mcp.agents import DEFAULT_BUDGETS, TOKEN_PREFIX, AgentError, AgentStore, UsageLedger, hash_token


@pytest.fixture
def store(tmp_path: Path) -> AgentStore:
    return AgentStore(tmp_path / "agents.json")


def test_a_new_agent_defaults_to_read_only_with_the_default_budgets(store):
    agent, token = store.create("grokbot")
    assert agent.scopes == ["read"]
    assert agent.budgets == DEFAULT_BUDGETS
    assert token.startswith(TOKEN_PREFIX) and len(token) > 40


def test_the_token_is_never_stored_only_its_hash(store, tmp_path):
    agent, token = store.create("openbot", ["read", "run"])
    on_disk = (tmp_path / "agents.json").read_text()
    assert token not in on_disk
    assert hash_token(token) in on_disk
    assert agent.id in on_disk


def test_a_stolen_credentials_file_cannot_be_used_to_connect(store, tmp_path):
    _, token = store.create("openbot")
    stolen = json.loads((tmp_path / "agents.json").read_text())["agents"][0]["token_hash"]
    assert store.authenticate(stolen) is None  # presenting the hash is not presenting the token
    assert store.authenticate(TOKEN_PREFIX + stolen) is None
    assert store.authenticate(token) is not None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_the_credentials_file_is_private_to_the_user(store, tmp_path):
    store.create("x")
    assert stat.S_IMODE((tmp_path / "agents.json").stat().st_mode) == 0o600


def test_authentication_accepts_the_right_token_and_nothing_else(store):
    agent, token = store.create("a")
    assert store.authenticate(token).id == agent.id
    for wrong in ["", "avg_", "avg_nope", token + "x", token[:-1], token.upper(), "Bearer " + token]:
        assert store.authenticate(wrong) is None, wrong


def test_revocation_is_immediate_and_survives_a_restart(store, tmp_path):
    agent, token = store.create("a")
    assert store.revoke(agent.id) is True
    assert store.authenticate(token) is None
    assert store.revoke(agent.id) is False  # already revoked
    assert AgentStore(tmp_path / "agents.json").authenticate(token) is None


def test_agents_persist_across_restarts(store, tmp_path):
    agent, token = store.create("a", ["read", "run"], {"images_per_day": 10})
    again = AgentStore(tmp_path / "agents.json")
    assert again.authenticate(token).id == agent.id
    assert again.get(agent.id).budgets["images_per_day"] == 10
    assert again.get(agent.id).budgets["renders_per_day"] == DEFAULT_BUDGETS["renders_per_day"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": ""}, {"name": "   "}, {"name": "x" * 61},
        {"name": "ok", "scopes": []}, {"name": "ok", "scopes": ["root"]}, {"name": "ok", "scopes": "read"},
        {"name": "ok", "budgets": {"dollars": 5}}, {"name": "ok", "budgets": {"images_per_day": -1}},
        {"name": "ok", "budgets": {"images_per_day": True}}, {"name": "ok", "budgets": {"images_per_day": 10**9}},
    ],
)
def test_bad_input_is_rejected_not_coerced(store, kwargs):
    with pytest.raises(AgentError):
        store.create(**kwargs)
    assert store.list() == []


def test_scopes_are_stored_in_canonical_order_without_duplicates(store):
    agent, _ = store.create("a", ["export", "read", "read", "run"])
    assert agent.scopes == ["read", "run", "export"]


def test_update_changes_scopes_and_budgets_and_validates(store):
    agent, token = store.create("a")
    store.update(agent.id, scopes=["read", "settings"], budgets={"renders_per_day": 1})
    again = store.get(agent.id)
    assert again.scopes == ["read", "settings"] and again.budgets["renders_per_day"] == 1
    assert store.authenticate(token).scopes == ["read", "settings"]  # same token, new rights
    with pytest.raises(AgentError):
        store.update(agent.id, scopes=["nope"])
    with pytest.raises(AgentError):
        store.update("ag_missing", scopes=["read"])


def test_one_corrupt_entry_does_not_lock_every_other_agent_out(store, tmp_path):
    _, token = store.create("good")
    data = json.loads((tmp_path / "agents.json").read_text())
    data["agents"].insert(0, {"id": "ag_bad"})  # missing every required field
    (tmp_path / "agents.json").write_text(json.dumps(data))
    assert AgentStore(tmp_path / "agents.json").authenticate(token) is not None


def test_an_unreadable_file_fails_closed(tmp_path):
    (tmp_path / "agents.json").write_text("{ not json")
    s = AgentStore(tmp_path / "agents.json")
    assert s.list() == [] and s.authenticate(TOKEN_PREFIX + "anything") is None


def test_the_public_view_never_contains_the_token_hash(store):
    agent, _ = store.create("a")
    assert "token_hash" not in json.dumps(agent.to_public())


# ── usage ledger ──────────────────────────────────────────────────────────


def test_a_budget_cannot_be_overspent(tmp_path):
    ledger = UsageLedger(tmp_path / "u.json")
    assert ledger.consume("ag_1", "images", 40, limit=60) is True
    assert ledger.consume("ag_1", "images", 20, limit=60) is True
    assert ledger.consume("ag_1", "images", 1, limit=60) is False
    assert ledger.used("ag_1", "images") == 60


def test_a_refused_spend_changes_nothing(tmp_path):
    ledger = UsageLedger(tmp_path / "u.json")
    ledger.consume("ag_1", "images", 50, limit=60)
    assert ledger.consume("ag_1", "images", 20, limit=60) is False
    assert ledger.used("ag_1", "images") == 50  # not partially spent


def test_budgets_are_per_agent_and_per_counter(tmp_path):
    ledger = UsageLedger(tmp_path / "u.json")
    ledger.consume("ag_1", "images", 60, limit=60)
    assert ledger.consume("ag_2", "images", 1, limit=60) is True
    assert ledger.consume("ag_1", "renders", 1, limit=6) is True


def test_parallel_spenders_cannot_both_take_the_last_unit(tmp_path):
    ledger = UsageLedger(tmp_path / "u.json")
    ledger.consume("ag_1", "images", 59, limit=60)
    wins: list[bool] = []
    barrier = threading.Barrier(8)

    def spend():
        barrier.wait()
        wins.append(ledger.consume("ag_1", "images", 1, limit=60))

    threads = [threading.Thread(target=spend) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert wins.count(True) == 1 and ledger.used("ag_1", "images") == 60


def test_refund_gives_units_back_but_never_below_zero(tmp_path):
    ledger = UsageLedger(tmp_path / "u.json")
    ledger.consume("ag_1", "images", 5, limit=60)
    ledger.refund("ag_1", "images", 3)
    assert ledger.used("ag_1", "images") == 2
    ledger.refund("ag_1", "images", 99)
    assert ledger.used("ag_1", "images") == 0


def test_usage_survives_a_restart(tmp_path):
    UsageLedger(tmp_path / "u.json").consume("ag_1", "images", 7, limit=60)
    assert UsageLedger(tmp_path / "u.json").used("ag_1", "images") == 7


def test_negative_consumption_is_refused(tmp_path):
    with pytest.raises(AgentError):
        UsageLedger(tmp_path / "u.json").consume("ag_1", "images", -5, limit=60)


# ── two processes, one file: the CLI and the running app ──────────────────


def test_an_agent_made_elsewhere_is_accepted_without_a_restart(tmp_path):
    """`avg-server mcp agent create` runs in another process while the app is up."""
    running_app = AgentStore(tmp_path / "agents.json")
    _, token = AgentStore(tmp_path / "agents.json").create("made-by-cli")  # the CLI
    assert running_app.authenticate(token) is not None


def test_a_revocation_made_elsewhere_cuts_off_the_running_app_at_once(tmp_path):
    """The security-critical direction: 'revoke' in a terminal must bite a live server."""
    cli = AgentStore(tmp_path / "agents.json")
    agent, token = cli.create("a")
    running_app = AgentStore(tmp_path / "agents.json")
    assert running_app.authenticate(token) is not None
    cli.revoke(agent.id)
    assert running_app.authenticate(token) is None
    assert running_app.get(agent.id).active is False


def test_the_running_app_does_not_overwrite_an_agent_made_elsewhere(tmp_path):
    """The app rewrites the file to record last_used; it must not erase what the CLI added since."""
    running_app = AgentStore(tmp_path / "agents.json")
    _, first = running_app.create("first")
    _, second = AgentStore(tmp_path / "agents.json").create("second")  # created by the CLI meanwhile
    running_app.authenticate(first)  # triggers the app's own write
    reread = AgentStore(tmp_path / "agents.json")
    assert reread.authenticate(second) is not None and reread.authenticate(first) is not None


def test_deleting_the_file_fails_closed_on_a_running_app(tmp_path):
    app = AgentStore(tmp_path / "agents.json")
    _, token = app.create("a")
    (tmp_path / "agents.json").unlink()
    assert app.authenticate(token) is None
