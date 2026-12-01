"""Control-plane ledger — append-only audit receipts for control actions.

What this module is
-------------------
Every control action taken on a running worker or session (pause, resume, stop,
timeout kill, permission denial, ...) eventually has to answer three questions:
*who decided this*, *where in the code was it decided*, and *what happened*.
The control ledger is the single append-only answer: one JSON object per line,
one file per UTC day, one directory per workspace::

    <vault_root>/workspaces/<workspace_id>/control/control-YYYYMMDD.jsonl

``<vault_root>`` is resolved at call time through
``thoughtmachine.vault.vault_root`` -- the same per-workspace precedent as
``thoughtmachine.container_record.storage.containers_dir`` -- so
``THOUGHTMACHINE_VAULT_ROOT`` keeps working and stays patchable in tests.

FAIL-CLOSED SCOPE CONTRACT
--------------------------
``workspace_id`` is REQUIRED to write.  A record with ``None``/blank scope is
NOT downgraded to a global file: it is dropped, an ERROR naming the missing
scope is logged, and :func:`record` returns ``None``.  A global fallback would
silently break workspace isolation (workspace B's reader would see A's
decisions), which is worse than losing one audit line.

``actor`` is deliberately NOT covered by that rule.  A line with no ``actor``
is WEAKER EVIDENCE, but it is not a LEAK: the line still names its workspace,
so it cannot cross the isolation boundary the rule above protects.  A missing
or blank ``actor`` is therefore WARNED once per kind (see
:func:`_warn_missing_actor`) and the line is STILL WRITTEN -- dropping it would
throw away the ``outcome`` and the ``root``, which are the two things nobody
can re-derive later, in order to punish a field that only weakens the
attribution.

SCOPE PROPAGATION -- AND THE FAILURE THIS DESIGN CAN STILL HAVE
---------------------------------------------------------------
:func:`scope` parks the five fields a control action needs (``workspace_id``,
``session_id``, ``worker_name``, ``instance_id``, ``actor``) in a ``contextvars``
``ContextVar``, so a call site does not thread them down every stack.
:func:`record` fills ONLY the gaps from it -- an explicit argument always wins
-- and a missing ``workspace_id`` in BOTH places is still fail-closed.

**The scope is per thread and per context, and a new thread does NOT inherit
it.**  A brand-new ``threading.Thread`` starts with the UNSET scope (it sees
the ContextVar's default, not its creator's value); an ``asyncio`` task starts
with a COPY of the context that existed when it was created.  So a worker turn,
timer thread or pool thread that never opens its own scope records NOTHING:
every :func:`record` call there drops its line, logs ERROR and returns
``None``.  Silent scope loss is the one failure this design can still have, and
there is deliberately no fallback -- inferring the workspace from a global
would be the isolation break described above.  The remedy is at the call site:
open ``scope(...)`` at the entry point of every new thread or task that records
control actions (see ``tools/workspace/worker_thread.py``, ``WorkerThread.run``
wrapping its turn).

That is also why the scope is a ``ContextVar`` and not a module-level dict: a
dict is process-global, so one thread's (or one worker's) scope would be read
by another thread's records -- the F4 workspace-isolation failure in miniature.
S5 in ``tests/test_control_ledger.py`` is the receipt for that.

NEVER-RAISES CONTRACT
---------------------
:func:`record` is called from control paths -- pause/resume/stop and the tool
dispatcher -- so it MUST NOT raise into them: not on an unserialisable value,
not on an unwritable disk, not on a misbehaving sink.  Every failure is logged
(ERROR for the write, WARNING for a sink) and :func:`record` returns ``None``.
Only the path helpers (:func:`ledger_dir`, :func:`ledger_path`) and
:func:`register_sink` / :func:`unregister_sink` (which refuse a non-callable)
may raise: they are called from setup paths, not from a control action.

SINKS
-----
:func:`register_sink` adds an in-process observer invoked with the record dict
AFTER the line has been appended and flushed.  Sinks are isolated from each
other: one that raises is logged (WARNING, carrying its exception) and the
remaining sinks still run.  Sinks are observers, not pipeline stages -- they
cannot veto or change a record (treat the dict you are handed as read-only).

A sink that installed ITSELF may stand down again through
:func:`unregister_sink`: a process-wide install has to be reversible, or a
reload (or a test boundary) leaks a second registration of the same callback
and every later record is delivered to it twice.  Unregistering is a
SETUP-time operation, not a runtime one -- see the function's own docstring.

DURABILITY LIMITATIONS -- read before trusting the file
-------------------------------------------------------
* **No fsync.** The line is written and flushed to the OS, not forced to stable
  storage.  A process crash, kernel panic or power loss can lose the tail of a
  file (and rarely leave a torn last line).  :func:`read_recent` skips
  unparseable lines instead of dying on them, but a lost line is lost.
* **No cross-process locking.** There is no ``flock``: concurrent appenders in
  one workspace rely on O_APPEND single-write atomicity (POSIX will not
  interleave the bytes of a write this small; it says nothing about ordering).
  In-process appends are serialised with an ``RLock``.
* **No size rotation.** Files are day-partitioned, so a file cannot grow beyond
  the actions of the day it covers, and rotation would additionally break the
  simple "file names in order are times in order" read contract of
  :func:`read_recent`.

Why the append is not delegated to ``agent.logging.streams.JsonlStreamWriter``
-----------------------------------------------------------------------------
It cannot honour the never-raises contract: its ``write()`` ends in
``except Exception: pass``, so :func:`record` could never learn that a write
failed -- it could never log the ERROR and never return ``None`` it just
promised.  It also injects an unrelated envelope (``logger``, ``pid``,
``thread_id``, ``worker_id``, ``query_id``, ...) and does not sort keys.  The
three lines this module actually needs -- ``open(path, "a")``, one ``write``,
``flush`` -- are written here instead.
"""

from __future__ import annotations

import json
import logging
import sys
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

logger = logging.getLogger(__name__)

#: Schema version of a ledger line.  Bump when a field changes meaning; readers
#: are expected to tolerate unknown extra keys.
SCHEMA_VERSION = 1

WORKSPACES_SUBDIR = "workspaces"
CONTROL_SUBDIR = "control"
FILE_PREFIX = "control-"
FILE_SUFFIX = ".jsonl"

#: Repo root, resolved ONCE at import from this file's own location
#: (``<repo>/agent/control_ledger.py`` -> its parent's parent).  :func:`root_here`
#: makes a caller's path relative to this, so a recorded root reads
#: ``agent/core/state.py:591`` and not an absolute path that depends on where the
#: process happened to start.
_REPO_ROOT = Path(__file__).resolve().parent.parent

# In-process observers, delivered to after every successful append.
_sinks: list[Callable[[dict], None]] = []
_sinks_lock = threading.RLock()

# Serialises the append itself: one thread at a time inside this process.
_write_lock = threading.RLock()

# Kinds already warned about a missing ``root`` -- the warning is per kind, once.
_root_warned_kinds: set[str] = set()
_warn_lock = threading.Lock()

# Kinds already warned about a missing ``actor`` -- per kind, once, and with its
# OWN set and lock: an unattributed record is warned about on a different rule
# (weak evidence) than a rootless one, so the two must not share a budget.
_actor_warned_kinds: set[str] = set()
_actor_warn_lock = threading.Lock()

# The ambient scope: per thread, per context.  Its unset value is ``None`` -- NOT
# a shared empty dict -- so no caller can mutate the default it reads.
_scope_var: "ContextVar[dict | None]" = ContextVar("control_ledger_scope", default=None)


# ── Time helpers ──────────────────────────────────────────────────────────────


def _utcnow() -> datetime:
    """Current time as an aware UTC ``datetime``.

    Kept behind a module-level indirection so the day-file rollover can be
    exercised without a ``when=`` parameter on :func:`record` (which takes its
    day from the clock, exactly as production does).
    """
    return datetime.now(timezone.utc)


def _as_utc(when: "datetime | date | float | str | None") -> datetime:
    """Coerce *when* to an aware UTC ``datetime``.

    Accepts ``None`` (now), an aware/naive ``datetime`` (a naive one is taken
    to be UTC), a ``date``, a numeric epoch, or an ISO-8601 string.

    Raises:
        TypeError: *when* is none of the above.
    """
    if when is None:
        return _utcnow()
    if isinstance(when, datetime):
        if when.tzinfo is None:
            return when.replace(tzinfo=timezone.utc)
        return when.astimezone(timezone.utc)
    if isinstance(when, date):  # datetime is a date subclass -> checked above
        return datetime(when.year, when.month, when.day, tzinfo=timezone.utc)
    if isinstance(when, (int, float)):
        return datetime.fromtimestamp(float(when), tz=timezone.utc)
    if isinstance(when, str):
        parsed = datetime.fromisoformat(when.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    raise TypeError(f"unsupported 'when' type: {type(when).__name__}")


# ── Paths ─────────────────────────────────────────────────────────────────────


def ledger_dir(workspace_id) -> Path:
    """Return ``<vault_root>/workspaces/<workspace_id>/control``.

    Resolved at call time via ``thoughtmachine.vault.vault_root`` so the
    ``THOUGHTMACHINE_VAULT_ROOT`` override is honoured.  Pure path arithmetic:
    nothing is created and nothing is read.
    """
    # Local import: the vault root must be resolved per call (env change /
    # monkeypatch), never bound at import time.
    from thoughtmachine.vault import vault_root

    return Path(vault_root()) / WORKSPACES_SUBDIR / str(workspace_id) / CONTROL_SUBDIR


def ledger_path(workspace_id, when=None) -> Path:
    """Return the day file ``control-YYYYMMDD.jsonl`` (UTC) for *when*.

    *when* defaults to now; see :func:`_as_utc` for the accepted forms.  Pure
    path arithmetic: the file (and its directory) may not exist yet.
    """
    day = _as_utc(when)
    return ledger_dir(workspace_id) / f"{FILE_PREFIX}{day.strftime('%Y%m%d')}{FILE_SUFFIX}"


# ── Scope ─────────────────────────────────────────────────────────────────────


def current_scope() -> dict:
    """Return a COPY of the ambient scope; ``{}`` when no scope is set.

    A copy, not a reference: a caller can hand the dict around without mutating
    the ambient scope, and ``{}`` is a fresh dict per call, so the no-scope
    answer is not a shared mutable default either.
    """
    return dict(_scope_var.get() or {})


@contextmanager
def scope(**fields) -> "Iterator[dict]":
    """Merge *fields* into the ambient scope for the duration of the block.

    :func:`record` reads ``workspace_id``, ``session_id``, ``worker_name``,
    ``instance_id`` and ``actor`` from the ambient scope when its own argument
    for that field is ``None``; anything else stored here is carried but never
    consumed.  An explicit argument always wins over the scope.

    Nesting merges over the enclosing scope and restores it EXACTLY on exit:
    the previous value is saved and restored through the ``ContextVar`` token,
    never cleared -- including when the block raises.

    Per thread, per context: a NEW thread does not inherit the scope, so every
    thread or task that records control actions must open its own (see the
    module docstring).

    Yields:
        A copy of the scope in force inside the block; mutating it changes
        nothing.
    """
    token = _scope_var.set({**(_scope_var.get() or {}), **fields})
    try:
        yield current_scope()
    finally:
        _scope_var.reset(token)


# ── Root capture ──────────────────────────────────────────────────────────────

def root_here() -> str:
    """The ``file:line`` of the CALLER, read at the moment the record is made.

    A hardcoded ``"agent/core/state.py:589"`` literal is true on the day it is
    typed and becomes a LIE the first time the surrounding code is edited: the
    call site drifts, the literal does not, and the receipt then names a line
    that took no decision at all.  That matters because of this module's own
    rule -- an audit record without a stated root is a rumour (see the ``root``
    argument of :func:`record`) -- and a STALE root is worse than a missing one:
    a rumour tells you nothing, while a stale root is a false accusation against
    code that is innocent.  So the root is not written down in advance; it is
    taken from the frame making the record, at the moment it is made.

    Use it at the call site::

        record("restriction_set", outcome="applied", root=root_here())

    Returns:
        ``"<repo-relative-path>:<line>"`` -- e.g. ``"agent/core/state.py:591"``
        -- for the frame that called this function.  A caller living outside the
        repo (a copy under a tmp dir, say) keeps its absolute path instead of
        losing its root to an exception.

    Never raises: any unexpected failure degrades to ``"<module>:unknown"``.  A
    root that is merely unhelpful still beats a control action that fails
    because its own bookkeeping did.
    """
    try:
        frame = sys._getframe(1)
        filename = frame.f_code.co_filename
        lineno = frame.f_lineno

        path = Path(filename)
        try:
            absolute = path.resolve()
        except (OSError, RuntimeError):
            # An unreadable path (or a symlink loop) must not cost the record
            # its root: fall through with the path as given.
            absolute = path

        try:
            shown = str(absolute.relative_to(_REPO_ROOT))
        except ValueError:
            # Outside the repo: show where it really is.
            shown = str(absolute)

        return f"{shown}:{lineno}"
    except Exception:  # noqa: BLE001 -- the never-raises contract above
        return f"{__name__}:unknown"


# ── Recording ─────────────────────────────────────────────────────────────────


def record(
    kind,
    *,
    actor=None,
    target=None,
    reason=None,
    root=None,
    outcome=None,
    session_id=None,
    workspace_id=None,
    worker_name=None,
    instance_id=None,
    extra=None,
) -> "dict | None":
    """Append one control-action receipt to the workspace ledger.

    Args:
        kind: The action, e.g. ``"pause"``, ``"resume"``, ``"stop"``,
            ``"timeout_kill"``, ``"permission_denied"``.
        actor: Who took the decision (``"operator"``, ``"agent:session:<id>"``,
            a tool name, ...).  When omitted, the ambient :func:`scope` value is
            used; a missing or blank actor is WARNED once per kind (it is not
            fail-closed -- see the module docstring for why weak attribution
            is not an isolation leak) and the line is STILL WRITTEN.
        target: What the action was applied to (worker name, container id, ...).
        reason: The human reason, when there is one.
        root: The ``file:line`` that took the decision.  Omitting it records
            ``root: None`` and emits a WARNING (once per kind): an audit record
            without a root is a rumour.
        outcome: What happened (``"applied"``, ``"refused"``, ``"noop"``, ...).
        session_id: Owning agent session, if any.
        workspace_id: Owning workspace.  REQUIRED to write -- see the
            fail-closed scope contract in the module docstring.  When omitted,
            the ambient :func:`scope` value is used.
        worker_name: Worker the action targeted, if any.
        instance_id: Runtime/container instance, if any.
        extra: Free-form JSON-serialisable dict for kind-specific detail.  Do
            not use it to shadow the reserved keys above; it is nested under
            the ``"extra"`` key.

    Each of ``session_id`` / ``workspace_id`` / ``worker_name`` /
    ``instance_id`` falls back to the ambient :func:`scope` ONLY when the
    argument is ``None``; an explicit value (even a blank one) always wins.

    Returns:
        The record dict that was appended, or ``None`` when nothing was
        written (missing workspace scope, or the append failed).  This function
        never raises: a control action must not fail because the audit trail
        could not be written.
    """
    # Fill ONLY the gaps from the ambient scope: an explicit argument always
    # wins, so a caller that knows its workspace is never overridden by one.
    ambient = _scope_var.get()
    if ambient:
        if actor is None:
            actor = ambient.get("actor")
        if workspace_id is None:
            workspace_id = ambient.get("workspace_id")
        if session_id is None:
            session_id = ambient.get("session_id")
        if worker_name is None:
            worker_name = ambient.get("worker_name")
        if instance_id is None:
            instance_id = ambient.get("instance_id")

    if workspace_id is None or not str(workspace_id).strip():
        logger.error(
            "control ledger: refusing to record kind=%r -- no workspace_id "
            "supplied (missing scope=%r); nothing written. Fail-closed: there "
            "is no global ledger to fall back to, because a shared file would "
            "leak one workspace's control decisions into another's view.",
            kind,
            workspace_id,
        )
        return None

    # Not named ``scope``: that is now this module's ambient-scope API.
    workspace = str(workspace_id).strip()

    if root is None or not str(root).strip():
        _warn_missing_root(kind)

    if actor is None or not str(actor).strip():
        _warn_missing_actor(kind)

    now = _utcnow()
    entry = {
        "v": SCHEMA_VERSION,
        "ts": now.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "ts_epoch": now.timestamp(),
        "kind": kind,
        "actor": actor,
        "target": target,
        "reason": reason,
        "root": root,
        "outcome": outcome,
        "session_id": session_id,
        "workspace_id": workspace,
        "worker_name": worker_name,
        "instance_id": instance_id,
        "extra": extra,
    }

    try:
        path = ledger_path(workspace, when=now)
        # sort_keys: a stable byte layout makes the file diffable and lets a
        # test pin the exact on-disk line.  default=str: an odd value degrades
        # to its repr instead of raising into the control action.
        line = json.dumps(entry, sort_keys=True, ensure_ascii=False, default=str) + "\n"
        with _write_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()  # to the OS, not to disk -- see the durability note
    except Exception as exc:  # never raise into a control action
        logger.error(
            "control ledger: append failed for kind=%r workspace=%r: %s: %s",
            kind,
            workspace,
            type(exc).__name__,
            exc,
        )
        return None

    _fan_out(entry)
    return entry


def read_recent(workspace_id, limit: int = 200) -> "list[dict]":
    """Return up to *limit* most recent records of *workspace_id*.

    Isolation is a read property too: ONLY that workspace's directory is
    opened, so another workspace's records cannot leak into the result.  Day
    files are read in name order (which is time order) and the returned list is
    oldest-first, truncated to the last *limit* entries.

    Tolerant by design: a missing directory, an unreadable file or a torn/
    unparseable line (see the durability note in the module docstring) is
    logged and skipped, never raised.  ``limit <= 0`` returns ``[]``.
    """
    if limit is None or int(limit) <= 0:
        return []

    directory = ledger_dir(workspace_id)
    try:
        files = sorted(
            p for p in directory.glob(f"{FILE_PREFIX}*{FILE_SUFFIX}") if p.is_file()
        )
    except OSError as exc:
        logger.warning("control ledger: cannot list %s: %s", directory, exc)
        return []

    records: list[dict] = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning("control ledger: cannot read %s: %s", path, exc)
            continue
        for lineno, raw in enumerate(text.splitlines(), start=1):
            raw = raw.strip()
            if not raw:
                continue
            try:
                parsed = json.loads(raw)
            except ValueError as exc:
                logger.warning(
                    "control ledger: skipping unparseable line %s:%d: %s",
                    path,
                    lineno,
                    exc,
                )
                continue
            if isinstance(parsed, dict):
                records.append(parsed)

    return records[-int(limit) :]


# ── Sinks ─────────────────────────────────────────────────────────────────────


def register_sink(callback) -> None:
    """Register *callback* to observe every record (``callback(record_dict)``).

    Invoked after the line is appended, in registration order.  A non-callable
    is refused here rather than silently failing once per record.

    Raises:
        TypeError: *callback* is not callable.
    """
    if not callable(callback):
        raise TypeError(
            f"control ledger sink must be callable, got {type(callback).__name__}"
        )
    with _sinks_lock:
        _sinks.append(callback)


def unregister_sink(callback) -> bool:
    """Remove ONE previously registered *callback* -- the inverse of
    :func:`register_sink`.

    Removal is by equality of the callback (``list.remove`` semantics), under
    the same ``_sinks_lock`` as :func:`register_sink` and :func:`_fan_out`, so a
    fan-out in flight sees the list either before or after the removal and
    never half-removed.

    Production has exactly ONE caller today: the transport half
    (``web_ui/backend/control_event_sink.py``), which installs its sink
    process-wide and stands it down at a reload/test boundary.  This is NOT a
    way to silence a sink mid-record: a record already being fanned out
    finishes its delivery, and a control action must never be able to suppress
    its own audit observer.  Tests that want every sink gone use
    :func:`clear_sinks`.

    Args:
        callback: The callback to remove.

    Returns:
        ``True`` when the callback was registered and has been removed;
        ``False`` when it was not registered (a second unregister is a no-op
        returning ``False``, not an error -- an uninstall must be idempotent
        for a reload to be safe).

    Raises:
        TypeError: *callback* is not callable -- the same refusal as
            :func:`register_sink`.  A non-callable could never have been
            registered, so it is a caller bug, not an absent sink.
    """
    if not callable(callback):
        raise TypeError(
            f"control ledger sink must be callable, got {type(callback).__name__}"
        )
    with _sinks_lock:
        try:
            _sinks.remove(callback)
        except ValueError:
            return False
        return True


def clear_sinks() -> None:
    """Drop every registered sink.  TESTS ONLY -- a single sink stands down
    through :func:`unregister_sink`."""
    with _sinks_lock:
        _sinks.clear()


# ── Internals ─────────────────────────────────────────────────────────────────


def _warn_missing_root(kind) -> None:
    """WARN (once per *kind*) that a receipt carries no ``root``."""
    key = str(kind)
    with _warn_lock:
        if key in _root_warned_kinds:
            return
        _root_warned_kinds.add(key)
        logger.warning(
            "control ledger: kind=%r recorded without 'root' (the file:line "
            "that took the decision) -- an audit record without a root is a "
            "rumour; pass root=... at the call site. Warned once per kind.",
            key,
        )


def _warn_missing_actor(kind) -> None:
    """WARN (once per *kind*) that a receipt carries no ``actor``."""
    key = str(kind)
    with _actor_warn_lock:
        if key in _actor_warned_kinds:
            return
        _actor_warned_kinds.add(key)
        logger.warning(
            "control ledger: kind=%r recorded without 'actor' (who took the "
            "decision) -- the line is still written, but its attribution is "
            "weaker evidence; pass actor=... or open scope(actor=...) at the "
            "call site. Warned once per kind.",
            key,
        )


def _fan_out(entry: dict) -> None:
    """Deliver *entry* to every registered sink, isolated from each other."""
    with _sinks_lock:
        sinks = list(_sinks)
    for sink in sinks:
        try:
            sink(entry)
        except Exception as exc:  # a sink must never break the record or its peers
            logger.warning(
                "control ledger: sink %r raised %s: %s -- record kind=%r was "
                "already appended; remaining sinks are still called",
                sink,
                type(exc).__name__,
                exc,
                entry.get("kind"),
            )
