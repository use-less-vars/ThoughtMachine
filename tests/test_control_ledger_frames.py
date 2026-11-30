"""Frames: a ledger record becomes ONE ``control_event`` frame for its session.

Hermetic like ``tests/test_control_ledger_wiring.py``: the vault root points at
``tmp_path`` through ``THOUGHTMACHINE_VAULT_ROOT`` (restored by ``monkeypatch``)
and both registries -- the ledger's sinks and the live tab bridges -- are reset
before and after every test.

The bridges here are fakes registered into the REAL registry the sink reads
(``web_ui.backend.event_forwarder._active_tab_bridges``), carrying the two
attributes a live ``WebAgentBridge`` exposes: ``_session_id`` and ``_forwarder``
(with the measured ``broadcast(session_id, event_type, data)`` signature).

Every test asserts a count it READ BACK (frames emitted, ledger lines on disk),
never merely "it did not raise".

Run with::

    python -m pytest tests/test_control_ledger_frames.py -q
"""

from __future__ import annotations

import json

import pytest

import agent.control_ledger as control_ledger
from web_ui.backend import event_forwarder
from web_ui.backend import control_event_sink


@pytest.fixture(autouse=True)
def _isolated_ledger_and_tabs(tmp_path, monkeypatch):
    """A private vault, zero ledger sinks, and a restored live-tab registry."""
    vault = tmp_path / "vault"
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))

    registry = event_forwarder._active_tab_bridges
    snapshot = set(registry)

    control_ledger.clear_sinks()
    control_event_sink._reset_for_tests()
    registry.clear()
    try:
        yield vault
    finally:
        registry.clear()
        registry.update(snapshot)
        control_event_sink._reset_for_tests()
        control_ledger.clear_sinks()


class _FrameForwarder:
    """Stand-in for ``EventForwarder``: records exactly what it was handed."""

    def __init__(self, raises: bool = False) -> None:
        self.calls: list[dict] = []
        self.raises = raises

    def broadcast(self, session_id, event_type, data):
        if self.raises:
            raise RuntimeError("forwarder boom")
        self.calls.append(
            {
                "session_id": session_id,
                "event_type": event_type,
                # The frame the callback would serialise to the socket.
                "frame": {"type": event_type, **data},
            }
        )


class _Bridge:
    """A live-bridge stand-in carrying the two measured attributes.

    A plain object (not ``SimpleNamespace``): the live registry is a ``set``, so
    the bridge must be hashable by identity, exactly like a real
    ``WebAgentBridge``.
    """

    def __init__(self, session_id, forwarder) -> None:
        self._session_id = session_id
        self._forwarder = forwarder


def _bridge(session_id, forwarder):
    return _Bridge(session_id, forwarder)


def _register(*bridges):
    event_forwarder._active_tab_bridges.update(bridges)
    return bridges


def _frames(forwarder):
    """Only the ``control_event`` calls this forwarder received."""
    return [c for c in forwarder.calls if c["event_type"] == "control_event"]


def _ledger_lines(workspace_id):
    path = control_ledger.ledger_path(workspace_id)
    if not path.is_file():
        return []
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _record(kind="pause", **kwargs):
    kwargs.setdefault("actor", "operator")
    kwargs.setdefault("outcome", "applied")
    kwargs.setdefault("root", control_ledger.root_here())
    return control_ledger.record(kind, **kwargs)


# ── F1: one record -> exactly one frame, on the bridge that owns the session ──


def test_f1_record_reaches_its_own_bridge_once_with_kind_and_root():
    mine = _FrameForwarder()
    other = _FrameForwarder()
    _register(_bridge("s-f1", mine), _bridge("s-other", other))
    assert control_event_sink.install() is True

    rec = _record("pause", session_id="s-f1", workspace_id="ws-f1")
    assert rec is not None, "the ledger did not append the record"

    count = len(mine.calls)
    assert count == 1, f"expected exactly one frame, got {count}: {mine.calls!r}"
    call = mine.calls[0]
    assert call["event_type"] == "control_event", call
    assert call["session_id"] == "s-f1", call
    assert call["frame"]["type"] == "control_event", call["frame"]
    payload = call["frame"]["record"]
    assert payload is not None, call["frame"]
    assert payload["kind"] == "pause", payload
    assert payload["root"] == rec["root"], (payload["root"], rec["root"])
    assert payload["root"].startswith("tests/test_control_ledger_frames.py:"), payload["root"]

    # The other session's tab heard nothing.
    assert len(other.calls) == 0, other.calls


# ── F2: the idempotency receipt -- a second install() must not double frames ──


def test_f2_installing_twice_still_emits_exactly_one_frame():
    mine = _FrameForwarder()
    _register(_bridge("s-f2", mine))

    assert control_event_sink.install() is True, "the first install did not install"
    assert control_event_sink.install() is False, "the second install returned True"

    # One registration, not two: the sink list holds our callback exactly once.
    sinks = control_ledger._sinks
    registered = sum(1 for s in list(sinks) if s is control_event_sink._on_record)
    assert registered == 1, f"our sink is registered {registered} time(s): {sinks!r}"

    rec = _record("resume", session_id="s-f2", workspace_id="ws-f2")
    assert rec is not None

    count = len(mine.calls)
    assert count == 1, f"expected exactly one frame after two installs, got {count}: {mine.calls!r}"


# ── F3: no owning bridge (or no session_id) -> zero frames, line still written ─


def test_f3_record_without_a_live_bridge_is_dropped_but_still_appended():
    mine = _FrameForwarder()
    _register(_bridge("s-live", mine))
    assert control_event_sink.install() is True

    # (a) a session_id no live bridge owns.
    rec = _record("pause", session_id="s-nobody", workspace_id="ws-f3")
    assert rec is not None, "the record for an unowned session was not appended"
    assert len(mine.calls) == 0, f"a stray frame was delivered: {mine.calls!r}"
    lines = _ledger_lines("ws-f3")
    assert len(lines) == 1, f"expected the ledger line to exist, got {lines!r}"
    assert json.loads(lines[0])["session_id"] == "s-nobody", lines[0]

    # (b) a record with no session_id at all.
    rec_no_session = _record("stop", workspace_id="ws-f3")
    assert rec_no_session is not None, "the session-less record was not appended"
    assert len(mine.calls) == 0, f"a session-less record produced a frame: {mine.calls!r}"
    lines = _ledger_lines("ws-f3")
    assert len(lines) == 2, f"expected two ledger lines, got {len(lines)}: {lines!r}"


# ── F4: two sessions -> each record goes to its own session only ──────────────


def test_f4_two_sessions_do_not_cross_deliver():
    a = _FrameForwarder()
    b = _FrameForwarder()
    _register(_bridge("s-a", a), _bridge("s-b", b))
    assert control_event_sink.install() is True

    rec_a = _record("pause", session_id="s-a", workspace_id="ws-f4")
    rec_b = _record("resume", session_id="s-b", workspace_id="ws-f4")
    assert rec_a is not None and rec_b is not None

    count_a, count_b = len(a.calls), len(b.calls)
    assert count_a == 1, f"session A got {count_a} frames: {a.calls!r}"
    assert count_b == 1, f"session B got {count_b} frames: {b.calls!r}"

    assert [c["frame"]["record"]["session_id"] for c in a.calls] == ["s-a"], a.calls
    assert [c["frame"]["record"]["session_id"] for c in b.calls] == ["s-b"], b.calls
    assert [c["frame"]["record"]["kind"] for c in a.calls] == ["pause"], a.calls
    assert [c["frame"]["record"]["kind"] for c in b.calls] == ["resume"], b.calls


# ── F5: one raising forwarder must not cost the other bridge its frame ───────


def test_f5_raising_forwarder_does_not_stop_the_other_bridge():
    broken = _FrameForwarder(raises=True)
    healthy = _FrameForwarder()
    _register(_bridge("s-f5", broken), _bridge("s-f5", healthy))
    assert control_event_sink.install() is True

    rec = _record("pause", session_id="s-f5", workspace_id="ws-f5")
    assert rec is not None, "the record was not appended"

    count = len(_frames(healthy))
    assert count == 1, f"the healthy bridge got {count} frames: {healthy.calls!r}"
    assert healthy.calls[0]["frame"]["record"]["kind"] == "pause", healthy.calls[0]
    # The raising bridge recorded nothing (it raised before recording), and the
    # record itself survives both the raise and the fan-out.
    assert len(broken.calls) == 0, broken.calls
    assert len(_ledger_lines("ws-f5")) == 1, _ledger_lines("ws-f5")
