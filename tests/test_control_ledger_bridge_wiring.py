"""Wiring tests: reading-mode transitions and operator pause/resume -> ledger.

Every assertion here reads the ledger back off disk: "the call did not raise"
is not evidence that a control decision was recorded.
"""
import json
import logging
import threading
import types

import pytest

import agent.control_ledger as control_ledger
from agent.core.agent import Agent
from agent.core.state import AgentState
from web_ui.backend import bridge


@pytest.fixture(autouse=True)
def _isolated_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path / "vault"))
    control_ledger.clear_sinks()
    yield
    control_ledger.clear_sinks()


def _ledger_lines(ws):
    path = control_ledger.ledger_path(ws)
    if not path.exists():
        return []
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _records(ws, kind=None):
    out = []
    for line in _ledger_lines(ws):
        entry = json.loads(line)
        if kind is None or entry.get("kind") == kind:
            out.append(entry)
    return out


class _State:
    """Minimal AgentState stand-in: the restriction/is-restricted pair."""

    def __init__(self):
        self.restriction_reason = None

    def restrict(self, reason):
        if self.restriction_reason is None:
            self.restriction_reason = reason
            return True
        return False

    def clear_restriction(self, reason, *, workspace_id=None, session_id=None,
                          actor=None):
        # Mirrors AgentState.clear_restriction's signature: the reading-mode
        # verbs now pass the ledger ids EXPLICITLY (state.py), so a double
        # that refuses them would fail a call production makes.
        self.release_ids = {"workspace_id": workspace_id,
                            "session_id": session_id, "actor": actor}
        if self.restriction_reason is None:
            return False
        if reason is not None and self.restriction_reason != reason:
            return False
        self.restriction_reason = None
        return True


def _agent_stub(session_id):
    return types.SimpleNamespace(
        state=_State(),
        session_id=session_id,
        _pause_requested=False,
        _pause_epoch=0,
        _pause_nudge_sent=False,
        _pause_winddown=False,
        _pause_winddown_turns=0,
        _resume_notice_pending=False,
    )


# ── B1: reading mode (agent/core/agent.py) ──────────────────────────────────
def test_b1_reading_mode_enter_leave_recorded():
    stub = _agent_stub("s-b1")
    with control_ledger.scope(workspace_id="ws-b1"):
        assert Agent.enter_reading_mode(stub, "pause") is True
        assert Agent.enter_reading_mode(stub, "pause") is False
        assert Agent.leave_reading_mode(stub, "pause") is True
        assert Agent.leave_reading_mode(stub, "pause") is False

    assert len(_ledger_lines("ws-b1")) == 4
    recs = _records("ws-b1")
    assert [r["kind"] for r in recs] == [
        "reading_mode_enter", "reading_mode_enter",
        "reading_mode_leave", "reading_mode_leave",
    ]
    assert [r["outcome"] for r in recs] == ["applied", "noop", "applied", "noop"]
    assert [r["reason"] for r in recs] == ["pause"] * 4
    assert [r["root"].rsplit(":", 1)[0] for r in recs] == ["agent/core/agent.py"] * 4
    assert [r["workspace_id"] for r in recs] == ["ws-b1"] * 4


# ── bridge stubs ────────────────────────────────────────────────────────────
class _Controller:
    def __init__(self):
        self.pauses = 0
        self.resumes = 0

    def pause(self):
        self.pauses += 1

    def resume(self):
        self.resumes += 1


class _OkThread:
    def __init__(self):
        self.pauses = 0
        self.resumes = 0

    def pause(self, manual_only=False):
        self.pauses += 1

    def resume(self):
        self.resumes += 1
        return True


class _BoomThread:
    def pause(self, manual_only=False):
        raise RuntimeError("boom")

    def resume(self):
        raise RuntimeError("boom")


class _RefuseThread:
    def pause(self, manual_only=False):
        pass

    def resume(self):
        return False


class _ForeignKeyThread:
    def pause(self, manual_only=False):
        raise AssertionError("worker of another session was paused")

    def resume(self):
        raise AssertionError("worker of another session was resumed")


def _install_registry(monkeypatch, registry):
    monkeypatch.setattr(bridge, "WORKER_BUS_AVAILABLE", True)
    monkeypatch.setattr(bridge, "_worker_registry", registry, raising=False)
    monkeypatch.setattr(bridge, "_registry_lock", threading.RLock(), raising=False)


# ── B2: pause() aggregate record ────────────────────────────────────────────
def test_b2_pause_records_aggregate(monkeypatch):
    _install_registry(monkeypatch, {
        ("s-b2", "w1", "i1"): _OkThread(),
        ("s-b2", "w2", "i2"): _BoomThread(),
        ("other", "w3", "i3"): _ForeignKeyThread(),
    })
    stub = types.SimpleNamespace(
        _controller=_Controller(), _session_id="s-b2",
        _workspace_id="ws-b2", _workspace_path=None,
    )

    bridge.WebAgentBridge.pause(stub)

    recs = _records("ws-b2")
    assert len(recs) == 1
    rec = recs[0]
    assert rec["kind"] == "pause"
    assert rec["target"] == "session:s-b2"
    assert rec["outcome"] == "applied"
    assert rec["session_id"] == "s-b2"
    assert rec["actor"] == "operator"
    assert rec["workspace_id"] == "ws-b2"
    assert rec["root"].rsplit(":", 1)[0] == "web_ui/backend/bridge.py"
    assert rec["extra"]["controller"] is True
    assert rec["extra"]["workers_paused"] == 1
    assert rec["extra"]["workers_failed"] == ["w2"]


# ── B3: resume() refusal is recorded as such ────────────────────────────────
def test_b3_resume_records_refusal(monkeypatch):
    _install_registry(monkeypatch, {
        ("s-b3", "w1", "i1"): _RefuseThread(),
        ("s-b3", "w2", "i2"): _OkThread(),
        ("other", "w3", "i3"): _ForeignKeyThread(),
    })
    stub = types.SimpleNamespace(
        _controller=_Controller(), _session_id="s-b3",
        _workspace_id="ws-b3", _workspace_path=None,
    )

    bridge.WebAgentBridge.resume(stub)

    recs = _records("ws-b3")
    assert len(recs) == 1
    rec = recs[0]
    assert rec["kind"] == "resume"
    assert rec["target"] == "session:s-b3"
    assert rec["outcome"] == "refused"
    assert rec["extra"]["workers_refused"] == ["w1"]
    assert rec["extra"]["workers_resumed"] == 1
    assert rec["extra"]["workers_failed"] == []


# ── B4: no workspace id -> nothing written, ERROR says so ───────────────────
class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


def test_b4_missing_workspace_drops_and_reports(monkeypatch):
    _install_registry(monkeypatch, {})
    stub = types.SimpleNamespace(
        _controller=_Controller(), _session_id="s-b4",
        _workspace_id=None, _workspace_path=None,
    )

    logger = logging.getLogger("agent.control_ledger")
    capture = _Capture()
    logger.addHandler(capture)
    try:
        bridge.WebAgentBridge.pause(stub)
    finally:
        logger.removeHandler(capture)

    assert _ledger_lines("s-b4") == []
    errors = [r for r in capture.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "no workspace_id" in errors[0].getMessage()
    assert "pause" in errors[0].getMessage()


# ── B5-B7: the reading-mode verbs name their ledger ids EXPLICITLY ───────────
#
# Defect #2, read off the ledger: the reading_mode_leave / restriction_release
# pair carried NO actor, and the release line was DROPPED outright (fail-closed
# "no workspace_id supplied") whenever the caller was not inside an ambient
# scope -- which is the normal case, because ``bridge.resume()``'s scope is a
# per-thread ContextVar and ``Controller.resume()`` also runs on the
# controller's OWN thread, where no scope exists.

def _agent_stub_ids(session_id, workspace_id):
    """The reading-mode stub, plus the session object the ids come from."""
    stub = _agent_stub(session_id)
    stub._session = types.SimpleNamespace(workspace_id=workspace_id)
    return stub


def test_b5_reading_mode_records_ids_without_any_scope():
    stub = _agent_stub_ids("s-b5", "ws-b5")

    assert Agent.enter_reading_mode(stub, "pause") is True
    assert Agent.leave_reading_mode(stub, "pause") is True

    recs = _records("ws-b5")
    assert [r["kind"] for r in recs] == [
        "reading_mode_enter", "reading_mode_leave",
    ]
    assert [r["outcome"] for r in recs] == ["applied", "applied"]
    assert [r["workspace_id"] for r in recs] == ["ws-b5"] * 2
    assert [r["session_id"] for r in recs] == ["s-b5"] * 2
    # No ambient actor anywhere: the verb attributes itself rather than
    # writing an unattributed control decision.
    assert [r["actor"] for r in recs] == ["system:reading_mode"] * 2
    # The release was handed the same ids explicitly (signature mirror in
    # _State.clear_restriction), which is what makes the ledger line
    # independent of the calling thread's scope.
    assert stub.state.release_ids == {"workspace_id": "ws-b5",
                                      "session_id": "s-b5",
                                      "actor": "system:reading_mode"}


def test_b6_reading_mode_inherits_the_operator_actor_from_the_scope():
    stub = _agent_stub_ids("s-b6", "ws-b6")

    with control_ledger.scope(workspace_id="ws-b6", session_id="s-b6",
                              actor="operator"):
        assert Agent.enter_reading_mode(stub, "pause") is True
        assert Agent.leave_reading_mode(stub, "pause") is True

    recs = _records("ws-b6")
    assert [r["kind"] for r in recs] == [
        "reading_mode_enter", "reading_mode_leave",
    ]
    # Inside a scope the operator attribution still wins: the system default
    # is a FALLBACK, never an override.
    assert [r["actor"] for r in recs] == ["operator"] * 2
    assert stub.state.release_ids["actor"] == "operator"


def test_b7_real_state_release_receipt_with_no_scope():
    """Defect #2 end to end: a REAL AgentState, no ambient scope at all."""
    stub = _agent_stub_ids("s-b7", "ws-b7")
    stub.state = AgentState(None)

    assert Agent.enter_reading_mode(stub, "pause") is True
    assert Agent.leave_reading_mode(stub, "pause") is True

    recs = _records("ws-b7")
    # NOTE: no ``restriction_set`` line here -- ``restrict()`` still takes its
    # ids from the ambient scope (a symmetric gap, not part of this fix), so
    # that one is dropped fail-closed while the three lines below are written.
    assert [r["kind"] for r in recs] == [
        "reading_mode_enter", "restriction_release", "reading_mode_leave",
    ]
    assert [r["outcome"] for r in recs] == ["applied"] * 3
    for rec in recs:
        assert rec["workspace_id"] == "ws-b7"
        assert rec["session_id"] == "s-b7"
        assert rec["actor"] == "system:reading_mode"
    assert stub.state.restriction_reason is None
