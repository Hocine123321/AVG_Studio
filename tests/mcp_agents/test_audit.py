"""The audit log: it records what agents did, and never what must stay secret."""

from __future__ import annotations

import json
from pathlib import Path

from avg.mcp.audit import AuditLog, redact


def _log(tmp_path: Path, **kw) -> AuditLog:
    return AuditLog(tmp_path / "audit.jsonl", **kw)


def _entry(log: AuditLog, **over):
    base = dict(agent_id="ag_1", agent_name="grokbot", tool="run_phase", args={}, ok=True, duration_ms=5)
    log.record(**{**base, **over})


def test_an_entry_says_who_did_what_and_how_it_went(tmp_path):
    log = _log(tmp_path)
    _entry(log, args={"project_id": "p1", "phase": "script"}, duration_ms=1200)
    _entry(log, tool="cancel", ok=False, error="no such job")
    first, second = log.recent()
    assert first["agent"] == "grokbot" and first["tool"] == "run_phase" and first["ok"] is True
    assert first["args"] == {"project_id": "p1", "phase": "script"} and first["duration_ms"] == 1200
    assert second["ok"] is False and second["error"] == "no such job"


def test_credential_looking_arguments_are_never_written(tmp_path):
    log = _log(tmp_path)
    _entry(log, args={"api_key": "sk-secret", "nested": {"Authorization": "Bearer x", "token": "t", "topic": "ok"}})
    text = (tmp_path / "audit.jsonl").read_text()
    for leaked in ("sk-secret", "Bearer x", '"t"'):
        assert leaked not in text
    assert json.loads(text)["args"]["nested"]["topic"] == "ok"


def test_long_text_is_cut_so_a_script_cannot_flood_the_log():
    cut = redact({"script": "word " * 5000})["script"]
    assert len(cut) < 600 and "more characters" in cut


def test_runaway_nesting_and_huge_lists_are_bounded():
    deep: dict = {}
    node = deep
    for _ in range(50):
        node["x"] = {}
        node = node["x"]
    assert "too deep" in json.dumps(redact(deep))
    assert len(redact({"items": list(range(10_000))})["items"]) == 50


def test_the_log_rotates_instead_of_growing_without_limit(tmp_path):
    log = _log(tmp_path, max_bytes=2_000)
    for i in range(60):
        _entry(log, args={"i": i, "pad": "x" * 100})
    main, backup = tmp_path / "audit.jsonl", tmp_path / "audit.jsonl.1"
    assert backup.exists() and main.stat().st_size <= 2_000 + 400
    assert log.recent()[-1]["args"]["i"] == 59  # newest is always in the live file


def test_recent_can_filter_by_agent_and_skips_corrupt_lines(tmp_path):
    log = _log(tmp_path)
    _entry(log, agent_id="ag_1")
    _entry(log, agent_id="ag_2")
    with (tmp_path / "audit.jsonl").open("a") as f:
        f.write("{ truncated by a crash\n")
    _entry(log, agent_id="ag_1")
    assert [e["agent_id"] for e in log.recent(agent_id="ag_1")] == ["ag_1", "ag_1"]
    assert len(log.recent()) == 3


def test_an_unwritable_log_never_breaks_the_work_it_records(tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("a file where the directory should be")
    _entry(AuditLog(blocker / "audit.jsonl"))  # must not raise
