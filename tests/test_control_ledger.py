"""Receipts for ``agent/control_ledger.py`` (control-plane ledger, build step 1).

Hermetic: the vault root is pointed at ``tmp_path`` through
``THOUGHTMACHINE_VAULT_ROOT`` (restored by ``monkeypatch`` on teardown) and the
sink registry is emptied before and after every test, so no test can observe
another's ledgers or observers.

Run with::

    python -m pytest tests/test_control_ledger.py -q
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone

import pytest

import agent.control_ledger as control_ledger


@pytest.fixture(autouse=True)
def _isolated_ledger(tmp_path, monkeypatch):
    """A private vault under *tmp_path*, with zero sinks registered.

    ``monkeypatch.setenv`` restores the previous ``THOUGHTMACHINE_VAULT_ROOT``
    (absent, as the root conftest leaves it) at teardown, so the next test --
    and any module imported later -- resolves the real/hermetic vault again.
    """
    vault = tmp_path / "vault"
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))
    control_ledger.clear_sinks()
    try:
        yield vault
    finally:
        control_ledger.clear_sinks()


def _lines(path):
    """Non-empty lines of *path*."""
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _ledger_records(caplog, level):
    """Records emitted by this module at *level*."""
    return [
        r for r in caplog.records
        if r.name == "agent.control_ledger" and r.levelno == level
    ]


# ── T1: the receipt contains what an auditor needs, in exactly one line ───────


def test_record_writes_one_line_with_required_fields(_isolated_ledger):
    rec = control_ledger.record(
        "pause",
        actor="agent:session:t1",
        target="worker-1",
        reason="operator pressed pause",
        root="agent/core/agent.py:120",
        outcome="applied",
        session_id="sess-t1",
        workspace_id="ws-t1",
        worker_name="worker-1",
        instance_id="inst-t1",
    )
    assert rec is not None, "record() returned None for a fully scoped call"

    required = {
        "kind", "actor", "ts", "ts_epoch", "v", "session_id", "workspace_id",
        "outcome", "root",
    }
    assert not (required - set(rec)), f"missing fields: {sorted(required - set(rec))}"
    assert rec["kind"] == "pause"
    assert rec["actor"] == "agent:session:t1"
    assert rec["root"] == "agent/core/agent.py:120"
    assert rec["outcome"] == "applied"
    assert rec["session_id"] == "sess-t1"
    assert rec["workspace_id"] == "ws-t1"
    assert rec["v"] == control_ledger.SCHEMA_VERSION == 1

    # ``ts`` is ISO-8601 UTC and ``ts_epoch`` is the same instant as a float.
    assert rec["ts"].endswith("Z"), rec["ts"]
    parsed = datetime.fromisoformat(rec["ts"].replace("Z", "+00:00"))
    assert parsed.tzinfo is not None and parsed.utcoffset().total_seconds() == 0
    assert isinstance(rec["ts_epoch"], float)
    assert abs(parsed.timestamp() - rec["ts_epoch"]) < 1.0

    path = control_ledger.ledger_path("ws-t1")
    assert path.parent == _isolated_ledger / "workspaces" / "ws-t1" / "control"
    assert path.name.startswith("control-") and path.suffix == ".jsonl"
    assert path.is_file(), f"no ledger file at {path}"

    lines = _lines(path)
    count = len(lines)
    assert count > 0, "the ledger file was written but is empty"
    assert count == 1, f"expected exactly one line, got {count}: {lines!r}"

    # Round-trip: the returned dict is exactly what is on disk, with keys
    # sorted (stable, diffable layout).
    on_disk = json.loads(lines[0])
    assert on_disk == rec
    assert lines[0] == json.dumps(rec, sort_keys=True, ensure_ascii=False, default=str)


# ── T2 (F4): workspace isolation -- write side AND read side ─────────────────


def test_reads_are_workspace_isolated(_isolated_ledger):
    rec_a = control_ledger.record(
        "pause", actor="agent:a", target="worker-a", reason="MARKER-A",
        root="a.py:1", workspace_id="ws-a",
    )
    rec_b = control_ledger.record(
        "resume", actor="agent:b", target="worker-b", reason="MARKER-B",
        root="b.py:2", workspace_id="ws-b",
    )
    assert rec_a is not None and rec_b is not None

    seen_a = control_ledger.read_recent("ws-a")
    seen_b = control_ledger.read_recent("ws-b")
    assert seen_a == [rec_a], seen_a
    assert seen_b == [rec_b], seen_b
    assert rec_b not in seen_a
    assert rec_a not in seen_b
    assert "MARKER-B" not in json.dumps(seen_a)
    assert "MARKER-A" not in json.dumps(seen_b)

    # ...and A's record does not appear anywhere under B's directory either.
    dir_b = control_ledger.ledger_dir("ws-b")
    assert dir_b == _isolated_ledger / "workspaces" / "ws-b" / "control"
    under_b = "\n".join(
        p.read_text(encoding="utf-8") for p in dir_b.rglob("*") if p.is_file()
    )
    assert "MARKER-B" in under_b
    assert "MARKER-A" not in under_b


# ── T3: fail-closed scope -- no scope, no record, no file, loud ERROR ────────


@pytest.mark.parametrize("scope", [None, "", "   "], ids=["none", "empty", "blank"])
def test_missing_workspace_id_fails_closed(_isolated_ledger, caplog, scope):
    with caplog.at_level(logging.ERROR, logger="agent.control_ledger"):
        rec = control_ledger.record(
            "stop", actor="agent:t3", reason="no scope", root="c.py:3",
            workspace_id=scope,
        )

    assert rec is None, "record() must return None when the scope is missing"

    # Fail-closed: NOTHING was written anywhere under the vault -- in
    # particular no global/fallback file.
    written = (
        sorted(str(p) for p in _isolated_ledger.rglob("*"))
        if _isolated_ledger.exists()
        else []
    )
    assert written == [], f"fail-closed violated, files written: {written}"

    errors = _ledger_records(caplog, logging.ERROR)
    assert errors, f"no ERROR logged; got {[r.getMessage() for r in caplog.records]!r}"
    assert any("workspace_id" in r.getMessage() for r in errors), (
        f"ERROR does not name the missing scope: {[r.getMessage() for r in errors]!r}"
    )


# ── T4: sink discipline -- a bad sink is isolated, the record survives ───────


def test_raising_sink_does_not_block_other_sinks(_isolated_ledger, caplog):
    delivered = []

    def boom(entry):
        raise RuntimeError("sink exploded")

    def good(entry):
        delivered.append(entry)

    control_ledger.register_sink(boom)   # registered first: proves the order
    control_ledger.register_sink(good)

    with caplog.at_level(logging.WARNING, logger="agent.control_ledger"):
        rec = control_ledger.record(
            "stop", actor="agent:t4", target="worker-4", outcome="applied",
            root="d.py:4", workspace_id="ws-t4",
        )

    assert rec is not None, "a raising sink must not change record()'s result"
    assert delivered == [rec], "the second sink did not receive the record"

    warnings = _ledger_records(caplog, logging.WARNING)
    assert warnings, "a raising sink must log a WARNING"
    assert any("sink exploded" in r.getMessage() for r in warnings), (
        f"WARNING does not carry the sink's exception: "
        f"{[r.getMessage() for r in warnings]!r}"
    )

    # Sinks run AFTER the append: the line is already on disk.
    assert len(_lines(control_ledger.ledger_path("ws-t4"))) == 1


# ── T4b: a sink that installed itself can stand down ────────────────────────


def test_unregister_sink_removes_only_that_sink(_isolated_ledger):
    """``unregister_sink`` is the inverse of ``register_sink``, and idempotent.

    A process-wide install that could not be undone would leak a SECOND
    registration of the same callback across a reload (or a test boundary),
    and every later record would be delivered to it twice.
    """
    delivered = []
    other = []

    def collector(entry):
        delivered.append(entry)

    def bystander(entry):
        other.append(entry)

    control_ledger.register_sink(collector)
    control_ledger.register_sink(bystander)

    first = control_ledger.record(
        "pause", actor="agent:t4b", outcome="applied", root="d.py:5",
        workspace_id="ws-t4b",
    )
    assert first is not None
    assert delivered == [first], f"expected exactly 1 delivery, got {len(delivered)}"
    assert other == [first]

    # Registered -> removed, and the removal is REPORTED.
    assert control_ledger.unregister_sink(collector) is True

    second = control_ledger.record(
        "resume", actor="agent:t4b", outcome="applied", root="d.py:6",
        workspace_id="ws-t4b",
    )
    assert second is not None
    assert delivered == [first], (
        f"the unregistered sink still received a record: {len(delivered)} "
        f"delivery(ies): {delivered!r}"
    )
    # ...and only THAT sink stood down: the registry is not cleared.
    assert other == [first, second], other

    # Not registered -> False.  A second uninstall is a no-op, not an error.
    assert control_ledger.unregister_sink(collector) is False

    # A non-callable is refused the same way register_sink refuses it, and the
    # refusal changes nothing: the remaining sink still gets the next record.
    with pytest.raises(TypeError):
        control_ledger.unregister_sink("nope")
    third = control_ledger.record(
        "stop", actor="agent:t4b", outcome="applied", root="d.py:7",
        workspace_id="ws-t4b",
    )
    assert third is not None
    assert other == [first, second, third], other


# ── T5: day rollover -- two days, two files ─────────────────────────────────


def test_day_rollover_splits_records_across_files(_isolated_ledger, monkeypatch):
    """Two records on different UTC days land in two different files.

    ``record()`` takes no ``when``: its day comes from the clock, so the clock
    is pinned here (``_utcnow`` is this module's own rollover seam) and
    ``ledger_path(when=...)`` is asserted to agree with what was written.
    """
    day1 = datetime(2026, 1, 15, 23, 59, 59, tzinfo=timezone.utc)
    day2 = datetime(2026, 1, 16, 0, 0, 1, tzinfo=timezone.utc)

    monkeypatch.setattr(control_ledger, "_utcnow", lambda: day1)
    first = control_ledger.record(
        "pause", actor="agent:t5", reason="before midnight", root="e.py:5",
        workspace_id="ws-t5",
    )
    monkeypatch.setattr(control_ledger, "_utcnow", lambda: day2)
    second = control_ledger.record(
        "resume", actor="agent:t5", reason="after midnight", root="e.py:6",
        workspace_id="ws-t5",
    )
    assert first is not None and second is not None

    path1 = control_ledger.ledger_path("ws-t5", when=day1)
    path2 = control_ledger.ledger_path("ws-t5", when=day2)
    assert path1 != path2
    assert path1.name == "control-20260115.jsonl"
    assert path2.name == "control-20260116.jsonl"
    assert path1.parent == path2.parent == control_ledger.ledger_dir("ws-t5")
    assert path1.is_file() and path2.is_file()

    assert [json.loads(ln)["reason"] for ln in _lines(path1)] == ["before midnight"]
    assert [json.loads(ln)["reason"] for ln in _lines(path2)] == ["after midnight"]
    assert first["ts"].startswith("2026-01-15")
    assert second["ts"].startswith("2026-01-16")


# ── S1: the ambient scope supplies the fields -- no explicit args needed ──────


def test_scope_supplies_workspace_and_session(_isolated_ledger):
    with control_ledger.scope(workspace_id="ws1", session_id="s1"):
        rec = control_ledger.record("pause", actor="x", root="s1.py:1")

    assert rec is not None, "record() refused a call scoped only by the ambient scope"
    assert rec["workspace_id"] == "ws1"
    assert rec["session_id"] == "s1"

    path = control_ledger.ledger_path("ws1")
    assert path.is_file(), f"no ledger file at {path}"
    assert json.loads(_lines(path)[0]) == rec


# ── S2: an explicit argument BEATS the scope ────────────────────────────────


def test_explicit_argument_beats_scope(_isolated_ledger):
    with control_ledger.scope(workspace_id="ws1", session_id="s1"):
        rec = control_ledger.record(
            "stop", actor="x", root="s2.py:1",
            workspace_id="ws2", session_id="s2",
        )

    assert rec is not None
    assert rec["workspace_id"] == "ws2", "the ambient scope overrode the explicit argument"
    assert rec["session_id"] == "s2"
    assert control_ledger.read_recent("ws2") == [rec]
    assert control_ledger.read_recent("ws1") == []
    assert not control_ledger.ledger_path("ws1").exists()


# ── S3: nesting merges, then restores the enclosing scope EXACTLY ───────────


def test_nested_scope_restores_previous_scope(_isolated_ledger):
    with control_ledger.scope(workspace_id="ws1", session_id="a"):
        with control_ledger.scope(session_id="b"):
            assert control_ledger.current_scope()["session_id"] == "b"
            inner = control_ledger.record("pause", actor="x", root="s3.py:1")

        assert control_ledger.current_scope() == {
            "workspace_id": "ws1", "session_id": "a",
        }, f"scope not restored after the inner block: {control_ledger.current_scope()!r}"
        outer = control_ledger.record("resume", actor="x", root="s3.py:2")

    assert inner["session_id"] == "b"
    assert outer["session_id"] == "a"
    assert control_ledger.current_scope() == {}


# ── S4: the plumbing did NOT weaken fail-closed ─────────────────────────────


def test_no_scope_and_no_arguments_still_fails_closed(_isolated_ledger, caplog):
    assert control_ledger.current_scope() == {}, "a previous test leaked its scope"

    with caplog.at_level(logging.ERROR, logger="agent.control_ledger"):
        rec = control_ledger.record(
            "stop", actor="agent:s4", reason="no scope at all", root="s4.py:1",
        )

    assert rec is None, "record() must return None when neither args nor scope scope it"
    written = (
        sorted(str(p) for p in _isolated_ledger.rglob("*"))
        if _isolated_ledger.exists()
        else []
    )
    assert written == [], f"fail-closed violated, files written: {written}"

    errors = _ledger_records(caplog, logging.ERROR)
    assert any("workspace_id" in r.getMessage() for r in errors), (
        f"ERROR does not name the missing scope: {[r.getMessage() for r in errors]!r}"
    )


# ── S5: THREAD ISOLATION -- the scope is NOT inherited by a new thread ──────


def test_scope_is_not_shared_with_a_new_thread(_isolated_ledger, caplog):
    """A child thread must start with an EMPTY scope (this is why a ContextVar).

    With a module-level dict the child would read ``parent`` and write its
    record into the parent's ledger -- one thread's (or worker's) decisions
    filed under another's workspace, the F4 isolation failure.
    """
    observed = {}

    def child():
        observed["scope"] = control_ledger.current_scope()
        observed["record"] = control_ledger.record(
            "stop", actor="child-thread", reason="no scope of my own", root="s5.py:1",
        )

    with control_ledger.scope(workspace_id="parent", session_id="s-parent"):
        assert control_ledger.current_scope()["workspace_id"] == "parent"
        with caplog.at_level(logging.ERROR, logger="agent.control_ledger"):
            thread = threading.Thread(target=child, name="scope-s5")
            thread.start()
            thread.join(10)
        assert not thread.is_alive(), "the child thread did not finish"

    assert observed["scope"] == {}, (
        f"the child thread inherited the parent's scope: {observed['scope']!r}"
    )
    assert observed["record"] is None, (
        "the child thread's record was written although it set no scope of its own"
    )
    assert not control_ledger.ledger_path("parent").exists(), (
        "the child's record landed in the parent's ledger"
    )
    assert control_ledger.read_recent("parent") == []
    assert any(
        "workspace_id" in r.getMessage()
        for r in _ledger_records(caplog, logging.ERROR)
    ), "the refused child record did not log the missing-scope ERROR"
