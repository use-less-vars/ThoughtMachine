# tests/test_kill_scope_excludes_detached.py
"""The kill switch stops the exec's SESSION, not every process it ever forked (D8).

The bug this file pins
----------------------
``infra/container_exec_kill.kill_exec`` collects the descendant set from the
``/proc/*/stat`` PPID links and signals it, leaves first.  PPID is not the
lifecycle: a child that calls ``setsid`` KEEPS its parent and leaves the exec's
SESSION.  That is exactly how a command deliberately hands a process over -- a
dev server, a watcher, a database started for the rest of the run -- so the
switch was killing work the exec was asked to leave running, and then reporting
a tree killed that was in fact two unrelated lifecycles.

The fix draws the boundary at the session id, read from ``/proc/<pid>/stat``
field 6, which is the ONE field ``setsid`` changes:

* a member still in the exec's session is signalled exactly as before;
* a member in a different session is NOT signalled, and is listed in the
  receipt's ``skipped`` (named by :data:`REASON_SKIPPED_DETACHED`) so the
  decision is visible rather than silent;
* ``survivors`` keeps its meaning -- "still alive AND still ours to stop" -- so
  a detached process left running can never turn a completed kill negative.

What is NOT weakened: ``descendants`` is unchanged (the walk is parent-based and
name-blind on purpose), a member whose session cannot be read is still signalled
(absence of evidence is not a detachment), and a runtime that really did leave a
live child IN ITS OWN SESSION still yields ``killed: false`` with that child in
``survivors`` -- pinned by ``tests/test_container_exec_kill.py``.

The fakes are REAL FILES: every test builds a fake procfs tree in ``tmp_path``
(directories named by pid holding ``status``/``stat``/``environ``), because the
module takes its ``/proc`` root as an argument.  Nothing spawns a process and
nothing patches a builtin.

Run:  python3 -m pytest tests/test_kill_scope_excludes_detached.py -q
"""

from __future__ import annotations

import signal

import infra.container_exec_kill as kill_switch

TOKEN = "fedcba9876543210fedcba9876543210"
PARENT = 4242
CHILD = 4300
GRANDCHILD = 4301
#: The child that called ``setsid``: same parent, same command, other session.
DETACHED = 5500


# ---------------------------------------------------------------------------
# a fake procfs tree in which a process can be DETACHED
# ---------------------------------------------------------------------------


def _proc_root(tmp_path):
    root = tmp_path / "proc"
    root.mkdir()
    return root


def _add(root, pid, *, state="S", ppid=1, session=None, comm="sleep", env=None):
    """One process entry; ``session=None`` means "the session of my parent"."""

    entry = root / str(pid)
    entry.mkdir()
    if session is None:
        session = kill_switch.proc_sid(ppid, str(root)) or pid
    _write_entry(entry, pid, state=state, ppid=ppid, session=session, comm=comm)
    if env is not None:
        payload = b"\x00".join(item.encode("utf-8") for item in env) + b"\x00"
        (entry / "environ").write_bytes(payload)
    return entry


def _write_entry(entry, pid, *, state, ppid, session, comm="sleep"):
    (entry / "status").write_text(
        f"Name:\t{comm}\nState:\t{state} (sleeping)\nPPid:\t{ppid}\n",
        encoding="utf-8",
    )
    # pid (comm) state ppid pgrp session ... -- state is field 3, session field 6.
    (entry / "stat").write_text(
        f"{pid} ({comm}) {state} {ppid} {session} {session} 0 -1 0 0 0\n",
        encoding="utf-8",
    )


def _ours(root, pid=PARENT):
    """The exec's own process: the wrapper's ``exec`` target, token in its env."""

    return _add(root, pid, ppid=1, env=[f"{kill_switch.TOKEN_ENV_VAR}={TOKEN}"])


def _set_state_of(root, pid, state):
    """Rewrite ONLY the state: a signal does not change ppid or session.

    The ``stat`` line is edited field by field rather than rebuilt, so a
    deliberately TRUNCATED line (the "session unreadable" case) stays
    truncated -- padding it out here would hand the code under test a session
    the test meant to withhold.
    """

    entry = root / str(pid)
    fields = (entry / "stat").read_text(encoding="utf-8").split()
    fields[2] = state
    (entry / "stat").write_text(" ".join(fields) + "\n", encoding="utf-8")
    (entry / "status").write_text(
        f"Name:\t{fields[1].strip('()')}\n"
        f"State:\t{state} (sleeping)\n"
        f"PPid:\t{fields[3]}\n",
        encoding="utf-8",
    )


def _pid_dir(tmp_path, pid=PARENT):
    directory = tmp_path / "pids"
    directory.mkdir(exist_ok=True)
    path = kill_switch.pidfile_path(TOKEN, str(directory))
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(f"{pid}\n")
    return directory


class _Clock:
    """A clock that advances on every read, so the bounded loops always terminate."""

    def __init__(self, step=0.25):
        self.value = 0.0
        self.step = step

    def __call__(self):
        self.value += self.step
        return self.value


def _no_sleep(_seconds):
    return None


def _compliant_logger(root, dying):
    """A signal sink where exactly the pids in *dying* obey TERM."""

    log = []

    def signal_process(pid, signum):
        log.append((pid, signum))
        if signum == signal.SIGTERM and pid in dying:
            _set_state_of(root, pid, "Z")

    return signal_process, log


def _kill(root, pid_dir, signal_process):
    return kill_switch.kill_exec(
        TOKEN,
        pid_dir=str(pid_dir),
        proc_root=str(root),
        signal_process=signal_process,
        sleep_fn=_no_sleep,
        clock=_Clock(),
    )


def _tree(root):
    """The exec, one ordinary child, one grandchild, and one detached child."""

    _ours(root)
    _add(root, CHILD, ppid=PARENT)                         # inherits the session
    _add(root, GRANDCHILD, ppid=CHILD)                     # inherits it too
    _add(root, DETACHED, ppid=PARENT, session=DETACHED)    # called setsid()


# ---------------------------------------------------------------------------
# (a) the detached process is not signalled
# ---------------------------------------------------------------------------


def test_a_detached_child_is_never_signalled(tmp_path):
    """``setsid`` means "not yours to stop": no TERM, no KILL, no pid in either."""

    root = _proc_root(tmp_path)
    _tree(root)
    pid_dir = _pid_dir(tmp_path)
    signal_process, log = _compliant_logger(root, {PARENT, CHILD, GRANDCHILD})

    receipt = _kill(root, pid_dir, signal_process)

    targets = [pid for pid, _signum in log]
    assert DETACHED not in targets, (
        f"the kill swept a detached (setsid) process: {log!r}"
    )
    assert receipt["skipped"] == [DETACHED], (
        "a pid that is deliberately left alone must be REPORTED, got "
        f"{receipt['skipped']!r}"
    )
    # Everything still in the session is signalled exactly as before, leaves first.
    assert receipt["signalled"] == [CHILD, GRANDCHILD, PARENT]


def test_the_detached_process_is_still_running_and_is_not_a_survivor(tmp_path):
    """The daemon the command left behind is alive -- and that is not a failure."""

    root = _proc_root(tmp_path)
    _tree(root)
    pid_dir = _pid_dir(tmp_path)
    signal_process, _log = _compliant_logger(root, {PARENT, CHILD, GRANDCHILD})

    receipt = _kill(root, pid_dir, signal_process)

    assert kill_switch.is_dead(DETACHED, str(root)) is False, (
        "the fixture must model a process that really was left running"
    )
    assert receipt["survivors"] == [], (
        "'survivors' means still alive AND ours to stop; a detached process is "
        f"neither, got {receipt['survivors']!r}"
    )
    assert receipt["killed"] is True
    assert "reason" not in receipt


def test_a_detached_child_that_ignores_term_does_not_force_an_escalation(tmp_path):
    """No SIGKILL is aimed at a pid outside the scope, however stubborn it is."""

    root = _proc_root(tmp_path)
    _tree(root)
    pid_dir = _pid_dir(tmp_path)
    signal_process, log = _compliant_logger(root, {PARENT, CHILD, GRANDCHILD})

    receipt = _kill(root, pid_dir, signal_process)

    assert (DETACHED, signal.SIGKILL) not in log
    assert receipt["killed"] is True, (
        "an out-of-scope process must not keep the verdict negative"
    )


# ---------------------------------------------------------------------------
# (b) the boundary is the SESSION, and it is not the NAME
# ---------------------------------------------------------------------------


def test_the_exclusion_is_by_session_not_by_process_name(tmp_path):
    """Both children are called ``sleep``: the name cannot explain the difference.

    A name-based filter is forbidden for exactly this reason -- two processes
    doing the same thing are told apart only by whether they left the session.
    """

    root = _proc_root(tmp_path)
    _tree(root)
    assert kill_switch.proc_sid(CHILD, str(root)) == PARENT
    assert kill_switch.proc_sid(DETACHED, str(root)) == DETACHED

    # The WALK is unchanged and still parent-based: it finds all three, so the
    # exclusion below happens in the scope split, not by hiding a pid from it.
    assert kill_switch.descendants(PARENT, str(root)) == [CHILD, GRANDCHILD, DETACHED]

    in_scope, skipped = kill_switch.split_by_session(
        [CHILD, GRANDCHILD, DETACHED],
        kill_switch.proc_sid(PARENT, str(root)),
        str(root),
    )
    assert in_scope == [CHILD, GRANDCHILD]
    assert skipped == [DETACHED]

    pid_dir = _pid_dir(tmp_path)
    signal_process, log = _compliant_logger(root, {PARENT, CHILD, GRANDCHILD})
    receipt = _kill(root, pid_dir, signal_process)

    assert (CHILD, signal.SIGTERM) in log, "the same-named IN-SESSION child dies"
    assert (DETACHED, signal.SIGTERM) not in log
    assert receipt["skipped"] == [DETACHED]


def test_a_session_is_inherited_through_generations(tmp_path):
    """Only ``setsid`` changes the session: a grandchild that stayed is in scope."""

    root = _proc_root(tmp_path)
    _tree(root)
    pid_dir = _pid_dir(tmp_path)
    signal_process, log = _compliant_logger(root, {PARENT, CHILD, GRANDCHILD})

    receipt = _kill(root, pid_dir, signal_process)

    assert (GRANDCHILD, signal.SIGTERM) in log
    assert receipt["skipped"] == [DETACHED]
    assert receipt["killed"] is True


def test_a_member_whose_session_cannot_be_read_is_still_signalled(tmp_path):
    """No evidence is not a detachment, and the pre-D8 behaviour is preserved.

    A ``stat`` truncated before the session field (or a member that vanished
    between the walk and the scope split) yields ``None``, which must never be
    read as "detached".
    """

    root = _proc_root(tmp_path)
    _ours(root)
    entry = _add(root, CHILD, ppid=PARENT)
    (entry / "stat").write_text(f"{CHILD} (sleep) S {PARENT}\n", encoding="utf-8")
    assert kill_switch.proc_sid(CHILD, str(root)) is None

    pid_dir = _pid_dir(tmp_path)
    signal_process, log = _compliant_logger(root, {PARENT, CHILD})

    receipt = _kill(root, pid_dir, signal_process)

    assert (CHILD, signal.SIGTERM) in log
    assert receipt["skipped"] == []
    assert receipt["signalled"] == [CHILD, PARENT]


def test_a_refusal_carries_the_same_receipt_shape(tmp_path):
    """``skipped`` is present even when nothing was looked at: one shape always."""

    root = _proc_root(tmp_path)
    _ours(root)
    empty_dir = tmp_path / "empty-pids"
    empty_dir.mkdir()
    signal_process, log = _compliant_logger(root, {PARENT})

    receipt = _kill(root, empty_dir, signal_process)

    assert log == []
    assert receipt["killed"] is False
    assert receipt["reason"] == kill_switch.REFUSAL_NO_PIDFILE
    assert receipt["skipped"] == []
    assert receipt["survivors"] == []


def test_the_skip_reason_is_named_and_greppable():
    """A skipped pid is a DECISION, so it has a name a reader can search for."""

    assert isinstance(kill_switch.REASON_SKIPPED_DETACHED, str)
    assert "detached" in kill_switch.REASON_SKIPPED_DETACHED


# ---------------------------------------------------------------------------
# (c) the regression that must NOT move: a live child in our own session
# ---------------------------------------------------------------------------


def test_a_live_in_session_child_still_keeps_the_verdict_negative(tmp_path):
    """Scope narrows to the session -- it does not turn survivors into skips."""

    root = _proc_root(tmp_path)
    _ours(root)
    _add(root, CHILD, ppid=PARENT)
    pid_dir = _pid_dir(tmp_path)
    log = []

    def signal_process(pid, signum):
        log.append((pid, signum))
        if pid == PARENT and signum == signal.SIGTERM:
            _set_state_of(root, PARENT, "Z")     # the parent complies, the child does not

    receipt = _kill(root, pid_dir, signal_process)

    assert receipt["survivors"] == [CHILD]
    assert receipt["skipped"] == []
    assert receipt["killed"] is False
    assert receipt["reason"] == kill_switch.REASON_STILL_ALIVE
    assert (CHILD, signal.SIGKILL) in log, "the escalation reached the live child"
