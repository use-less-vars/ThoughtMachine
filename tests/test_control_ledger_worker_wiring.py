"""Worker-level pause/resume receipts + explicit ids on reading-mode records."""
import json
import threading
import types

import pytest

import agent.control_ledger as control_ledger
from agent.core.agent import Agent
from tools.workspace import worker_thread as wt
from tools.workspace.worker_thread import WorkerThread


@pytest.fixture(autouse=True)
def _isolated_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path / "vault"))
    control_ledger.clear_sinks()
    yield
    control_ledger.clear_sinks()


def _records(ws):
    path = control_ledger.ledger_path(ws)
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


class _State:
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
        # verbs pass the ledger ids EXPLICITLY (agent/core/state.py).
        self.release_ids = {"workspace_id": workspace_id,
                            "session_id": session_id, "actor": actor}
        if self.restriction_reason is None:
            return False
        if reason is not None and self.restriction_reason != reason:
            return False
        self.restriction_reason = None
        return True


# ── K1: reading mode now carries the Agent's OWN ids (no ambient scope) ─────
def test_k1_reading_mode_carries_explicit_ids():
    stub = types.SimpleNamespace(
        state=_State(), session_id="s-k1",
        _session=types.SimpleNamespace(workspace_id="ws-k1"),
        _pause_requested=False, _pause_epoch=0, _pause_nudge_sent=False,
        _pause_winddown=False, _pause_winddown_turns=0, _resume_notice_pending=False,
    )

    assert Agent.enter_reading_mode(stub, "pause") is True
    assert Agent.leave_reading_mode(stub, "pause") is True

    recs = _records("ws-k1")
    assert len(recs) == 2
    assert [r["kind"] for r in recs] == ["reading_mode_enter", "reading_mode_leave"]
    assert [r["session_id"] for r in recs] == ["s-k1", "s-k1"]
    assert [r["workspace_id"] for r in recs] == ["ws-k1", "ws-k1"]


# ── Worker stubs ────────────────────────────────────────────────────────────
class _Job:
    """The minimum WorkerThread needs for resume()'s happy path."""

    def __init__(self, killed=False, manual_only_pause=True):
        self.worker_name = "w-k"
        self.session_id = "s-k"
        self.instance_id = 3
        self.workspace_id = "ws-k"
        self.status = "killed" if killed else "ready"
        self._stop_event = threading.Event()
        if killed:
            self._stop_event.set()
        self._park_event = threading.Event()
        self._park_event.set()
        # The PAUSE level is a SEPARATE signal (ITEM 3); _holding_park() reads both.
        self._pause_event = threading.Event()
        self._resume_event = threading.Event()
        self._manual_only_pause = manual_only_pause
        self._detach_requested = False
        self._detached_at = None
        self._agent = None
        self._worker_dir = "/tmp/nonexistent-worker-dir"
        self.detached_calls = []

    def _wlm_flag_enabled(self):
        return False

    def _next_control_seq(self):
        return 1

    def _fence(self):
        return "fence-token"

    def _set_detached_registration(self, flag):
        self.detached_calls.append(flag)

    def _write_status_file(self):
        return True


@pytest.fixture
def _no_channel(monkeypatch):
    monkeypatch.setattr(wt, "write_command", lambda *a, **k: None, raising=False)


# ── K2: success path -> applied ─────────────────────────────────────────────
def test_k2_worker_resume_success_records_applied(_no_channel):
    job = _Job()

    assert WorkerThread.resume(job) is True

    recs = _records("ws-k")
    assert len(recs) == 1
    rec = recs[0]
    assert rec["kind"] == "worker_resume"
    assert rec["target"] == "w-k"
    assert rec["outcome"] == "applied"
    assert rec["session_id"] == "s-k"
    assert rec["instance_id"] == 3
    assert rec["worker_name"] == "w-k"
    assert rec["workspace_id"] == "ws-k"
    assert rec["actor"] == "operator"
    assert rec["root"].rsplit(":", 1)[0] == "tools/workspace/worker_thread.py"
    assert rec["extra"]["status"] == "ready"


# ── K3: refusal -> refused AND the control return value is unchanged ────────
def test_k3_worker_resume_refused_records_and_still_returns_false(_no_channel):
    job = _Job(killed=True)

    assert WorkerThread.resume(job) is False

    recs = _records("ws-k")
    assert len(recs) == 1
    rec = recs[0]
    assert rec["kind"] == "worker_resume"
    assert rec["outcome"] == "refused"
    assert rec["extra"]["reason"] == "killed_or_stop_in_flight"
    assert rec["extra"]["status"] == "killed"
    assert rec["workspace_id"] == "ws-k"


# ── K4: every exit path records exactly one line ────────────────────────────
def test_k4_one_line_per_call_across_both_paths(_no_channel):
    calls = 0
    for killed, expected in ((False, True), (True, False), (False, True), (True, False)):
        job = _Job(killed=killed)
        assert WorkerThread.resume(job) is expected
        calls += 1

    recs = _records("ws-k")
    assert len(recs) == calls
    assert [r["outcome"] for r in recs] == ["applied", "refused", "applied", "refused"]


# ── K5: the dead-worker pause refusal records on a scope-less thread ─────────
#
# The refusal below sits ABOVE the ``scope(...)`` that pause() opens for its
# main path, so it took its ids from the ambient scope alone: called from a
# thread that had opened none, the line was DROPPED fail-closed for want of a
# workspace_id and the refused pause left no witness.
def test_k5_dead_worker_pause_refusal_records_without_any_scope(_no_channel):
    job = _Job()
    job.status = "killed"
    job._stop_event.set()

    assert WorkerThread.pause(job) is False

    recs = _records("ws-k")
    assert len(recs) == 1, f"the refusal left no line in the ledger: {recs!r}"
    rec = recs[0]
    assert rec["kind"] == "worker_pause"
    assert rec["target"] == "w-k"
    assert rec["outcome"] == "refused"
    assert rec["workspace_id"] == "ws-k"
    assert rec["session_id"] == "s-k"
    # An operator-owned pause (the job carries the manual flag) that is refused
    # still attributes to the operator, not to the system.
    assert rec["actor"] == "operator"
    assert rec["root"].rsplit(":", 1)[0] == "tools/workspace/worker_thread.py"
    assert rec["extra"]["reason"] == "dead"
    assert rec["extra"]["status"] == "killed"
