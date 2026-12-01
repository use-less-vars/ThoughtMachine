"""Receipts: a tool refusal gets a QUERYABLE identity and a ledger line.

What this file pins
-------------------
``ToolExecutor._record_tool_refusal`` used to write a structured log line whose
``turn_id`` was hardcoded ``None``, because ``state.current_turn`` is a
per-query COUNTER and a bare counter is not an identifier.  The identity is now
the COMPOSITE ``"<query_id>:<turn_index>"``, taken from the ambient
control-ledger scope (which the turn owner opened) and joined to the counter --
BOTH halves are real, so two queries at the same turn index are distinguishable.
When no query id is in scope the field stays ``None``: the absence is recorded,
never guessed.

Every test asserts a COUNT or a VALUE it read back (from the ledger file, or
from the captured log record) -- never merely "did not raise": a wiring that
silently stops recording must turn these red.

Hermetic exactly like ``tests/test_control_ledger_wiring.py``: the vault root is
pointed at ``tmp_path`` through ``THOUGHTMACHINE_VAULT_ROOT`` (restored by
``monkeypatch`` on teardown) and the sink registry is emptied around every test.

Run with::

    python -m pytest tests/test_control_ledger_tool_refusal.py -q
"""

from __future__ import annotations

import json
import logging
from unittest.mock import MagicMock

import pytest

import agent.control_ledger as control_ledger
from agent.core.state import AgentState
from agent.core.tool_executor import TOOL_REFUSAL_LOGGER_NAME, ToolExecutor

_KIND = "tool.refused"


@pytest.fixture(autouse=True)
def _isolated_ledger(tmp_path, monkeypatch):
    """A private vault under *tmp_path*, with zero sinks registered."""
    vault = tmp_path / "vault"
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))
    control_ledger.clear_sinks()
    try:
        yield vault
    finally:
        control_ledger.clear_sinks()


class _FakeConfig:
    """Minimal config stub (same shape as tests/test_tool_executor.py)."""

    workspace_path = None
    tool_output_token_limit = None

    def __init__(self, permissions=None):
        self.session_permissions = permissions


def _restricted_state(reason: str = "token") -> AgentState:
    """A REAL ``AgentState`` restricted on *reason*, as the tool tests build it.

    Reused rather than re-invented: ``_record_tool_refusal`` must read the same
    ``state.current_turn`` the production gate carries, so a duck-typed stub
    would let the two drift apart unobserved.
    """
    config = MagicMock()
    config.turn_monitor_enabled = True
    config.max_turns = 100
    config.token_monitor_warning_threshold = 500
    config.token_monitor_critical_threshold = 1000
    config.time_monitor_enabled = True
    config.timeout_seconds = 300
    config.time_warning_threshold = 240
    state = AgentState(config=config, logger=MagicMock())
    state.reset()
    state.restrict(reason)
    return state


def _refusal_executor(state) -> ToolExecutor:
    """The minimal real executor that owns ``_record_tool_refusal``."""
    return ToolExecutor(
        tool_classes=[],
        config=_FakeConfig(None),
        state=state,
        logger=None,
        security_available=False,
        agent=None,
    )


def _refuse(executor, caplog, tool_name="ReadFile"):
    """Emit one refusal and return ``(allowed_tools, reason)`` as it saw them."""
    allowed = list(executor.state.get_allowed_tools() or [])
    reason = getattr(executor.state, "restriction_reason", None)
    with caplog.at_level(logging.WARNING, logger=TOOL_REFUSAL_LOGGER_NAME):
        executor._record_tool_refusal(tool_name, reason, allowed)
    return allowed, reason


def _log_records(caplog):
    """Only the D5b log records, nothing else the logger tree emitted."""
    return [r for r in caplog.records if r.name == TOOL_REFUSAL_LOGGER_NAME]


def _ledger_records(workspace_id, kind=None):
    """Parsed ledger lines of *workspace_id*, optionally filtered by *kind*."""
    path = control_ledger.ledger_path(workspace_id)
    if not path.is_file():
        return []
    out = [
        json.loads(ln)
        for ln in path.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    if kind is not None:
        out = [r for r in out if r["kind"] == kind]
    return out


# ---------------------------------------------------------------------------
# T1 -- the receipt, and the identity it carries
# ---------------------------------------------------------------------------


def test_t1_refusal_records_receipt_with_composite_turn_id(caplog):
    state = _restricted_state("token")
    state.current_turn = 3
    executor = _refusal_executor(state)

    with control_ledger.scope(
        workspace_id="ws-t1", session_id="s-t1", query_id="q-1"
    ):
        allowed, reason = _refuse(executor, caplog)

    lines = _ledger_records("ws-t1", _KIND)
    assert len(lines) == 1, f"expected exactly one receipt, got {lines!r}"
    line = lines[0]
    assert line["kind"] == _KIND
    assert line["outcome"] == "refused"
    assert line["target"] == "ReadFile"
    assert line["reason"] == reason == "token"
    assert line["actor"] == "agent:tool_gate"
    assert line["session_id"] == "s-t1"
    assert line["workspace_id"] == "ws-t1"
    assert line["root"].startswith("agent/core/tool_executor.py:")
    assert line["extra"]["turn_id"] == "q-1:3"
    assert line["extra"]["query_id"] == "q-1"
    assert line["extra"]["turn_index"] == 3
    assert line["extra"]["allowed_set"] == sorted(allowed)

    # The structured log line keeps its five keys AND carries the same identity.
    logged = _log_records(caplog)
    assert len(logged) == 1
    parsed = json.loads(logged[0].getMessage())
    assert set(parsed) == {
        "tool", "reason", "allowed_set", "requested_at", "turn_id",
    }, parsed
    assert parsed["turn_id"] == "q-1:3"
    assert parsed["allowed_set"] == sorted(allowed)


# ---------------------------------------------------------------------------
# T2 -- the counter is not an id: two queries at turn 3 must not collide
# ---------------------------------------------------------------------------


def test_t2_two_queries_at_the_same_turn_index_differ(caplog):
    state = _restricted_state("token")
    state.current_turn = 3
    executor = _refusal_executor(state)

    with control_ledger.scope(
        workspace_id="ws-t2", session_id="s-t2", query_id="q-1"
    ):
        _refuse(executor, caplog)
    with control_ledger.scope(
        workspace_id="ws-t2", session_id="s-t2", query_id="q-2"
    ):
        _refuse(executor, caplog)

    lines = _ledger_records("ws-t2", _KIND)
    assert len(lines) == 2, f"expected two receipts, got {lines!r}"
    ids = [ln["extra"]["turn_id"] for ln in lines]
    assert ids == ["q-1:3", "q-2:3"], ids
    assert ids[0] != ids[1], (
        "two queries at the same turn index produced the same turn_id: the "
        "bare counter is being mistaken for an identifier"
    )


# ---------------------------------------------------------------------------
# T3 -- no query id: the absence is RECORDED, not guessed
# ---------------------------------------------------------------------------


def test_t3_no_query_id_records_none_and_keeps_the_five_log_keys(caplog):
    state = _restricted_state("token")
    state.current_turn = 3
    executor = _refusal_executor(state)

    with control_ledger.scope(workspace_id="ws-t3", session_id="s-t3"):
        allowed, reason = _refuse(executor, caplog)

    lines = _ledger_records("ws-t3", _KIND)
    assert len(lines) == 1, f"expected exactly one receipt, got {lines!r}"
    assert lines[0]["extra"]["turn_id"] is None
    assert lines[0]["extra"]["query_id"] is None
    # The counter is still reported -- as a counter, not promoted to an id.
    assert lines[0]["extra"]["turn_index"] == 3

    logged = _log_records(caplog)
    assert len(logged) == 1
    parsed = json.loads(logged[0].getMessage())
    assert set(parsed) == {
        "tool", "reason", "allowed_set", "requested_at", "turn_id",
    }, parsed
    assert parsed["turn_id"] is None, parsed
    assert parsed["tool"] == "ReadFile"
    assert parsed["reason"] == reason
    assert parsed["allowed_set"] == sorted(allowed)


# ---------------------------------------------------------------------------
# T4 -- the refusal log must never depend on the ledger
# ---------------------------------------------------------------------------


def test_t4_no_workspace_writes_no_ledger_line_but_still_logs(caplog, _isolated_ledger):
    state = _restricted_state("token")
    state.current_turn = 3
    executor = _refusal_executor(state)
    assert control_ledger.current_scope() == {}, (
        "a scope leaked into this test; T4 needs the workspace-less case"
    )

    _refuse(executor, caplog)

    written = sorted(str(p) for p in _isolated_ledger.rglob("*.jsonl"))
    assert written == [], f"a workspace-less refusal wrote a ledger file: {written}"
    assert _ledger_records("ws-t4", _KIND) == []

    logged = _log_records(caplog)
    assert len(logged) == 1, (
        "the structured refusal log disappeared with the ledger: the log path "
        "must not depend on the ledger being writable"
    )
    parsed = json.loads(logged[0].getMessage())
    assert parsed["tool"] == "ReadFile"
    assert parsed["reason"] == "token"
    assert parsed["turn_id"] is None



# ---------------------------------------------------------------------------
# T5 -- half an id is not an id: a query WITHOUT a turn index stays None
# ---------------------------------------------------------------------------


class _StateWithoutCurrentTurn:
    """The real state, minus ``current_turn`` -- ABSENT, not ``0``.

    A real ``AgentState`` is a dataclass whose ``current_turn`` defaults to
    ``0``, so "the state has no current_turn" can only be exercised by a state
    that does not carry the attribute at all (a partial/duck-typed state, as a
    stub or an early-boot state does).  Everything else is delegated to the
    real state, so the gate still sees the same restriction it would in
    production.
    """

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        if name == "current_turn":
            raise AttributeError(name)
        return getattr(self._real, name)


def test_t5_query_id_without_a_turn_index_yields_no_id(caplog):
    real = _restricted_state("token")
    real.current_turn = 3
    state = _StateWithoutCurrentTurn(real)
    assert not hasattr(state, "current_turn"), (
        "this case needs a state with NO current_turn at all"
    )
    executor = _refusal_executor(state)

    with control_ledger.scope(
        workspace_id="ws-t5", session_id="s-t5", query_id="q-1"
    ):
        allowed, reason = _refuse(executor, caplog)

    lines = _ledger_records("ws-t5", _KIND)
    assert len(lines) == 1, f"expected exactly one receipt, got {lines!r}"
    extra = lines[0]["extra"]
    assert extra["turn_id"] is None, (
        f"half an id was rendered as an id: turn_id={extra['turn_id']!r}"
    )
    assert extra["turn_id"] != "q-1:None"
    # The real half is still reported -- as what it is, not joined to a hole.
    assert extra["query_id"] == "q-1"
    assert extra["turn_index"] is None

    logged = _log_records(caplog)
    assert len(logged) == 1
    parsed = json.loads(logged[0].getMessage())
    assert set(parsed) == {
        "tool", "reason", "allowed_set", "requested_at", "turn_id",
    }, parsed
    assert parsed["turn_id"] is None, (
        f"the log line guessed an id from a missing counter: {parsed['turn_id']!r}"
    )
    assert parsed["tool"] == "ReadFile"
    assert parsed["reason"] == reason
    assert parsed["allowed_set"] == sorted(allowed)

