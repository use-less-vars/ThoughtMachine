"""Wiring receipts: ``agent/core/state.py`` writes to the control-plane ledger.

Hermetic in the same way as ``tests/test_control_ledger.py``: the vault root is
pointed at ``tmp_path`` through ``THOUGHTMACHINE_VAULT_ROOT`` (restored by
``monkeypatch`` on teardown) and the sink registry is emptied before and after
every test.

Every test asserts what was READ FROM THE LEDGER (a line count, a field value),
never merely "no exception raised": a wiring that silently stops recording must
turn these red.

Run with::

    python -m pytest tests/test_control_ledger_wiring.py -q
"""

from __future__ import annotations

import ast
import json
import logging
import re
import sys
from pathlib import Path

import pytest

import agent.control_ledger as control_ledger
from agent.core.state import AgentState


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


def _ledger_lines(workspace_id):
    """Every non-empty line of *workspace_id*'s ledger, oldest-first."""
    path = control_ledger.ledger_path(workspace_id)
    if not path.is_file():
        return []
    return [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _records(workspace_id, kind=None):
    """Parsed records of *workspace_id*, optionally filtered by *kind*."""
    out = [json.loads(ln) for ln in _ledger_lines(workspace_id)]
    if kind is not None:
        out = [r for r in out if r["kind"] == kind]
    return out


def _state():
    """A fresh, unrestricted AgentState (``config`` is its only required field)."""
    return AgentState(None)


#: Repo root, from this test file's own location -- the same anchor
#: ``agent.control_ledger`` uses, so a recorded root can be compared as text.
_REPO_ROOT = Path(__file__).resolve().parent.parent

#: The wired module, spelled the way a repo-relative root must spell it.
_STATE_REL = "agent/core/state.py"


def _assert_root_is_the_live_call_site(line, func_name, kind, outcome):
    """Assert *line*'s ``root`` is where that record's ``root_here()`` sits NOW.

    The expected value is derived from the source with ``ast``, never copied
    into this file: a hardcoded ``"agent/core/state.py:624"`` is true today and
    becomes a false accusation the first time the function is edited for an
    unrelated reason -- which is exactly the defect ``root_here()`` exists to
    remove, so the tests must not reintroduce it.
    """
    root = line["root"]
    path, _, raw_line = root.rpartition(":")
    assert path == _STATE_REL, f"root names {path!r}, expected {_STATE_REL!r} ({root!r})"
    recorded = int(raw_line)

    first, last, func = _function_span(_STATE_REL, func_name)
    assert first <= recorded <= last, (
        f"root {root!r} is outside {func_name}()'s body (lines {first}-{last}): "
        f"a stale literal rather than a live frame"
    )

    live_line = _root_here_call_line(func, kind, outcome=outcome)
    assert recorded == live_line, (
        f"recorded root {root!r} is not the root_here() call site for "
        f"{kind}/{outcome} (line {live_line})"
    )


# W1: the NON-OWNER release is refused AND witnessed -- it used to be silent.


def test_non_owner_release_is_refused_and_recorded(_isolated_ledger):
    state = _state()
    with control_ledger.scope(workspace_id="ws-w1"):
        assert state.restrict("token") is True
        assert state.clear_restriction("turn") is False

    releases = _records("ws-w1", "restriction_release")
    count = len(releases)
    assert count > 0, "the refusal left no witness in the ledger"
    assert count == 1, f"expected exactly one release line, got {count}: {releases!r}"
    line = releases[0]
    assert line["outcome"] == "refused", line
    assert line["extra"] == {"owner": "token", "requested": "turn"}, line["extra"]
    assert line["extra"]["owner"] == "token"
    assert line["reason"] == "turn"
    _assert_root_is_the_live_call_site(line, "clear_restriction",
                                       "restriction_release", "refused")
    assert line["workspace_id"] == "ws-w1"
    # The refusal changed nothing: the state is still restricted by its owner.
    assert state.restrictions_active is True
    assert state.restriction_reason == "token"


# W2: the owner release clears the restriction and is witnessed as applied.


def test_owner_release_is_applied_and_recorded(_isolated_ledger):
    state = _state()
    with control_ledger.scope(workspace_id="ws-w2"):
        assert state.restrict("token") is True
        assert state.clear_restriction("token") is True

    releases = _records("ws-w2", "restriction_release")
    count = len(releases)
    assert count > 0, "the successful release left no witness in the ledger"
    assert count == 1, f"expected exactly one release line, got {count}: {releases!r}"
    line = releases[0]
    assert line["outcome"] == "applied", line
    assert line["extra"] == {"was_active": True, "was_pending": False, "owner": "token"}
    _assert_root_is_the_live_call_site(line, "clear_restriction",
                                       "restriction_release", "applied")
    assert state.restrictions_active is False
    assert state.restriction_reason is None


# W3: an idle release records a noop -- silence is not an acceptable answer.


def test_idle_release_records_noop(_isolated_ledger):
    state = _state()
    with control_ledger.scope(workspace_id="ws-w3"):
        assert state.clear_restriction() is False

    releases = _records("ws-w3", "restriction_release")
    count = len(releases)
    assert count > 0, "the idle release left no witness in the ledger"
    assert count == 1, f"expected exactly one release line, got {count}: {releases!r}"
    line = releases[0]
    assert line["outcome"] == "noop", line
    assert line["extra"] == {"was_active": False, "was_pending": False,
                            "was_reason": None}, line["extra"]
    _assert_root_is_the_live_call_site(line, "clear_restriction",
                                       "restriction_release", "noop")


# W4: attribution comes from the scope; a missing actor WARNS once per kind and
# still writes the line (weak evidence, never a dropped line).


def test_restrict_takes_actor_from_scope_then_warns_once_without_it(
        _isolated_ledger, caplog):
    state = _state()
    caplog.set_level(logging.WARNING, logger="agent.control_ledger")
    control_ledger._actor_warned_kinds.clear()

    with control_ledger.scope(workspace_id="ws-a", actor="operator"):
        assert state.restrict("pause") is True

    scoped = _records("ws-a", "restriction_set")
    count = len(scoped)
    assert count > 0, "restrict() wrote nothing to the ledger"
    assert count == 1, f"expected exactly one set line, got {count}: {scoped!r}"
    assert scoped[0]["actor"] == "operator", scoped[0]
    assert scoped[0]["outcome"] == "applied", scoped[0]
    assert scoped[0]["reason"] == "pause", scoped[0]
    _assert_root_is_the_live_call_site(scoped[0], "restrict",
                                       "restriction_set", "applied")

    # No scope, no actor: the line is STILL WRITTEN, with actor=None, and the
    # loss of attribution is WARNED about -- once per kind, not once per record.
    rec = control_ledger.record("noop_kind", workspace_id="ws-b",
                                root="tests/test_control_ledger_wiring.py:1")
    assert rec is not None, "an unattributed record was dropped (it must not be)"
    assert rec["actor"] is None
    written = _records("ws-b", "noop_kind")
    assert len(written) == 1, written
    assert written[0]["actor"] is None
    warnings = [r for r in caplog.records
                if r.name == "agent.control_ledger" and r.levelno == logging.WARNING]
    assert len(warnings) == 1, f"expected one warn-once actor warning, got {warnings!r}"

    control_ledger.record("noop_kind", workspace_id="ws-b",
                          root="tests/test_control_ledger_wiring.py:1")
    warnings_again = [r for r in caplog.records
                      if r.name == "agent.control_ledger" and r.levelno == logging.WARNING]
    assert len(warnings_again) == 1, "the actor warning is not once-per-kind"
    assert len(_records("ws-b", "noop_kind")) == 2, "the second line was not written"


# W4b: THE RESUME PATH -- a release that runs where NO ambient scope exists.
#
# This is the operator's defect read off the log: ``refusing to record
# kind='restriction_release' -- no workspace_id supplied (missing scope=None)``.
# The three release sites used to take their ids from the ambient scope ALONE,
# so a release on a thread that had opened none (Controller.resume() on its own
# thread, a worker's implicit unpause) dropped the line and left only an ERROR.
# The ids are now explicit arguments, which no thread boundary can take away.


def test_w8_release_records_explicit_ids_with_no_ambient_scope(
        _isolated_ledger, caplog):
    caplog.set_level(logging.ERROR, logger="agent.control_ledger")
    state = _state()

    # 1. idle -> noop, with no scope anywhere.
    assert state.clear_restriction("pause", workspace_id="ws-w8",
                                   session_id="s-w8",
                                   actor="system:reading_mode") is False
    # 2. non-owner -> refused.  The restriction is taken INSIDE a scope (as the
    #    pause side does) and released OUTSIDE it, as a resume on another
    #    thread does.
    with control_ledger.scope(workspace_id="ws-w8", actor="operator"):
        assert state.restrict("token") is True
    assert state.clear_restriction("pause", workspace_id="ws-w8",
                                   session_id="s-w8",
                                   actor="system:reading_mode") is False
    # 3. owner -> applied.
    assert state.clear_restriction("token", workspace_id="ws-w8",
                                   session_id="s-w8",
                                   actor="system:reading_mode") is True

    releases = _records("ws-w8", "restriction_release")
    count = len(releases)
    assert count > 0, "the scope-less releases left no witness in the ledger"
    assert count == 3, f"expected three release lines, got {count}: {releases!r}"
    assert [r["outcome"] for r in releases] == ["noop", "refused", "applied"]
    assert [r["workspace_id"] for r in releases] == ["ws-w8"] * 3
    assert [r["session_id"] for r in releases] == ["s-w8"] * 3
    assert [r["actor"] for r in releases] == ["system:reading_mode"] * 3
    for line in releases:
        _assert_root_is_the_live_call_site(line, "clear_restriction",
                                           "restriction_release", line["outcome"])

    # Nothing was dropped: the fail-closed ERROR is for a record that HAS no
    # workspace anywhere, and these three all named one.
    errors = [r for r in caplog.records
              if r.name == "agent.control_ledger" and r.levelno == logging.ERROR]
    assert errors == [], f"a release that named its workspace still logged ERROR: {errors!r}"


# W5: the fail-closed workspace rule is UNCHANGED -- no workspace, no line.


def test_missing_workspace_drops_the_line_and_stays_an_error(
        _isolated_ledger, caplog):
    caplog.set_level(logging.ERROR, logger="agent.control_ledger")
    state = _state()

    assert state.restrict("token") is True          # records nothing: no scope
    assert state.clear_restriction("token") is True  # likewise
    assert control_ledger.record("pause", actor="operator") is None

    errors = [r for r in caplog.records
              if r.name == "agent.control_ledger" and r.levelno == logging.ERROR]
    assert len(errors) == 3, f"expected one ERROR per dropped record, got {errors!r}"

    root = _isolated_ledger
    files = list(root.rglob("*.jsonl")) if root.exists() else []
    dirs = list(root.rglob("control")) if root.exists() else []
    assert len(files) == 0, f"a ledger file was created without a workspace: {files}"
    assert len(dirs) == 0, f"a ledger directory was created without a workspace: {dirs}"


# W7a: root_here() answers with the CALLER's own line -- a number it was never
# told.  The expected value is captured from the interpreter, so this fails for
# any other number, not merely for the wrong shape.


def test_w7a_root_here_reports_the_callers_own_line():
    expected_line = sys._getframe().f_lineno + 1
    root = control_ledger.root_here()

    assert re.match(r"^.+:\d+$", root), f"root_here() did not return file:line: {root!r}"
    path, _, raw_line = root.rpartition(":")
    assert path == "tests/test_control_ledger_wiring.py", (
        f"root_here() should be repo-relative for a caller in the repo: {root!r}"
    )
    assert int(raw_line) == expected_line, (
        f"root_here() said {root}, but the call is on line {expected_line}"
    )


# W7b: THE RECEIPT THAT MATTERS -- the restriction_set root names a line INSIDE
# restrict(), computed from the source at test time rather than copied from the
# file.  A literal that drifts out of the function fails here; because the
# expected line is also read out of the AST, a re-introduced literal fails even
# while it still happens to sit inside the span.


def _function_span(rel_path, func_name):
    """``(first body line, last line, FunctionDef node)`` for *func_name*."""
    tree = ast.parse((_REPO_ROOT / rel_path).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            return node.body[0].lineno, node.end_lineno, node
    raise AssertionError(f"{func_name}() not found in {rel_path}")


def _root_here_call_line(func_node, kind, outcome=None):
    """Line of the ``root_here()`` call feeding this function's record(*kind*).

    ``restriction_release`` has three call sites in one function, so *outcome*
    disambiguates them by the record's own ``outcome=`` keyword.  Omitted, the
    first matching call is used (enough when a kind has a single site).
    """
    for node in ast.walk(func_node):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "record"):
            continue
        keywords = {kw.arg: kw.value for kw in node.keywords}
        kind_node = node.args[0] if node.args else keywords.get("kind")
        if not (isinstance(kind_node, ast.Constant) and kind_node.value == kind):
            continue
        if outcome is not None:
            # Skip only a site that CANNOT produce this outcome.  A computed
            # outcome ("noop" if already else "applied") is kept: this test
            # cannot disprove it, and one kind with one call site is already
            # unambiguous.
            outcome_node = keywords.get("outcome")
            if (isinstance(outcome_node, ast.Constant)
                    and outcome_node.value != outcome):
                continue
        root_value = keywords.get("root")
        assert root_value is not None, f"record({kind!r}) passes no root="
        assert (isinstance(root_value, ast.Call)
                and getattr(root_value.func, "id", None) == "root_here"), (
            f"record({kind!r}) does not take its root from root_here(): "
            f"{ast.dump(root_value)}"
        )
        return root_value.lineno
    raise AssertionError(f"no record({kind!r}) call found")


def test_w7b_restriction_set_root_is_the_live_call_site(_isolated_ledger):
    state = _state()
    with control_ledger.scope(workspace_id="ws-w7b"):
        assert state.restrict("token") is True

    sets = _records("ws-w7b", "restriction_set")
    count = len(sets)
    assert count > 0, "restrict() left no witness in the ledger"
    assert count == 1, f"expected exactly one set line, got {count}: {sets!r}"

    root = sets[0]["root"]
    path, _, raw_line = root.rpartition(":")
    assert path == _STATE_REL, f"root names {path!r}, expected {_STATE_REL!r} ({root!r})"
    recorded = int(raw_line)

    first, last, func = _function_span(_STATE_REL, "restrict")
    assert first <= recorded <= last, (
        f"root {root!r} is outside restrict()'s body (lines {first}-{last}): "
        f"a stale literal rather than a live frame"
    )

    # Inside the span is not enough on its own: the number must be the very
    # line the root_here() call sits on, which only the live frame can produce.
    live_line = _root_here_call_line(func, "restriction_set")
    assert recorded == live_line, (
        f"recorded root {root!r} is not the root_here() call site (line {live_line})"
    )
