"""The MCP endpoint end to end: who gets in, what they can see, what is recorded."""

from __future__ import annotations

import json

import pytest

from tests.mcp_agents.conftest import SESSION_TOKEN, Studio

READ_TOOLS = {
    "get_capabilities", "get_phase_catalog", "list_channels", "list_projects", "get_project",
    "list_takes", "list_settings", "describe_setting", "list_jobs",
}


# ── who gets in ────────────────────────────────────────────────────────────


def test_no_credential_is_refused(studio: Studio):
    assert studio.raw_post().status_code == 401


def test_a_wrong_credential_is_refused(studio: Studio):
    assert studio.raw_post(token="avg_not-a-real-token").status_code == 401


def test_the_uis_session_token_is_not_an_agent_credential(studio: Studio):
    """Two trust domains: knowing the UI's per-run token must not open the agent door."""
    assert studio.raw_post(token=SESSION_TOKEN).status_code == 401


def test_a_web_page_cannot_reach_it_even_with_a_valid_credential(studio: Studio):
    _, token = studio.agent("origin-test")
    refused = studio.raw_post(headers={"Origin": "http://evil.example"}, token=token)
    assert refused.status_code in (400, 403), refused.status_code
    assert studio.raw_post(token=token).status_code == 200  # same credential, no Origin: fine


def test_a_dns_rebound_host_header_is_refused(studio: Studio):
    _, token = studio.agent("host-test")
    refused = studio.raw_post(headers={"Host": "attacker.example"}, token=token)
    assert refused.status_code in (400, 403, 421), refused.status_code


def test_a_revoked_credential_stops_working_immediately(studio: Studio):
    agent, token = studio.agent("revoked")
    assert studio.raw_post(token=token).status_code == 200
    studio.store.revoke(agent.id)
    assert studio.raw_post(token=token).status_code == 401


# ── what an agent sees ──────────────────────────────────────────────────────


def test_an_authenticated_agent_sees_the_read_tools(studio: Studio):
    _, token = studio.agent("lister")
    assert READ_TOOLS <= set(studio.list_tools(token))


def test_capabilities_report_the_agent_its_budgets_and_health(studio: Studio):
    agent, token = studio.agent("caps", budgets={"images_per_day": 12})
    studio.ledger.consume(agent.id, "images", 5, limit=12)
    is_error, caps = studio.call(token, "get_capabilities")
    assert not is_error
    assert caps["you"]["name"] == "caps" and caps["you"]["scopes"] == ["read"]
    assert caps["you"]["budgets"]["images_per_day"] == 12 and caps["you"]["used_today"]["images"] == 5
    assert caps["phases"][0] == "brief" and caps["phases"][-1] == "render"
    assert isinstance(caps["components_ok"], bool)


def test_the_phase_catalog_explains_each_phase(studio: Studio):
    _, token = studio.agent("phases")
    _, body = studio.call(token, "get_phase_catalog")
    catalog = body["phases"]
    assert [p["key"] for p in catalog][0] == "brief" and len(catalog) == 8
    assert all(p["produces"] for p in catalog)


def test_projects_are_listed_without_any_disk_path(studio: Studio):
    _, token = studio.agent("projects")
    is_error, listing = studio.call(token, "list_projects")
    assert not is_error and listing["count"] >= 1
    project = listing["projects"][0]
    assert project["title"] == "The Antikythera Mechanism"
    assert project["phases"]["brief"]["status"] == "done" and project["has_video"] is False
    text = json.dumps(listing)
    assert str(studio.library) not in text and "folder" not in text


def test_one_project_by_id_and_a_helpful_error_for_a_bad_id(studio: Studio):
    _, token = studio.agent("one")
    _, listing = studio.call(token, "list_projects")
    pid = listing["projects"][0]["id"]
    ok, project = studio.call(token, "get_project", {"project_id": pid})
    assert not ok and project["id"] == pid
    bad, message = studio.call(token, "get_project", {"project_id": "nope"})
    assert bad and "list_projects" in message


def test_takes_are_listed_for_a_project(studio: Studio):
    _, token = studio.agent("takes")
    pid = studio.call(token, "list_projects")[1]["projects"][0]["id"]
    ok, body = studio.call(token, "list_takes", {"project_id": pid})
    takes = body["takes"]
    assert not ok and takes[0]["label"] == "Take 1" and takes[0]["phases"]["brief"] == "done"


def test_settings_can_be_discovered_but_provider_keys_never_appear(studio: Studio):
    _, token = studio.agent("settings")
    _, body = studio.call(token, "list_settings")
    everything = body["settings"]
    assert body["count"] == len(everything) > 40
    ids = {s["id"] for s in everything}
    assert "image_provider" in ids and not any("key" in i for i in ids if "api" in i)
    assert all(s["type"] != "secret" for s in everything)
    creative = studio.call(token, "list_settings", {"group": "creative"})[1]["settings"]
    assert creative and {s["group"] for s in creative} == {"creative"}


def test_one_setting_can_be_described_and_a_secret_cannot(studio: Studio):
    _, token = studio.agent("describe")
    ok, spec = studio.call(token, "describe_setting", {"setting_id": "image_provider"})
    assert not ok and spec["id"] == "image_provider" and spec["help"]
    from avg.core.settings_schema import SETTINGS

    secret = next(s.id for s in SETTINGS if s.type == "secret")
    hidden, message = studio.call(token, "describe_setting", {"setting_id": secret})
    assert hidden and "No setting" in message


# ── scopes, revocation on a live connection, and the audit trail ───────────


def test_a_scope_change_takes_effect_on_the_very_next_call(studio: Studio):
    agent, token = studio.agent("scoped", ["read"])
    assert studio.call(token, "get_phase_catalog")[0] is False
    studio.store.update(agent.id, scopes=["run"])  # token unchanged, rights changed
    denied, message = studio.call(token, "get_phase_catalog")
    assert denied and "'read' scope" in message


def test_every_call_is_audited_including_the_refused_ones(studio: Studio):
    agent, token = studio.agent("audited", ["read"])
    studio.call(token, "get_phase_catalog")
    studio.call(token, "get_project", {"project_id": "does-not-exist"})
    studio.store.update(agent.id, scopes=["run"])
    studio.call(token, "list_jobs")
    entries = studio.audit.recent(agent_id=agent.id)
    assert [(e["tool"], e["ok"]) for e in entries] == [
        ("get_phase_catalog", True), ("get_project", False), ("list_jobs", False),
    ]
    assert entries[1]["args"] == {"project_id": "does-not-exist"} and "No project" in entries[1]["error"]
    assert all(e["agent"] == "audited" for e in entries)


def test_the_audit_log_never_contains_a_credential(studio: Studio):
    _, token = studio.agent("leaky")
    studio.call(token, "get_capabilities")
    assert token not in studio.audit.path.read_text()
