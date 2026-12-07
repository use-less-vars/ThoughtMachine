"""Kill switch mechanism C: a paused container exec actually dies.

TARGET DEFECT (charter F3, ranked #3): pausing a turn abandons the WAIT for a
blocking container exec, it does not stop the process.  ``infra/container_manager.py``
says so in the interruptible wait of ``exec`` ("the process inside the container
was NOT killed and may still be running"), and
``tests/test_container_exec_interrupt.py`` PINS that behaviour.  A pause that
cannot stop the work is a control degrading into a different control.

MECHANISM C, in the order it happens:

  1. the payload is launched through :func:`render_wrapper`, which writes its own
     pid to a token-named pidfile and then ``exec``\\ s the payload -- ``exec`` so
     the recorded pid IS the process, not a parent that leaves a child behind;
  2. on interrupt a SECOND exec (new exec id, same container) calls
     :func:`kill_exec`: read the pidfile, prove the pid is ours by finding the
     token in the process ENVIRONMENT (``/proc/<pid>/environ``), collect the
     transitive descendant set from the ``/proc/*/stat`` ppid links, signal
     leaves-first, then confirm death from ``/proc/<pid>/status``.

The proof lives in the environment because of a measured fact, not a preference:
``exec`` REPLACES the shell and its argv, so after step 1 the token is nowhere in
``/proc/<pid>/cmdline`` -- a cmdline proof refuses our own live exec (this was
caught in a live container run, not in review).  ``export`` survives ``exec``, and
``/proc/<pid>/environ`` is readable by the same uid, so the token is still there to
be checked when the kill arrives.

Two MEASURED traps decide the design.  Do not "simplify" them away:

  * ``/proc`` existing is a FALSE POSITIVE for alive.  The container entrypoint is
    ``tail``, so nothing reaps: a killed process becomes a ZOMBIE and ``kill -0``
    (and the ``/proc`` entry) still succeed.  Only ``State: Z`` / ``X``, or a
    vanished entry, means dead -- which is why :func:`is_dead` reads the state,
    and why a ``Z`` is reported ``reaped: false`` instead of as cleanliness.
  * a dying parent REPARENTS its children to PID 1.  The descendant set must be
    collected BEFORE the first signal, or the walk finds nothing left to kill;
    :func:`kill_exec` collects, then signals, and never re-walks after signalling.

HARD CONTRACT (not a preference): this module is only meaningful when it runs
INSIDE the target container's PID namespace -- as a SECOND exec in the same
container, which is what the CLI entry point at the bottom exists for.  Started on
the host, ``/proc`` is the HOST's, the token matches nothing, and the best case is
the named refusal :data:`REFUSAL_PID_NOT_OURS` while the worst case is a host pid
that answers to a recycled number.  ``proc_root`` and the pid directory are
arguments for the same reason: the reader must be pointed at the namespace it is
actually inside.

DELIVERY (measured, not chosen): the target container has NO worktree, so the kill
cannot be started as ``python -m infra.container_exec_kill`` -- there is no
``infra/`` package on the container's filesystem to import.  The caller therefore
ships this file's SOURCE as ONE argv element (:func:`remote_source`)::

    ["python", "-c", remote_source(), "--token", <token>]

The argv is built as a LIST and handed to the exec API directly: never a shell
string, so there is no quoting, no ``$``-expansion and no length-inflating escape
pass.  Under ``-c`` the interpreter runs the module with ``__name__ == "__main__"``,
so the ``raise SystemExit(main())`` guard at the bottom fires, and :func:`main`
reads its arguments through :func:`_cli_argv` -- ``sys.argv[1:]``, which is
``["--token", T, ...]`` for BOTH ``-m`` and ``-c`` (under ``-c`` the interpreter
puts ``"-c"`` itself in ``sys.argv[0]``).  The ``python -m`` form is kept for
HUMANS and for development only, because it is the one form that needs an
importable package.

The argv trick is a workaround, not the design: it spends ~24 KB of the exec argv
budget on every kill, so the DURABLE FIX is to bake this file into the executor
IMAGE (the Dockerfile) and invoke it as a file path.  Until then the source
carried on the argv is the only copy the container has.

The VERDICT IS ABOUT THE SET, because the set is what does the work.  ``killed`` is
true only when the parent AND every collected descendant is dead; a surviving child
under a dead parent yields ``killed: false`` with that child in ``survivors``, and
every survivor still alive after the TERM grace gets SIGKILL -- the parent's death
must never be what cancels the KILL pass.  ``survivors`` is always present (an
empty list when the whole set died), so ``killed: true`` alongside a live survivor
cannot be expressed.  ``reaped`` stays PARENT-ONLY by design: a vanished parent
entry means somebody reaped it, while a child's entry vanishing is the ordinary
shape.

The SET has a BOUNDARY (D8).  The walk follows PARENT links, and a child that
called ``setsid`` keeps its parent -- it leaves the exec's SESSION only -- so the
raw closure is wider than this exec's lifecycle: it reached a process that was
detached on purpose and killed it.  :func:`split_by_session` narrows the set to
the exec's own session id before the first signal, and every member left out is
reported in ``skipped`` (:data:`REASON_SKIPPED_DETACHED`) rather than dropped:
``survivors`` keeps meaning "still alive AND ours to stop", so a deliberately
detached process can never make the receipt negative, and nothing is silently
ignored.  The boundary is the SESSION, never the process name.

Everything is deadline-bounded: this runs inside the pause path, so the kill must
not become the new thing that hangs.

Deliberate deviation from the build spec's STEP 1: the pidfile is NOT removed by a
shell ``trap``.  ``trap ... EXIT`` cannot survive the ``exec`` that makes the
recorded pid the real process -- the shell is replaced and its handlers are
discarded -- so a trap there would be decoration that reads like cleanup.  Stale
pidfiles are harmless by construction instead: :func:`verified_pid` refuses any
pid whose cmdline does not carry the token, so a recycled pid, or a file left by a
previous exec, can never be acted on.

No imports from the worker/thread layers, and no global patching anywhere: every
``/proc`` access goes through an injectable root, so a test points this module at
a real fake ``/proc`` tree in ``tmp_path``.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import string
import sys
import time
import uuid
from pathlib import Path

#: Default procfs root.  Injectable everywhere: tests pass a fake tree.
DEFAULT_PROC_ROOT = "/proc"

#: Where the pidfile lives inside the container.  Injectable for the same reason.
DEFAULT_PID_DIR = "/tmp"

PIDFILE_PREFIX = ".tm-exec-"
PIDFILE_SUFFIX = ".pid"

#: The environment variable the wrapper exports, and the kill reads back from
#: ``/proc/<pid>/environ``.  It has to be the environment: ``exec`` erases argv.
TOKEN_ENV_VAR = "TM_EXEC_TOKEN"

#: Method name carried in every receipt (STEP 3 shape).
METHOD = "pidfile+tree"

#: ``/proc/<pid>/status`` ``State:`` values that mean DEAD.  ``Z`` is the expected
#: terminal state under a ``tail`` entrypoint (nothing reaps); ``X``/``x`` is the
#: transient dying state some kernels report.
DEAD_STATES = frozenset({"Z", "X", "x"})

#: Named refusals.  A refusal is a FACT, reported, never hidden behind a failure.
REFUSAL_NO_PIDFILE = "no pidfile"
REFUSAL_PID_NOT_OURS = "pid not ours (token absent from its environment)"

#: Named non-kills (signals were sent, death never confirmed).
REASON_STILL_ALIVE = "still alive after deadline"
REASON_DEADLINE = "deadline exceeded"

#: Named SKIP (D8): a pid deliberately NOT signalled, because it left the exec's
#: session.  Greppable on purpose: a skipped pid is a decision, and a decision that
#: is not in the receipt reads as an omission.
REASON_SKIPPED_DETACHED = "detached: session differs from the exec's"

#: Bounds.  TERM is given a short grace, then survivors get KILL; the whole path
#: (including both polls) must finish inside KILL_DEADLINE_SECONDS.
TERM_GRACE_SECONDS = 2.0
POLL_SECONDS = 0.1
KILL_DEADLINE_SECONDS = 5.0

_TOKEN_CHARS = frozenset(string.ascii_letters + string.digits + "-_")


# ---------------------------------------------------------------------------
# token + pidfile + wrapper
# ---------------------------------------------------------------------------


def make_token() -> str:
    """A fresh, per-exec token. Never reused, never derived from the command."""
    return uuid.uuid4().hex


def _require_safe_token(token: str) -> str:
    """Reject a token that could not safely appear in a shell command.

    The token is interpolated into the wrapper's pidfile path, so it is validated
    rather than quoted: an argv-derived token would otherwise be an injection
    point in the one string that must stay plain sh.
    """
    if not isinstance(token, str) or not token:
        raise ValueError("token must be a non-empty string")
    if any(character not in _TOKEN_CHARS for character in token):
        raise ValueError(f"token {token!r} is not safe for a pidfile path")
    return token


def pidfile_path(token: str, pid_dir: str = DEFAULT_PID_DIR) -> str:
    """``<pid_dir>/.tm-exec-<token>.pid`` -- keyed by token, so two concurrent
    execs in the SAME container cannot collide."""
    _require_safe_token(token)
    return os.path.join(pid_dir, f"{PIDFILE_PREFIX}{token}{PIDFILE_SUFFIX}")


def render_wrapper(token: str, argv, pid_dir: str = DEFAULT_PID_DIR):
    """Return the docker-exec ``cmd`` that runs *argv* behind a pidfile.

    The shape is ``["/bin/sh", "-c", script, "tm-exec", *argv]``: ``sh -c`` reads
    the script and exposes the payload as ``"$@"``, so the payload is never
    re-quoted by us (an argument containing spaces or quotes reaches the process
    byte-for-byte), and there is no heredoc, no ``pipefail``, no ``[[``, nothing
    bash-only -- dash runs it as-is.

    Transparency is the requirement: the script adds one pidfile write, one exported
    environment variable (:data:`TOKEN_ENV_VAR`) and one ``exec``.  No ``cd``, no
    ``set -e``, no redirection of stdout/stderr, so the caller's
    ``workdir``/``environment`` (plus that one variable) and the command's output
    and exit code are what they were before.

    ``exec`` matters twice: the recorded ``$$`` becomes the pid of the PAYLOAD
    (otherwise the pid we hold is a shell that leaves the real work orphaned), and
    the exit code is the payload's own.  It is also why the token is EXPORTED rather
    than merely written into the script text: after ``exec`` the script is gone from
    the process's argv, and only the environment carries the token to the kill.
    """
    _require_safe_token(token)
    if isinstance(argv, str):
        raise TypeError("argv must be a sequence of arguments, not a string")
    arguments = list(argv)
    if not arguments:
        raise ValueError("argv must not be empty")
    script = (
        f"echo $$ > {shlex.quote(pidfile_path(token, pid_dir))}; "
        f"export {TOKEN_ENV_VAR}={shlex.quote(token)}; "
        'exec "$@"'
    )
    return ["/bin/sh", "-c", script, "tm-exec", *arguments]


# ---------------------------------------------------------------------------
# /proc readers (root injectable; never a global)
# ---------------------------------------------------------------------------


def _dead(state) -> bool:
    """The death rule, in one place, so every loop asks the same question."""
    return state is None or state in DEAD_STATES


def _read_text(path: str):
    """File contents, or ``None`` when it cannot be read (absent/unreadable)."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def _proc_entry(proc_root: str, pid: int, name: str) -> str:
    return os.path.join(proc_root, str(int(pid)), name)


def proc_cmdline(pid: int, proc_root: str = DEFAULT_PROC_ROOT):
    """``/proc/<pid>/cmdline`` as text (NULs turned into spaces), or ``None``.

    A DIAGNOSTIC, not the identity proof: after ``exec`` the payload's cmdline is
    the payload's own, so the token is *not* here (measured live).  Kept because it
    is the readable name of what we are killing and what a refusal is reported
    against.
    """
    try:
        with open(_proc_entry(proc_root, pid, "cmdline"), "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    return raw.replace(b"\x00", b" ").decode("utf-8", "replace")


def proc_environ(pid: int, proc_root: str = DEFAULT_PROC_ROOT):
    """``/proc/<pid>/environ`` as ``KEY=VALUE`` strings, or ``None``.

    This is the identity PROOF.  ``exec`` discards the wrapper's argv, so the token
    cannot be found in the cmdline of the process that is actually running; the
    exported :data:`TOKEN_ENV_VAR` survives it.  ``None`` means unreadable (the
    process is gone, or it belongs to another uid) -- a REFUSAL, never a guess.
    """
    try:
        with open(_proc_entry(proc_root, pid, "environ"), "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    entries = [chunk.decode("utf-8", "replace") for chunk in raw.split(b"\x00")]
    return [entry for entry in entries if entry]


def read_state(pid: int, proc_root: str = DEFAULT_PROC_ROOT):
    """The single ``State:`` character from ``/proc/<pid>/status``, or ``None``.

    ``None`` means the entry is GONE (or unreadable) -- not "alive", not "dead" by
    assumption: :func:`is_dead` treats a missing entry as dead, and
    :func:`reaped_from_state` turns that into the receipt's ``reaped`` flag.
    """
    text = _read_text(_proc_entry(proc_root, pid, "status"))
    if text is None:
        return None
    for line in text.splitlines():
        if line.startswith("State:"):
            value = line.split(":", 1)[1].strip()
            return value[:1] if value else None
    return None


def _alive(members, proc_root: str) -> list:
    """The still-living members of *members*, in the order given.

    One predicate for the whole set, because the verdict is about the set: the loop
    must ask the same question of every member.  Order is preserved so the KILL pass
    keeps going leaves-first.
    """
    return [target for target in members if not is_dead(target, proc_root)]


def is_dead(pid: int, proc_root: str = DEFAULT_PROC_ROOT) -> bool:
    """Dead iff ``State:`` is Z/X or the entry is gone.  ``S``/``R`` mean ALIVE.

    Deliberately not ``kill -0``: with a ``tail`` entrypoint nothing reaps, so a
    zombie still answers signal 0 and would read as alive forever.
    """
    return _dead(read_state(pid, proc_root))


def reaped_from_state(state) -> bool:
    """``True`` when the entry vanished (reaped), ``False`` for a zombie (``Z``).

    A zombie is the honest, expected terminal state here: the container's PID 1 is
    ``tail`` and reaps nothing.  ``reaped: false`` says that out loud instead of
    claiming cleanliness.
    """
    return state is None


def proc_ppid(pid: int, proc_root: str = DEFAULT_PROC_ROOT):
    """Parent pid from ``/proc/<pid>/stat`` field 4, falling back to status PPid.

    ``comm`` is parenthesised and may itself contain ``)`` or spaces, so the tail
    is split on the LAST ``)`` -- never the first (repo doctrine: see
    ``scripts/tm_witness.py:_stat_tail`` and
    ``tools/workspace/worker_execution.py:_pid_is_alive``).
    """
    text = _read_text(_proc_entry(proc_root, pid, "stat"))
    if text is not None:
        end = text.rfind(")")
        if end != -1:
            fields = text[end + 1:].split()
            # [state, ppid, pgrp, ...] -- field 3 is state, field 4 is ppid.
            if len(fields) > 1:
                try:
                    return int(fields[1])
                except ValueError:
                    pass
    status = _read_text(_proc_entry(proc_root, pid, "status"))
    if status is not None:
        for line in status.splitlines():
            if line.startswith("PPid:"):
                try:
                    return int(line.split(":", 1)[1].strip())
                except ValueError:
                    return None
    return None


def proc_sid(pid: int, proc_root: str = DEFAULT_PROC_ROOT):
    """Session id from ``/proc/<pid>/stat`` field 6, or ``None`` if unreadable.

    ``/proc/<pid>/status`` carries no session field, so this reader is stat-only.
    The tail is split on the LAST ``)`` for the same reason :func:`proc_ppid` does
    it: ``comm`` is parenthesised and may itself contain ``)`` or spaces.

    ``None`` means "no evidence", never "detached": ``/proc/<pid>/stat`` is
    world-readable, so an unreadable entry is almost always an entry that is gone.
    """
    text = _read_text(_proc_entry(proc_root, pid, "stat"))
    if text is None:
        return None
    end = text.rfind(")")
    if end == -1:
        return None
    fields = text[end + 1:].split()
    # [state, ppid, pgrp, session, ...] -- field 3 is state, field 6 is session.
    if len(fields) < 4:
        return None
    try:
        return int(fields[3])
    except ValueError:
        return None


def split_by_session(members, session, proc_root: str = DEFAULT_PROC_ROOT):
    """``(in_scope, skipped)``: which of *members* this exec may still signal (D8).

    The defect: ``descendants`` follows PARENT links, and a child that called
    ``setsid`` keeps its parent -- it only leaves the exec's SESSION.  So the
    closure swept a process that was detached on purpose (a dev server the command
    was asked to leave running, say) and killed it, and the receipt then reported a
    tree killed that was in fact two unrelated lifecycles.

    The boundary is the session, not the name: the exec's own session is the set of
    processes it started and did not hand over.  ``setsid`` is how a process is
    handed over, and it changes exactly this field, so a member whose ``sid``
    differs from the exec's has announced that it is no longer the exec's to stop.

    A member whose session cannot be read is KEPT: absence of evidence is not a
    detachment, and a vanished member is a no-op to signal anyway.  When the exec's
    own session cannot be read there is nothing to compare against, so the whole
    set is kept -- the pre-D8 behaviour, reachable only with a root that is already
    gone.
    """
    if session is None:
        return list(members), []
    in_scope: list = []
    skipped: list = []
    for member in members:
        member_session = proc_sid(member, proc_root)
        if member_session is None or member_session == session:
            in_scope.append(member)
        else:
            skipped.append(member)
    return in_scope, skipped


def descendants(pid: int, proc_root: str = DEFAULT_PROC_ROOT):
    """Transitive descendants of *pid*, sorted ascending (deterministic).

    Built from ONE pass over ``/proc/*/stat`` into ppid links, then a closure from
    *pid*.  Sorted so the receipt is quotable and the signal order repeatable; the
    caller signals leaves first so the closure it holds stays valid while it works.
    """
    root = int(pid)
    children_of: dict = {}
    try:
        names = os.listdir(proc_root)
    except OSError:
        return []
    for name in names:
        if not name.isdigit():
            continue
        child = int(name)
        if child <= 1 or child == root:
            continue
        parent = proc_ppid(child, proc_root)
        if parent is None:
            continue
        children_of.setdefault(parent, set()).add(child)
    found: set = set()
    frontier = [root]
    while frontier:
        current = frontier.pop()
        for child in children_of.get(current, ()):
            if child in found or child == root:
                continue
            found.add(child)
            frontier.append(child)
    return sorted(found)


# ---------------------------------------------------------------------------
# verified pid
# ---------------------------------------------------------------------------


def verified_pid(token: str, pid_dir: str = DEFAULT_PID_DIR,
                 proc_root: str = DEFAULT_PROC_ROOT):
    """``(pid, None)`` when the pidfile's pid is provably OURS, else ``(None, reason)``.

    Absence and unparsability are facts and share :data:`REFUSAL_NO_PIDFILE`; a pid
    whose ENVIRONMENT does not carry :data:`TOKEN_ENV_VAR` (or whose environment
    cannot be read) shares :data:`REFUSAL_PID_NOT_OURS`.  In both cases the caller
    kills NOTHING -- the C145 lesson generalised: verify the occupant before acting
    on a handle.

    The environment, not the cmdline: the wrapper's ``exec`` replaces argv wholesale,
    so a cmdline check refuses our OWN exec (measured live in a container).
    """
    path = pidfile_path(token, pid_dir)
    text = _read_text(path)
    if text is None:
        return None, REFUSAL_NO_PIDFILE
    try:
        pid = int(text.strip())
    except (TypeError, ValueError):
        return None, REFUSAL_NO_PIDFILE
    if pid <= 1:
        # pid 1 is never ours to signal, whatever the file says.
        return None, REFUSAL_PID_NOT_OURS
    environ = proc_environ(pid, proc_root)
    if environ is None or f"{TOKEN_ENV_VAR}={token}" not in environ:
        return None, REFUSAL_PID_NOT_OURS
    return pid, None


# ---------------------------------------------------------------------------
# the kill itself
# ---------------------------------------------------------------------------


def _receipt_refused(token: str, reason: str) -> dict:
    return {
        "killed": False,
        "method": METHOD,
        "reason": reason,
        "token": token,
        "pid": None,
        "final_state": None,
        "signalled": [],
        "skipped": [],
        "survivors": [],
    }


def kill_exec(token: str, pid_dir: str = DEFAULT_PID_DIR,
              proc_root: str = DEFAULT_PROC_ROOT,
              signal_process=None, sleep_fn=time.sleep, clock=time.monotonic,
              term_grace: float = TERM_GRACE_SECONDS, poll: float = POLL_SECONDS,
              deadline: float = KILL_DEADLINE_SECONDS,
              collect_descendants=None) -> dict:
    """Kill the exec that owns *token*, and return the STEP 3 receipt.

    Order is the contract: verify identity, COLLECT the descendant set, signal, then
    confirm death by state.  ``killed`` is never set from a signal returning
    successfully -- only from ``/proc/<pid>/status`` reading ``Z``/``X`` or the
    entry being gone.  A kill receipt that says killed while State said ``S`` is the
    same lie as the current pause, one layer further in.

    The set is bounded by the exec's own SESSION (D8): a descendant that changed
    its session (``setsid``) was detached on purpose and is reported in
    ``skipped`` instead of being signalled, and it never appears in ``survivors``
    -- that key means "still alive and still ours", so a running daemon the
    command was asked to leave behind cannot turn a completed kill negative.

    ``killed`` speaks for the whole SET, not for the parent: the survivors are read
    from ``/proc`` after the last signal, listed in ``survivors``, and any one of
    them keeps the verdict negative even when the parent is a zombie.  Survivors
    left after the TERM grace are SIGKILLed whether or not the parent is dead --
    gating that pass on the parent would let a compliant parent shield an obstinate
    child, which is the very hole this module was written to close.

    ``killed: false`` carries a named ``reason`` and the ``final_state`` actually
    observed: :data:`REASON_DEADLINE` when the budget expired before the KILL pass
    was reached, :data:`REASON_STILL_ALIVE` when it was reached and survivors
    remained.  No escalation to a container stop: a failed kill reports what it did
    and stops there.

    Injectable seams (all defaulted to the real thing): ``signal_process(pid,
    signum)``, ``sleep_fn``, ``clock``, and ``collect_descendants(pid)`` -- the last
    exists so a test can assert the ORDER "walk, then signal", not only the outcome.
    """
    _require_safe_token(token)
    if signal_process is None:
        def signal_process(target, signum):
            os.kill(target, signum)

    started = clock()
    hard_deadline = started + deadline

    pid, refusal = verified_pid(token, pid_dir, proc_root)
    if pid is None:
        return _receipt_refused(token, refusal)

    collect = collect_descendants or (lambda target: descendants(target, proc_root))
    # BEFORE any signal: once the parent dies its children are reparented to PID 1
    # and no walk can find them again.
    tree = [member for member in collect(pid) if member > 1 and member != pid]
    # D8: the walk FOLLOWS PARENT LINKS, which a detached (``setsid``) child keeps,
    # so the raw closure is wider than this exec's lifecycle.  Narrow it to the
    # exec's own session BEFORE signalling, and report what was left out.
    session = proc_sid(pid, proc_root)
    in_scope, skipped = split_by_session(tree, session, proc_root)
    # Leaves first, parent last: signalling the parent first would reparent the rest
    # mid-sequence and turn the set we hold into a set of drifting pids.
    order = sorted(set(in_scope)) + [pid]

    signalled: list = []

    def _signal(target: int, signum) -> None:
        if target <= 1:
            return
        try:
            signal_process(target, signum)
        except (ProcessLookupError, PermissionError):
            return
        except OSError:
            return
        if target not in signalled:
            signalled.append(target)

    for target in order:
        _signal(target, signal.SIGTERM)

    term_deadline = min(started + term_grace, hard_deadline)
    alive = _alive(order, proc_root)
    while alive and clock() < term_deadline:
        sleep_fn(max(0.0, min(poll, term_deadline - clock())))
        alive = _alive(order, proc_root)

    deadline_hit = False
    if alive:
        if clock() >= hard_deadline:
            # The budget ran out before the KILL pass was even reached: report the
            # stage we got through, and who lived, rather than imply an escalation
            # that was never issued.
            deadline_hit = True
        else:
            # The PARENT'S state must not gate this pass: a compliant parent would
            # then cancel the escalation for an obstinate child, and the child doing
            # the actual work is what has to die.
            for target in alive:
                _signal(target, signal.SIGKILL)
            while alive and clock() < hard_deadline:
                sleep_fn(max(0.0, min(poll, hard_deadline - clock())))
                alive = _alive(order, proc_root)

    survivors = sorted(alive)
    killed = not survivors
    final_state = read_state(pid, proc_root)
    receipt = {
        "killed": killed,
        "method": METHOD,
        "token": token,
        "pid": pid,
        "signalled": signalled,
        # Deliberately NOT signalled (D8).  A skipped pid is neither a signal nor a
        # survivor: ``survivors`` means "still alive AND ours to stop", so a
        # detached process left running can never make this receipt negative.
        "skipped": sorted(skipped),
        "final_state": final_state,
        "survivors": survivors,
    }
    if killed:
        # PARENT-ONLY: a vanished parent entry means somebody reaped it, while a
        # child's entry vanishing is the ordinary shape.
        receipt["reaped"] = reaped_from_state(final_state)
    else:
        receipt["reason"] = REASON_DEADLINE if deadline_hit else REASON_STILL_ALIVE
    return receipt


# ---------------------------------------------------------------------------
# DELIVERY: how this file reaches a container that has no worktree
# ---------------------------------------------------------------------------


def remote_source() -> str:
    """This file's SOURCE, to be shipped as ONE argv element to ``python -c``.

    The target container has no worktree, so ``python -m infra.container_exec_kill``
    cannot work there -- there is no ``infra/`` to import.  Read from ``__file__``
    rather than embedded in the caller, so the code that runs in the container IS
    this file, byte for byte, with no second copy to drift.
    """
    return Path(__file__).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# CLI: the STEP 4 wiring runs THIS inside the container, as a second exec
# ---------------------------------------------------------------------------


def _cli_argv(argv):
    """The arguments to parse, for BOTH ways this module is started.

    ``python -m infra.container_exec_kill --token T`` and
    ``python -c <this file> --token T`` differ only in ``sys.argv[0]``: the module
    path under ``-m``, the literal ``"-c"`` under ``-c``.  In both cases the real
    arguments are ``sys.argv[1:]``, so an explicit ``argv`` (a test, an embedder)
    wins and ``None`` means "read the command line".
    """
    if argv is not None:
        return list(argv)
    return list(sys.argv[1:])


def _token_argument(value: str) -> str:
    """argparse type for ``--token``: an unsafe token is a USAGE error (exit 2),
    never a traceback raised from inside the kill."""
    try:
        return _require_safe_token(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def main(argv=None) -> int:
    """``--token T [--pid-dir D] [--deadline S]``, started either way.

    Prints ONE JSON receipt object on stdout and returns 0.  A REFUSAL is a receipt
    too and prints the same way -- as JSON, never as a traceback -- because the
    caller parses stdout: an exception would force it to guess the verdict.

    Runs with nothing but the standard library and this file, so it works inside a
    container that has no worktree.  The DELIVERY form the wiring uses is
    ``python -c <:func:`remote_source`> --token T``, which runs this module as
    ``__main__``; ``python -m infra.container_exec_kill --token T`` is the HUMANS
    form and needs ``infra/`` importable.  Both parse the same arguments -- see
    :func:`_cli_argv`.
    """
    parser = argparse.ArgumentParser(
        prog="python -m infra.container_exec_kill",
        description="Kill the container exec that owns a token; print the receipt.",
    )
    parser.add_argument("--token", required=True, type=_token_argument,
                        help="the token the wrapper embedded in its argv")
    parser.add_argument("--pid-dir", default=DEFAULT_PID_DIR,
                        help=f"directory the wrapper wrote its pidfile into "
                             f"(default {DEFAULT_PID_DIR})")
    parser.add_argument("--deadline", type=float, default=KILL_DEADLINE_SECONDS,
                        help="hard budget for the whole kill, in seconds "
                             f"(default {KILL_DEADLINE_SECONDS})")
    arguments = parser.parse_args(_cli_argv(argv))

    receipt = kill_exec(arguments.token, pid_dir=arguments.pid_dir,
                        deadline=arguments.deadline)
    print(json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
