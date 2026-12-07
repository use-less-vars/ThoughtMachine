"""Pure unit tests for mechanism C, the container exec kill switch.

What is under test: ``infra/container_exec_kill.py`` -- the wrapper that records a
pid, the ``/proc`` reader that proves a pid is ours, the descendant closure, and the
bounded TERM -> KILL -> confirm-death path.

The fakes are REAL FILES.  Every test builds a fake procfs tree in ``tmp_path``
(directories named by pid, holding ``status``/``stat``/``cmdline``), because the
module takes its ``/proc`` root as an argument: what is exercised is the reader, not
a patch of ``open``.  Nothing here monkeypatches a builtin, and nothing here spawns a
process -- this file imports no ``subprocess`` (the repo-wide host-spawn kill switch
pins ``subprocess`` by file, and a unit test has no business spawning).

Two measured traps are what most of these tests are actually about:
  * a ZOMBIE answers ``kill -0`` and keeps its ``/proc`` entry, so "alive" must be
    read from ``State:`` -- and a ``Z`` is a kill SUCCESS that is not a reap;
  * a dying parent reparents its children to PID 1, so the descendant set has to be
    collected before the first signal (asserted as an ORDER, not as an outcome).
"""

from __future__ import annotations

import json
import re
import signal
import sys
from pathlib import Path

import pytest

import infra.container_exec_kill as kill_switch

TOKEN = "0123456789abcdef0123456789abcdef"
PARENT = 4242


# ---------------------------------------------------------------------------
# fake procfs tree
# ---------------------------------------------------------------------------


def _proc_root(tmp_path):
    root = tmp_path / "proc"
    root.mkdir()
    return root


def _add(root, pid, *, state="S", ppid=1, session=None, args=None, env=None):
    """One process entry: ``status``, ``stat`` and (optionally) ``cmdline``/``environ``.

    ``session`` defaults to :func:`_inherited_session` (the parent's), because a real
    ``fork`` inherits the session: a tree in which every child led its own session
    would model a tree in which every child had detached.  A test that MEANS
    detached passes ``session=pid`` explicitly.
    """
    entry = root / str(pid)
    entry.mkdir()
    _write_state(root, pid, state, ppid=ppid, session=session)
    if args is not None:
        payload = b"\x00".join(argument.encode("utf-8") for argument in args) + b"\x00"
        (entry / "cmdline").write_bytes(payload)
    if env is not None:
        payload = b"\x00".join(item.encode("utf-8") for item in env) + b"\x00"
        (entry / "environ").write_bytes(payload)
    return entry


def _ours_env(token=TOKEN):
    """The environment the wrapper exports -- the identity proof, post-``exec``."""
    return [f"{kill_switch.TOKEN_ENV_VAR}={token}", "PATH=/usr/bin:/bin"]


def _inherited_session(root, pid, ppid):
    """The session a real child is born into: its parent's, else its own.

    ``setsid`` is the only thing that changes it, which is why the kill scope
    (D8) reads this field: giving every fake process ``session == pid`` modelled a
    tree of processes that had ALL detached.
    """
    if ppid and ppid != pid:
        parent_session = kill_switch.proc_sid(ppid, str(root))
        if parent_session is not None:
            return parent_session
    return pid


def _write_state(root, pid, state, *, ppid=1, session=None):
    entry = root / str(pid)
    (entry / "status").write_text(
        f"Name:\tsleep\nState:\t{state} (sleeping)\nPPid:\t{ppid}\n",
        encoding="utf-8",
    )
    if session is None:
        session = _inherited_session(root, pid, ppid)
    # /proc/<pid>/stat: comm is parenthesised and may contain ')', so the state is
    # field 3, the ppid field 4 and the session field 6 AFTER the last ')' -- the
    # rule the module uses.  pgrp mirrors the session: nothing here calls setpgid.
    (entry / "stat").write_text(
        f"{pid} (sleep) {state} {ppid} {session} {session} 0 -1 0 0 0\n",
        encoding="utf-8",
    )


def _set_state(root, pid, state, *, ppid=1, session=None):
    _write_state(root, pid, state, ppid=ppid, session=session)


def _make_gone(root, pid):
    entry = root / str(pid)
    for name in ("status", "stat", "cmdline", "environ"):
        target = entry / name
        if target.exists():
            target.unlink()
    entry.rmdir()


def _pid_dir(tmp_path, token=TOKEN, pid=None):
    directory = tmp_path / "pids"
    directory.mkdir(exist_ok=True)
    if pid is not None:
        path = kill_switch.pidfile_path(token, str(directory))
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(f"{pid}\n")
    return directory


class _Clock:
    """A clock that ADVANCES on every read, so bounded loops always terminate."""

    def __init__(self, step=0.25):
        self.value = 0.0
        self.step = step

    def __call__(self):
        self.value += self.step
        return self.value


def _no_sleep(_seconds):
    return None


def _recorder(on_signal=None):
    """A signal sink that records ``(pid, signum)`` -- and can mutate the tree."""
    log = []

    def signal_process(pid, signum):
        log.append((pid, signum))
        if on_signal is not None:
            on_signal(pid, signum)

    return signal_process, log


# ---------------------------------------------------------------------------
# the death predicate: only Z/X (or a vanished entry) is dead
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state,dead", [
    ("S", False),
    ("R", False),
    ("D", False),
    ("T", False),
    ("Z", True),
    ("X", True),
])
def test_only_z_or_x_reads_as_death(tmp_path, state, dead):
    root = _proc_root(tmp_path)
    _add(root, 700, state=state)

    assert kill_switch.read_state(700, str(root)) == state
    assert kill_switch.is_dead(700, str(root)) is dead


def test_a_vanished_entry_is_dead_and_reaped_while_a_zombie_is_not_reaped(tmp_path):
    root = _proc_root(tmp_path)
    _add(root, 700, state="Z")

    assert kill_switch.is_dead(700, str(root)) is True
    assert kill_switch.reaped_from_state(kill_switch.read_state(700, str(root))) is False

    assert kill_switch.read_state(701, str(root)) is None  # never existed
    assert kill_switch.is_dead(701, str(root)) is True
    assert kill_switch.reaped_from_state(None) is True


# ---------------------------------------------------------------------------
# receipts: killed only when State confirms
# ---------------------------------------------------------------------------


def test_zombie_receipt_says_killed_with_reaped_false(tmp_path):
    root = _proc_root(tmp_path)
    _add(root, PARENT, state="S", args=["sh", "-c", "sleep 300"], env=_ours_env())
    pid_dir = _pid_dir(tmp_path, pid=PARENT)

    def _term_turns_it_into_a_zombie(pid, signum):
        if signum == signal.SIGTERM:
            _set_state(root, pid, "Z")

    signal_process, log = _recorder(_term_turns_it_into_a_zombie)
    receipt = kill_switch.kill_exec(
        TOKEN, pid_dir=str(pid_dir), proc_root=str(root),
        signal_process=signal_process, sleep_fn=_no_sleep, clock=_Clock(),
    )

    assert receipt["killed"] is True
    assert receipt["method"] == "pidfile+tree"
    assert receipt["pid"] == PARENT
    assert receipt["token"] == TOKEN
    assert receipt["final_state"] == "Z"
    # Nothing reaps under a `tail` entrypoint: a zombie is the honest terminal state.
    assert receipt["reaped"] is False
    assert "reason" not in receipt
    assert log == [(PARENT, signal.SIGTERM)]


def test_a_vanished_entry_receipt_says_killed_and_reaped(tmp_path):
    root = _proc_root(tmp_path)
    _add(root, PARENT, state="S", args=["sh", "-c", "sleep 300"], env=_ours_env())
    pid_dir = _pid_dir(tmp_path, pid=PARENT)

    def _term_unlinks_it(pid, signum):
        if signum == signal.SIGTERM:
            _make_gone(root, pid)

    signal_process, _log = _recorder(_term_unlinks_it)
    receipt = kill_switch.kill_exec(
        TOKEN, pid_dir=str(pid_dir), proc_root=str(root),
        signal_process=signal_process, sleep_fn=_no_sleep, clock=_Clock(),
    )

    assert receipt["killed"] is True
    assert receipt["final_state"] is None
    assert receipt["reaped"] is True


def test_a_survivor_is_never_reported_killed(tmp_path):
    """Signals succeed, State stays S: the receipt must say so, not "killed"."""
    root = _proc_root(tmp_path)
    _add(root, PARENT, state="S", args=["sh", "-c", "sleep 300"], env=_ours_env())
    pid_dir = _pid_dir(tmp_path, pid=PARENT)

    signal_process, log = _recorder()  # signals land nowhere; the tree never changes
    receipt = kill_switch.kill_exec(
        TOKEN, pid_dir=str(pid_dir), proc_root=str(root),
        signal_process=signal_process, sleep_fn=_no_sleep, clock=_Clock(),
    )

    assert receipt["killed"] is False
    assert receipt["reason"] == kill_switch.REASON_STILL_ALIVE
    assert receipt["final_state"] == "S"
    assert receipt["pid"] == PARENT
    assert "reaped" not in receipt          # a non-kill makes no cleanliness claim
    # TERM was tried, then KILL: the escalation did happen, death just never came.
    assert (PARENT, signal.SIGTERM) in log
    assert (PARENT, signal.SIGKILL) in log


def test_an_exhausted_budget_before_the_kill_pass_names_the_deadline(tmp_path):
    root = _proc_root(tmp_path)
    _add(root, PARENT, state="S", args=["sh", "-c", "sleep 300"], env=_ours_env())
    pid_dir = _pid_dir(tmp_path, pid=PARENT)

    signal_process, log = _recorder()
    receipt = kill_switch.kill_exec(
        TOKEN, pid_dir=str(pid_dir), proc_root=str(root),
        signal_process=signal_process, sleep_fn=_no_sleep, clock=_Clock(0.5),
        term_grace=10.0, deadline=1.0,
    )

    assert receipt["killed"] is False
    assert receipt["reason"] == kill_switch.REASON_DEADLINE
    # KILL was never issued: the receipt must not imply a stage it did not reach.
    assert [signum for _pid, signum in log] == [signal.SIGTERM]


# ---------------------------------------------------------------------------
# refusals: name the reason, kill nothing
# ---------------------------------------------------------------------------


def test_a_missing_pidfile_is_a_fact_and_nothing_is_signalled(tmp_path):
    root = _proc_root(tmp_path)
    _add(root, PARENT, state="S", args=["sh", "-c", "sleep 300"], env=_ours_env())
    pid_dir = _pid_dir(tmp_path)  # folder exists, no pidfile in it

    signal_process, log = _recorder()
    receipt = kill_switch.kill_exec(
        TOKEN, pid_dir=str(pid_dir), proc_root=str(root),
        signal_process=signal_process, sleep_fn=_no_sleep, clock=_Clock(),
    )

    assert receipt["killed"] is False
    assert receipt["reason"] == kill_switch.REFUSAL_NO_PIDFILE
    assert receipt["signalled"] == []
    assert log == []


@pytest.mark.parametrize("content", ["", "not-a-pid\n", "\n\n"])
def test_an_unparsable_pidfile_is_the_same_named_refusal(tmp_path, content):
    root = _proc_root(tmp_path)
    pid_dir = _pid_dir(tmp_path)
    with open(kill_switch.pidfile_path(TOKEN, str(pid_dir)), "w", encoding="utf-8") as handle:
        handle.write(content)

    signal_process, log = _recorder()
    receipt = kill_switch.kill_exec(
        TOKEN, pid_dir=str(pid_dir), proc_root=str(root),
        signal_process=signal_process, sleep_fn=_no_sleep, clock=_Clock(),
    )

    assert receipt["killed"] is False
    assert receipt["reason"] == kill_switch.REFUSAL_NO_PIDFILE
    assert log == []


def test_a_recycled_pid_without_the_token_is_refused_and_nothing_is_signalled(tmp_path):
    """The occupant is verified before the handle is acted on (C145, generalised)."""
    root = _proc_root(tmp_path)
    # Same pid, SOMEONE ELSE'S environment: our token is nowhere in it.
    _add(root, PARENT, state="S", args=["python", "-m", "http.server", "8000"],
         env=[f"{kill_switch.TOKEN_ENV_VAR}=somebodyelsestoken"])
    pid_dir = _pid_dir(tmp_path, pid=PARENT)

    signal_process, log = _recorder()
    receipt = kill_switch.kill_exec(
        TOKEN, pid_dir=str(pid_dir), proc_root=str(root),
        signal_process=signal_process, sleep_fn=_no_sleep, clock=_Clock(),
    )

    assert receipt["killed"] is False
    assert receipt["reason"] == kill_switch.REFUSAL_PID_NOT_OURS
    assert receipt["signalled"] == []
    assert log == []                      # not one signal reached anyone
    assert receipt["pid"] is None


def test_identity_is_proved_by_the_environment_because_exec_erases_argv(tmp_path):
    """The measured reason the proof lives in ``environ`` and not in ``cmdline``.

    ``exec`` replaces the shell and its argv, so the live payload's cmdline is the
    payload's own and carries no token: a cmdline proof refused our OWN exec in a
    live container run.  The exported variable survives the ``exec``.
    """
    root = _proc_root(tmp_path)
    _add(root, PARENT, state="S", args=["sleep", "300"], env=_ours_env())
    pid_dir = _pid_dir(tmp_path, pid=PARENT)

    environ = kill_switch.proc_environ(PARENT, str(root))
    assert environ is not None
    # The proof is NOT in argv (what `exec` destroyed)...
    assert TOKEN not in (kill_switch.proc_cmdline(PARENT, str(root)) or "")
    # ...it is in the environment, and that is what verifies the pid.
    assert f"{kill_switch.TOKEN_ENV_VAR}={TOKEN}" in environ
    assert kill_switch.verified_pid(TOKEN, str(pid_dir), str(root)) == (PARENT, None)


def test_pid_one_is_never_signalable_even_from_a_pidfile(tmp_path):
    root = _proc_root(tmp_path)
    _add(root, 1, state="S", args=["tail", "-f", "/dev/null"], env=_ours_env())
    pid_dir = _pid_dir(tmp_path, pid=1)

    signal_process, log = _recorder()
    receipt = kill_switch.kill_exec(
        TOKEN, pid_dir=str(pid_dir), proc_root=str(root),
        signal_process=signal_process, sleep_fn=_no_sleep, clock=_Clock(),
    )

    assert receipt["killed"] is False
    assert receipt["reason"] == kill_switch.REFUSAL_PID_NOT_OURS
    assert log == []


# ---------------------------------------------------------------------------
# the descendant closure
# ---------------------------------------------------------------------------


def test_the_closure_reaches_a_grandchild_and_excludes_strangers(tmp_path):
    root = _proc_root(tmp_path)
    _add(root, PARENT, state="S", args=["sh", "-c", "sleep 300"], env=_ours_env())
    _add(root, 4300, state="S", ppid=PARENT)     # child
    _add(root, 4301, state="S", ppid=4300)       # grandchild
    _add(root, 4302, state="S", ppid=4301)       # great-grandchild
    _add(root, 4400, state="S", ppid=1)          # unrelated, sits under init

    assert kill_switch.descendants(PARENT, str(root)) == [4300, 4301, 4302]
    # Deterministic, not "a set that happens to sort": the same answer twice.
    assert kill_switch.descendants(PARENT, str(root)) == [4300, 4301, 4302]


def test_a_comm_field_containing_a_paren_does_not_break_the_ppid_link(tmp_path):
    root = _proc_root(tmp_path)
    entry = _add(root, 4301, state="S", ppid=PARENT)
    (entry / "stat").write_text(
        f"4301 (weird ) name) S {PARENT} 4301 4301 0 -1 0 0 0\n", encoding="utf-8"
    )

    assert kill_switch.proc_ppid(4301, str(root)) == PARENT
    assert kill_switch.descendants(PARENT, str(root)) == [4301]


def test_the_tree_is_walked_before_the_first_signal_and_leaves_go_first(tmp_path):
    """ORDER, not just outcome: the walk must precede any signal.

    Once the parent dies its children are reparented to PID 1, so a walk taken after
    the first signal would find nothing and the survivors would escape.  The
    ``collect_descendants`` seam exists precisely so this can be asserted.
    """
    root = _proc_root(tmp_path)
    _add(root, PARENT, state="S", args=["sh", "-c", "sleep 300"], env=_ours_env())
    _add(root, 4300, state="S", ppid=PARENT)
    _add(root, 4301, state="S", ppid=4300)
    pid_dir = _pid_dir(tmp_path, pid=PARENT)

    timeline = []

    def collect(pid):
        timeline.append(("collect", pid))
        return kill_switch.descendants(pid, str(root))

    def signal_process(pid, signum):
        timeline.append(("signal", pid, signum))
        if signum == signal.SIGTERM:
            _set_state(root, pid, "Z")  # a compliant tree: every member obeys

    receipt = kill_switch.kill_exec(
        TOKEN, pid_dir=str(pid_dir), proc_root=str(root),
        signal_process=signal_process, sleep_fn=_no_sleep, clock=_Clock(),
        collect_descendants=collect,
    )

    kinds = [event[0] for event in timeline]
    assert kinds[0] == "collect"
    last_collect = max(index for index, kind in enumerate(kinds) if kind == "collect")
    first_signal = min(index for index, kind in enumerate(kinds) if kind == "signal")
    assert last_collect < first_signal

    # Leaves first, parent last: child and grandchild precede the parent.
    signalled_order = [event[1] for event in timeline if event[0] == "signal"]
    assert signalled_order == [4300, 4301, PARENT]
    assert 1 not in signalled_order
    assert receipt["signalled"] == [4300, 4301, PARENT]
    assert receipt["killed"] is True


def test_a_surviving_child_keeps_the_whole_receipt_negative(tmp_path):
    """The verdict is about the SET: a zombie parent does not mean the work stopped."""
    root = _proc_root(tmp_path)
    _add(root, PARENT, state="S", args=["sh", "-c", "sleep 300"], env=_ours_env())
    _add(root, 4300, state="S", ppid=PARENT)      # the child doing the actual work
    pid_dir = _pid_dir(tmp_path, pid=PARENT)

    def _parent_complies_child_ignores_everything(pid, signum):
        if pid == PARENT and signum == signal.SIGTERM:
            _set_state(root, PARENT, "Z")          # the parent dies...
        # ...and the child survives TERM and KILL alike

    signal_process, log = _recorder(_parent_complies_child_ignores_everything)
    receipt = kill_switch.kill_exec(
        TOKEN, pid_dir=str(pid_dir), proc_root=str(root),
        signal_process=signal_process, sleep_fn=_no_sleep, clock=_Clock(),
    )

    assert receipt["survivors"] == [4300]
    assert receipt["killed"] is False
    assert receipt["final_state"] == "Z"        # the parent really did die
    assert "reaped" not in receipt              # and STILL no success is claimed
    assert receipt["reason"] == kill_switch.REASON_STILL_ALIVE
    assert (4300, signal.SIGTERM) in log        # the child was signalled...
    assert (4300, signal.SIGKILL) in log        # ...and escalation reached it


def test_a_child_that_ignores_term_dies_on_kill_and_the_set_is_killed(tmp_path):
    """A dead parent must not cancel the KILL pass for a live child."""
    root = _proc_root(tmp_path)
    _add(root, PARENT, state="S", args=["sh", "-c", "sleep 300"], env=_ours_env())
    _add(root, 4300, state="S", ppid=PARENT)
    pid_dir = _pid_dir(tmp_path, pid=PARENT)

    def _term_spares_the_child_the_kill_does_not(pid, signum):
        if signum == signal.SIGTERM and pid == PARENT:
            _set_state(root, PARENT, "Z")
        elif signum == signal.SIGKILL:
            _set_state(root, pid, "Z")

    signal_process, log = _recorder(_term_spares_the_child_the_kill_does_not)
    receipt = kill_switch.kill_exec(
        TOKEN, pid_dir=str(pid_dir), proc_root=str(root),
        signal_process=signal_process, sleep_fn=_no_sleep, clock=_Clock(),
    )

    assert receipt["killed"] is True
    assert receipt["survivors"] == []
    assert receipt["final_state"] == "Z"
    assert receipt["reaped"] is False
    # The escalation reached the CHILD, not just the parent (signal list, not verdict).
    assert (4300, signal.SIGKILL) in log
    assert receipt["signalled"] == [4300, PARENT]


# ---------------------------------------------------------------------------
# CLI: what the pause path will exec inside the container
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# delivery: the source IS the killer that runs in the container
# ---------------------------------------------------------------------------


def test_remote_source_is_this_file_and_compiles_on_its_own():
    """What the wiring ships is a RUNNABLE program, not an import of one.

    The target container has no worktree, so ``python -m infra.container_exec_kill``
    cannot be used; the caller passes ``remote_source()`` to ``python -c`` instead.
    That only works if the text is this file and needs nothing from the tree.
    """
    source = kill_switch.remote_source()

    assert isinstance(source, str)
    assert len(source) > 10_000            # the whole module, not a stub
    compile(source, "<remote>", "exec")    # syntactically a program
    # Nothing may be imported from the worktree: the container has no ``infra/``.
    assert not re.search(r"^\s*(from|import)\s+infra\b", source, re.MULTILINE)
    # And the entry point the ``-c`` form relies on is present.
    assert "def main(" in source
    assert 'if __name__ == "__main__":' in source
    # Byte-for-byte the file on disk, so there is no second copy to drift.
    assert source == Path(kill_switch.__file__).read_text(encoding="utf-8")


def test_the_c_form_reads_its_arguments_from_sys_argv(
        monkeypatch, tmp_path, capsys):
    """``python -c <source> --token T``: ``sys.argv[0]`` is the literal ``-c``.

    Under ``-m`` the module path sits in ``sys.argv[0]``; under ``-c`` it is the
    string ``"-c"``.  In both shapes the real arguments are ``sys.argv[1:]``, so
    ``main()`` with no argument must parse the command line, not ``sys.argv[0]``.
    """
    pid_dir = _pid_dir(tmp_path)          # empty: a refusal by construction
    monkeypatch.setattr(sys, "argv", ["-c", "--token", "abc",
                                       "--pid-dir", str(pid_dir)])

    code = kill_switch.main()              # no argv: read sys.argv

    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["killed"] is False
    assert payload["reason"] == kill_switch.REFUSAL_NO_PIDFILE
    assert payload["token"] == "abc"


def test_the_cli_prints_one_json_receipt_and_exits_zero_on_a_refusal(tmp_path, capsys):
    pid_dir = _pid_dir(tmp_path)          # no pidfile in it: a refusal by construction

    code = kill_switch.main(["--token", TOKEN, "--pid-dir", str(pid_dir)])

    out = capsys.readouterr().out
    payload = json.loads(out)             # json.loads refuses trailing junk: ONE object
    assert code == 0
    assert out.count("\n") == 1
    assert payload["killed"] is False
    assert payload["method"] == "pidfile+tree"
    assert payload["reason"] == kill_switch.REFUSAL_NO_PIDFILE
    assert payload["token"] == TOKEN
    assert payload["survivors"] == []


# ---------------------------------------------------------------------------
# the wrapper: plain sh, transparent, argv untouched
# ---------------------------------------------------------------------------


def test_the_wrapper_is_plain_sh_and_passes_argv_through_untouched():
    argv = ["python", "-c", "print('a b')", "--flag=1", "two words"]
    cmd = kill_switch.render_wrapper(TOKEN, argv, pid_dir="/tmp")

    assert cmd[:2] == ["/bin/sh", "-c"]
    assert cmd[3] == "tm-exec"          # $0 for the sh -c script
    assert cmd[4:] == argv              # exactly the payload, unquoted by us

    script = cmd[2]
    assert "echo $$" in script          # the pid we record is the shell's own
    assert kill_switch.pidfile_path(TOKEN, "/tmp") in script
    assert f"export {kill_switch.TOKEN_ENV_VAR}={TOKEN}" in script  # survives exec
    assert 'exec "$@"' in script        # exec: the recorded pid IS the payload

    # No bashism may appear: /bin/sh is dash in the executor image.
    for bashism in ("[[", "]]", "pipefail", "set -e", "set -o", "function ",
                    "&>", "<<", "$'", "${", ";;&", "source ", "local ", "let "):
        assert bashism not in script, f"bashism {bashism!r} leaked into the wrapper"

    # Transparency: the ONLY redirection is the pidfile write.  stdout/stderr and the
    # exit code are the payload's own, and the wrapper never changes the cwd.
    assert script.count(">") == 1
    assert "cd " not in script
    assert "2>&1" not in script


def test_two_execs_in_one_container_get_different_pidfiles():
    first = kill_switch.pidfile_path(kill_switch.make_token(), "/tmp")
    second = kill_switch.pidfile_path(kill_switch.make_token(), "/tmp")

    assert first != second
    assert first.startswith("/tmp/.tm-exec-")
    assert first.endswith(".pid")


@pytest.mark.parametrize("token", ["", "has space", "semi;colon", "dollar$x", "quote'x"])
def test_an_unsafe_token_is_rejected_rather_than_quoted(token):
    with pytest.raises(ValueError):
        kill_switch.pidfile_path(token, "/tmp")
    with pytest.raises(ValueError):
        kill_switch.render_wrapper(token, ["sleep", "1"], pid_dir="/tmp")


def test_the_wrapper_refuses_an_empty_payload_and_a_bare_string():
    with pytest.raises(ValueError):
        kill_switch.render_wrapper(TOKEN, [], pid_dir="/tmp")
    with pytest.raises(TypeError):
        kill_switch.render_wrapper(TOKEN, "sleep 1", pid_dir="/tmp")
