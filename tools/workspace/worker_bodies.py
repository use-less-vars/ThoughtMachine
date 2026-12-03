# tools/workspace/worker_bodies.py
"""Durable worker-BODY records, and the boot reaper that reads them (L3).

Why this module exists
----------------------
A worker body is an OS process. The only object that used to know its pid was
``ProcessWorkerRuntime`` -- held by the handle, held by the registry row -- so
when a stop could not kill the body and the row was popped, the pid was lost
and the process became unnameable: measured, a live child (pid 347906) that no
registry instance referenced and no sweep could find.

A reference is not a record. This module writes the smallest durable record
that makes a body findable WITHOUT the object that spawned it -- one JSON file
per body, named by pid -- and reaps the leftovers at the next boot.

The four rules the reaper obeys
-------------------------------
1. **Ownership is THIS SERVER INCARNATION, not the machine boot.** A record is
   left alone only when its ``server_pid`` equals this process's pid AND that
   pid's ``/proc`` starttime still equals the recorded ``server_starttime`` --
   a reused pid is not us. ``boot_id`` stays in the record as EVIDENCE, never
   as the ownership test: a server restart does not change the machine boot
   id, so a boot test would call every body the previous server leaked "ours"
   and the sweep could only ever act after a reboot, which already killed
   everything.
2. **Scope is THIS WORKSPACE.** Each workspace's records live inside its own
   directory, so one workspace cannot even see another's; and a record whose
   ``workspace_id`` is missing or differs from the sweeping workspace is
   refused, never signalled. Identity cannot decide this: a legitimate foreign
   body is alive, carries the spawn marker and matches its own starttime, so
   every fact the identity check reads is true of it too. Scope may not rest
   on the directory alone.
3. **Identity before the signal.** A stale pid is a CANDIDATE, never a target.
   It must be alive, its ``/proc/<pid>/cmdline`` must carry
   ``multiprocessing.spawn``, and its ``/proc/<pid>/stat`` field 22
   (``starttime``) must equal the recorded value. Only then is it signalled.
4. **Refusal beats a wrong kill.** Any doubt -- unreadable cmdline, missing or
   mismatched starttime, a corrupt record -- is logged and the record is KEPT.
   Killing a pid we cannot identify is a worse bug than the leak it would fix,
   because the pid may now belong to something else entirely.

Nothing here touches the worker journal: the records live in their own
directory, so no event schema changed.

Seams for testing
-----------------
Every ``/proc`` fact and the signal itself live on :class:`ProcTable`, which the
tests replace with a fake. No test needs a real process, and no test needs to
wait for a real death.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

_LOGGER = logging.getLogger(__name__)

#: Where the records live, overridable for tests and multi-profile setups.
#: The default is PER WORKSPACE (see :data:`RECORD_DIR_SEGMENTS`), so the
#: worker journal's schema is untouched and no workspace can see another's
#: records. The override, when set, is a single directory shared by every
#: workspace -- the scope check then does the isolating instead of the path.
BODY_RECORD_DIR_ENV = "TM_WORKER_BODY_DIR"

#: Where one workspace's records live, relative to that workspace's directory.
#: One directory per workspace: a workspace that cannot SEE another's records
#: cannot reap them either, which is the structural half of the scope rule.
RECORD_DIR_SEGMENTS = (".thoughtmachine", "runtime", "worker-bodies")

#: The kernel's boot identity, stamped into every record as EVIDENCE. It is
#: deliberately NOT the ownership test: a server restart keeps the same boot id,
#: so boot equality would call a previous server's leaked bodies "ours".
DEFAULT_BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"

DEFAULT_PROC_ROOT = "/proc"

#: Why identity work is impossible where :func:`procfs_available` answers
#: ``False``. The wording matches the rest of the repo, and the string is
#: carried into every payload and log line that had to stop because of it: a
#: silent "no bodies" would be indistinguishable from "no leaks".
PROCFS_REQUIRED_REASON = (
    "requires Linux procfs (/proc) to read a process state; not available on "
    "this platform"
)

#: The one string a spawned worker body's cmdline must carry. A pid whose
#: cmdline lacks it is not our body, whatever its other fields say.
SPAWN_MARKER = "multiprocessing.spawn"

#: Bounded wait for a signalled orphan to die, and its poll interval. A kill we
#: cannot verify is reported as such -- never assumed.
REAP_TIMEOUT_S = 2.0
REAP_POLL_S = 0.05

RECORD_SUFFIX = ".json"

#: ``SIGKILL`` where it exists, ``SIGTERM`` where it does not. A reaper that
#: refused to run at all on such a platform would leak the body it exists for.
_SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)


# ---------------------------------------------------------------------------
# Paths, boot identity, and the record files
# ---------------------------------------------------------------------------


def body_record_dir(
    directory: Optional[Any] = None, *, workspace_dir: Optional[Any] = None
) -> Path:
    """The directory holding one record per body. Pure; creates nothing.

    Resolution order: an explicit *directory* (the caller's own answer), the
    :data:`BODY_RECORD_DIR_ENV` override (tests, multi-profile setups), the
    workspace's own directory -- ``<workspace_dir>/.thoughtmachine/runtime/
    worker-bodies/`` -- and only then the vault-wide legacy directory, which
    receives nothing new but must stay readable.
    """
    if directory is not None:
        return Path(directory)
    override = os.environ.get(BODY_RECORD_DIR_ENV)
    if override:
        return Path(override).expanduser()
    if workspace_dir is not None:
        return Path(workspace_dir).joinpath(*RECORD_DIR_SEGMENTS)
    from thoughtmachine.vault import vault_root

    return vault_root() / "runtime" / "worker-bodies"


def workspace_body_record_dirs(
    base: Optional[Any] = None,
) -> List[Tuple[str, Path]]:
    """``[(workspace_id, record_dir)]`` for every workspace in the vault.

    The sweep's unit of work: one directory AND one id per workspace, so the
    reaper never needs a cross-workspace kill to do its job -- and must never
    have one. Never raises; a vault with no ``workspaces/`` answers ``[]``,
    which makes the boot sweep a clean no-op on a fresh install.
    """
    if base is None:
        try:
            from thoughtmachine.vault import vault_root

            base = vault_root() / "workspaces"
        except Exception:  # noqa: BLE001 - no vault means no workspaces
            return []
    try:
        base_path = Path(base)
        if not base_path.is_dir():
            return []
        entries = sorted(p for p in base_path.iterdir() if p.is_dir())
    except OSError as exc:
        _LOGGER.warning(
            "WORKER-BODY-WORKSPACES-UNREADABLE base=%s: %s: %s",
            base,
            type(exc).__name__,
            exc,
        )
        return []
    return [(entry.name, body_record_dir(workspace_dir=entry)) for entry in entries]


def read_boot_id(path: Any = DEFAULT_BOOT_ID_PATH) -> Optional[str]:
    """The current boot id, or ``None`` where the platform has no such file.

    ``None`` is an honest answer and the reaper treats it as "I cannot prove
    any record is mine", not as "no records are mine": a record is only left
    alone when its ``boot_id`` POSITIVELY matches this one.
    """
    try:
        with open(path, "r", encoding="utf-8") as fh:
            value = fh.read().strip()
    except OSError:
        return None
    return value or None


def record_path(pid: int, directory: Optional[Any] = None) -> Path:
    """The record file for *pid*. One name per body, so a write is idempotent."""
    return body_record_dir(directory) / f"{int(pid)}{RECORD_SUFFIX}"


def _parse_stat_starttime(raw: str) -> Optional[int]:
    """Field 22 (``starttime``) of ``/proc/<pid>/stat``, or ``None``.

    ``comm`` (field 2) may contain spaces AND parentheses, so nothing may be
    split from the left. Everything after the LAST ``)`` is the fixed-width
    remainder, whose first field is field 3 -- hence ``22 - 3``.
    """
    close = raw.rfind(")")
    if close < 0:
        return None
    fields = raw[close + 1:].split()
    try:
        return int(fields[19])
    except (IndexError, ValueError):
        return None


class ProcTable:
    """Every ``/proc`` fact the identity check needs, plus the signal itself.

    The seam the tests replace: :meth:`sigkill` is the ONLY thing here that can
    affect a process, and it is never called until :func:`identify_body` has
    answered positively.
    """

    def __init__(
        self,
        root: Any = DEFAULT_PROC_ROOT,
        *,
        sigkill: Optional[Callable[[int], None]] = None,
        sleep: Optional[Callable[[float], None]] = None,
        monotonic: Optional[Callable[[], float]] = None,
    ) -> None:
        self.root = Path(root)
        self._sigkill = sigkill if sigkill is not None else _real_sigkill
        self._sleep = sleep if sleep is not None else time.sleep
        self._monotonic = monotonic if monotonic is not None else time.monotonic

    # -- reads ---------------------------------------------------------

    def cmdline(self, pid: int) -> Optional[str]:
        """The process's argv joined by spaces, or ``None`` if unreadable."""
        try:
            raw = (self.root / str(int(pid)) / "cmdline").read_bytes()
        except (OSError, ValueError):
            return None
        return raw.replace(b"\x00", b" ").decode("utf-8", "replace").strip()

    def starttime(self, pid: int) -> Optional[int]:
        """Field 22 of ``/proc/<pid>/stat``, or ``None`` if unreadable."""
        try:
            raw = (self.root / str(int(pid)) / "stat").read_text(
                encoding="utf-8", errors="replace"
            )
        except (OSError, ValueError):
            return None
        return _parse_stat_starttime(raw)

    def alive(self, pid: int) -> bool:
        """Whether *pid* exists. An UNANSWERABLE probe answers ``True``.

        The distinction matters in one direction only: ``False`` is read by the
        reaper as "the body is verified gone" and drops the record. So a probe
        that cannot answer must never produce ``False`` -- it produces ``True``,
        the identity check then fails, and the record is kept with a WARNING.
        """
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True  # exists, just not ours to signal
        except (OSError, ValueError):
            return True
        return True

    # -- the one write -------------------------------------------------

    def sigkill(self, pid: int) -> None:
        """SIGKILL *pid*. Raises if it cannot be signalled."""
        self._sigkill(int(pid))

    # -- time ----------------------------------------------------------

    def monotonic(self) -> float:
        return self._monotonic()

    def sleep(self, seconds: float) -> None:
        self._sleep(seconds)


def _real_sigkill(pid: int) -> None:
    os.kill(pid, _SIGKILL)


def procfs_available(proc: Optional[ProcTable] = None) -> bool:
    """Whether this machine's process table can answer identity questions.

    PROBED, never inferred from ``sys.platform`` or ``os.name``: the question is
    not "which OS is this" but "can the table I would read answer at all". The
    probe is the smallest one that separates the two cases and the one that
    matters -- our OWN process's ``starttime``. A table that cannot report the
    starttime of the very process asking cannot report anyone's, and every
    identity and ownership decision here rests on exactly that number.

    ``False`` is a capability statement, NOT a measurement: on such a platform
    nothing may be called dead, foreign or ours, so callers must say "I cannot
    tell" (``None``, or a refusal) instead of reporting an empty answer.
    """
    proc = proc if proc is not None else ProcTable()
    try:
        return proc.starttime(os.getpid()) is not None
    except Exception:  # noqa: BLE001 - an unprobeable table is an absent one
        return False


def write_body_record(
    payload: Dict[str, Any],
    *,
    directory: Optional[Any] = None,
    workspace_dir: Optional[Any] = None,
    proc: Optional[ProcTable] = None,
) -> Optional[Path]:
    """Persist one body record ATOMICALLY; return its path, or ``None``.

    Called at the instant a body is spawned, before the handshake that could
    fail and strand it. ``starttime`` is read here rather than trusted from
    *payload* when absent, and ``server_pid`` / ``server_starttime`` are stamped
    from THIS process: those three fields are what a later reaper uses to decide
    identity and ownership. ``boot_id`` is stamped too, but only as evidence --
    it names the machine boot, not the server run, so it cannot decide whether a
    record is still ours (a restart does not change it).

    Never raises. A record that could not be written is a WARNING, not a failed
    spawn: refusing to start a worker because a diagnostic side-file was
    unwritable would turn a loss of findability into a loss of the feature. The
    caller keeps its reference either way; this file only widens the net.
    """
    proc = proc if proc is not None else ProcTable()
    try:
        pid = int(payload.get("pid"))
    except (TypeError, ValueError):
        _LOGGER.warning(
            "WORKER-BODY-RECORD-SKIPPED: payload has no usable pid (%r)",
            payload.get("pid"),
        )
        return None
    record: Dict[str, Any] = dict(payload)
    record["pid"] = pid
    if not record.get("boot_id"):
        record["boot_id"] = read_boot_id()
    if not record.get("started_at"):
        record["started_at"] = time.time()
    if record.get("starttime") is None:
        record["starttime"] = proc.starttime(pid)
    # The OWNERSHIP anchor: which server process wrote this record. The reaper
    # leaves a record alone only when this pid is still ours AND its starttime
    # still matches -- a reused pid is not us (rule 1).
    if record.get("server_pid") is None:
        record["server_pid"] = os.getpid()
    if record.get("server_starttime") is None:
        record["server_starttime"] = proc.starttime(os.getpid())
    directory_path = body_record_dir(directory, workspace_dir=workspace_dir)
    try:
        directory_path.mkdir(parents=True, exist_ok=True)
        path = record_path(pid, directory_path)
        # temp file in the SAME directory, then ``os.replace``: a reader sees
        # the whole record or no record, never half of one.
        handle, tmp_name = tempfile.mkstemp(
            dir=str(directory_path), prefix=f".{pid}-", suffix=".tmp"
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as fh:
                json.dump(record, fh, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except Exception as exc:  # noqa: BLE001 - a record may never fail a spawn
        _LOGGER.warning(
            "WORKER-BODY-RECORD-FAILED pid=%r: %s: %s -- the body is findable "
            "only through its reference until this is fixed",
            pid,
            type(exc).__name__,
            exc,
        )
        return None
    return path


def remove_body_record(
    pid: Any,
    *,
    directory: Optional[Any] = None,
    workspace_dir: Optional[Any] = None,
) -> bool:
    """Drop *pid*'s record. ``True`` means no record for it remains.

    Only ever called on a VERIFIED event (a death we proved, or a pid we proved
    gone): dropping a record for a body that may still be running is how a body
    becomes unnameable again.
    """
    if pid is None:
        return True
    try:
        path = record_path(
            int(pid), body_record_dir(directory, workspace_dir=workspace_dir)
        )
    except (TypeError, ValueError):
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return True
    except OSError as exc:
        _LOGGER.warning(
            "WORKER-BODY-RECORD-UNDELETED pid=%r: %s: %s", pid, type(exc).__name__, exc
        )
        return False
    return True


def load_body_records(*, directory: Optional[Any] = None) -> List[Dict[str, Any]]:
    """Every record on disk, oldest name first. Never raises.

    A corrupt or unreadable file is RETURNED as ``{"_error": ...}`` rather than
    skipped: a record nobody can read is still evidence that a body was
    spawned, and the reaper must refuse it out loud instead of pretending the
    directory held nothing.
    """
    directory_path = body_record_dir(directory)
    try:
        if not directory_path.is_dir():
            return []
        paths = sorted(p for p in directory_path.iterdir() if p.suffix == ".json")
    except OSError as exc:
        _LOGGER.warning(
            "WORKER-BODY-RECORDS-UNREADABLE dir=%s: %s: %s",
            directory_path,
            type(exc).__name__,
            exc,
        )
        return []
    records: List[Dict[str, Any]] = []
    for path in paths:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
        except Exception as exc:  # noqa: BLE001 - unreadable is a verdict, not a crash
            records.append(
                {"_error": f"{type(exc).__name__}: {exc}", "_path": str(path), "pid": None}
            )
            continue
        if not isinstance(loaded, dict):
            records.append(
                {
                    "_error": f"record is {type(loaded).__name__}, not an object",
                    "_path": str(path),
                    "pid": None,
                }
            )
            continue
        loaded.setdefault("_path", str(path))
        records.append(loaded)
    return records


# ---------------------------------------------------------------------------
# Identity -- the gate in front of every signal
# ---------------------------------------------------------------------------


def identify_body(
    record: Dict[str, Any], *, proc: Optional[ProcTable] = None
) -> Tuple[bool, str]:
    """Whether the pid in *record* is still the body that record describes.

    ``(True, reason)`` only when all three hold: the pid is alive, its cmdline
    carries :data:`SPAWN_MARKER`, and its ``starttime`` equals the recorded one.
    Everything else is ``(False, why)`` -- and callers must treat ``False`` as
    "do not touch this pid", never as "the body is gone".
    """
    proc = proc if proc is not None else ProcTable()
    error = record.get("_error")
    if error:
        return False, f"unreadable record ({error})"
    try:
        pid = int(record.get("pid"))
    except (TypeError, ValueError):
        return False, "record has no usable pid"
    if pid <= 0:
        return False, "record has no usable pid"
    if not proc.alive(pid):
        return False, "pid is gone"
    cmdline = proc.cmdline(pid)
    if cmdline is None:
        return False, "cmdline unreadable, so the pid cannot be identified"
    if SPAWN_MARKER not in cmdline:
        return False, f"cmdline lacks {SPAWN_MARKER!r}: {cmdline[:200]!r}"
    recorded_starttime = record.get("starttime")
    if recorded_starttime is None:
        return False, "record carries no starttime, so pid reuse cannot be ruled out"
    actual_starttime = proc.starttime(pid)
    if actual_starttime is None:
        return False, "starttime unreadable, so pid reuse cannot be ruled out"
    try:
        matches = int(actual_starttime) == int(recorded_starttime)
    except (TypeError, ValueError):
        return False, "starttime is not an integer"
    if not matches:
        return False, (
            f"starttime mismatch (recorded {recorded_starttime}, actual "
            f"{actual_starttime}): the pid has been reused"
        )
    return True, "identified"


def record_matches_workspace(
    record: Dict[str, Any], workspace_id: Optional[str]
) -> Tuple[bool, str]:
    """Whether *record* belongs to *workspace_id*. ``False`` means DO NOT TOUCH.

    The identity check cannot answer this one: a legitimate body of ANOTHER
    workspace is alive, carries :data:`SPAWN_MARKER` and matches its own
    starttime, so every fact identity reads is true of it too. Scope is decided
    from the record's own ``workspace_id``, and it fails CLOSED -- a missing id
    on either side is a refusal, never a wildcard.
    """
    recorded = record.get("workspace_id")
    if not recorded:
        return False, "record carries no workspace_id, so its workspace is unknown"
    if not workspace_id:
        return False, "the sweep was given no workspace_id, so nothing can be scoped"
    if str(recorded) != str(workspace_id):
        return False, (
            f"record belongs to workspace {recorded!r}, not {workspace_id!r}: "
            "another workspace's body is not ours to signal"
        )
    return True, "same workspace"


def record_is_ours(
    record: Dict[str, Any],
    *,
    proc: Optional[ProcTable] = None,
    server_pid: Optional[int] = None,
    server_starttime: Optional[int] = None,
) -> Tuple[bool, str]:
    """Whether *record* was written by THIS server process (rule 1).

    ``(True, ...)`` only when the recorded ``server_pid`` is this process's pid
    AND that pid's starttime still equals the recorded ``server_starttime``.
    The machine ``boot_id`` is deliberately NOT consulted: a server restart does
    not change it, so boot equality would call every leaked body "ours".

    ``False`` here means "an orphan candidate", not "kill it" -- the identity
    check still has to pass before any signal.
    """
    proc = proc if proc is not None else ProcTable()
    ours_pid = os.getpid() if server_pid is None else int(server_pid)
    try:
        recorded_pid = int(record.get("server_pid"))
    except (TypeError, ValueError):
        return False, "record carries no server_pid, so its owner cannot be identified"
    if recorded_pid != ours_pid:
        return False, (
            f"written by server pid {recorded_pid}, not this process ({ours_pid}): "
            "that owner is gone, so this body is an orphan candidate"
        )
    recorded_starttime = record.get("server_starttime")
    if recorded_starttime is None:
        return False, (
            "record carries no server_starttime, so this pid's reuse cannot be "
            "ruled out"
        )
    actual = proc.starttime(ours_pid) if server_starttime is None else server_starttime
    if actual is None:
        return False, (
            "this process's own starttime is unreadable, so its ownership "
            "cannot be proved"
        )
    try:
        matches = int(actual) == int(recorded_starttime)
    except (TypeError, ValueError):
        return False, "server starttime is not an integer"
    if not matches:
        return False, (
            f"server starttime mismatch (recorded {recorded_starttime}, actual "
            f"{actual}): this pid has been reused since the record was written"
        )
    return True, "this server incarnation"


#: The record's WRITER, in the three states the reaper must tell apart. A
#: record that does not say which server wrote it is neither ours nor a known
#: orphan: it is ``UNKNOWN_ORIGIN``, and that must refuse (rule 4), never fall
#: through to the identity check.
OUR_ORIGIN = "ours"
OTHER_ORIGIN = "other"
UNKNOWN_ORIGIN = "unknown"


def record_origin(
    record: Dict[str, Any],
    *,
    proc: Optional[ProcTable] = None,
    server_pid: Optional[int] = None,
) -> Tuple[str, str]:
    """Classify *record*'s WRITER as ``ours`` / ``other`` / ``unknown``.

    ``ours`` -- this server incarnation wrote it (rule 1: ``server_pid`` is
    this pid AND ``server_starttime`` still matches), so its owner may still
    exist and it is left alone.

    ``other`` -- the record names a DIFFERENT server incarnation, which is gone;
    a genuine orphan candidate, so it may proceed to the identity check.

    ``unknown`` -- ``server_pid`` / ``server_starttime`` is missing or
    unparseable, so nobody's ownership can be established. This is the state
    that must REFUSE: ":func:`identify_body` passes" only proves the pid is a
    worker body, not whose. Reporting it as plain ``ours=False`` would let it
    be killed as if it were a known orphan.
    """
    proc = proc if proc is not None else ProcTable()
    ours_pid = os.getpid() if server_pid is None else int(server_pid)
    try:
        int(record.get("server_pid"))
    except (TypeError, ValueError):
        return UNKNOWN_ORIGIN, (
            "record carries no usable server_pid, so the server that wrote it "
            "cannot be identified"
        )
    recorded_starttime = record.get("server_starttime")
    if recorded_starttime is None:
        return UNKNOWN_ORIGIN, (
            "record carries no server_starttime, so the server that wrote it "
            "cannot be identified"
        )
    try:
        int(recorded_starttime)
    except (TypeError, ValueError):
        return UNKNOWN_ORIGIN, (
            f"record's server_starttime {recorded_starttime!r} is not an "
            "integer, so the server that wrote it cannot be identified"
        )
    is_ours, reason = record_is_ours(record, proc=proc, server_pid=ours_pid)
    return (OUR_ORIGIN if is_ours else OTHER_ORIGIN), reason


def list_body_records(
    *,
    directory: Optional[Any] = None,
    workspace_id: Optional[str] = None,
    proc: Optional[ProcTable] = None,
) -> List[Dict[str, Any]]:
    """Read-only view of every body record (L3 part 3).

    Each entry answers the five questions a later ``CheckSystem`` surface needs:
    ``pid``, ``worker``, ``boot_id``, ``started_at``, ``alive``, ``identity_ok``
    -- plus ``reason`` (why identity did or did not hold) and ``ours``, which is
    true only for THIS server incarnation (rule 1), so a reader can tell a live
    body of ours from a leftover it must not touch. ``boot_id`` is reported as
    evidence and decides nothing.

    ``origin`` reports the same fact as three states -- ``ours`` / ``other`` /
    ``unknown`` (see :func:`record_origin`) -- so a reader never has to infer
    "whose body is this?" from a pair of booleans: ``unknown`` means the record
    does not name its writer at all, which the reaper REFUSES.

    ``instance`` / ``generation`` are passed straight through: which instance of
    a worker name a body is, and which spawn generation it belongs to, cannot be
    reconstructed from the pid once the record is all that is left. ``error``
    carries :func:`load_body_records`' verdict for an UNREADABLE file (``None``
    for a good one), so a consumer can report the corruption instead of reading
    the entry as a body that merely has no pid.

    *workspace_id* scopes the answer exactly as it scopes the reaper: it is
    reported through ``in_scope`` and never used to suppress an entry -- this is
    a read-only view, and hiding a record would hide the body it points at.

    Never raises; creates nothing.
    """
    proc = proc if proc is not None else ProcTable()
    entries: List[Dict[str, Any]] = []
    for record in load_body_records(directory=directory):
        try:
            pid: Optional[int] = int(record.get("pid"))
        except (TypeError, ValueError):
            pid = None
        alive = proc.alive(pid) if pid is not None else False
        identity_ok, reason = identify_body(record, proc=proc)
        ours, ours_reason = record_is_ours(record, proc=proc)
        origin, origin_reason = record_origin(record, proc=proc)
        in_scope, scope_reason = record_matches_workspace(record, workspace_id)
        generation = record.get("generation")
        if generation is None:
            # The spawn site writes both spellings of the same counter; a record
            # written before ``generation`` existed still answers from ``epoch``.
            generation = record.get("epoch")
        entries.append(
            {
                "pid": pid,
                "worker": record.get("worker"),
                "instance": record.get("instance"),
                "generation": generation,
                "error": record.get("_error"),
                "boot_id": record.get("boot_id"),
                "started_at": record.get("started_at"),
                "alive": alive,
                "identity_ok": identity_ok,
                "reason": reason,
                "workspace_id": record.get("workspace_id"),
                "ours": ours,
                "ours_reason": ours_reason,
                "origin": origin,
                "origin_reason": origin_reason,
                "in_scope": in_scope,
                "scope_reason": scope_reason,
                "path": record.get("_path"),
            }
        )
    return entries


# ---------------------------------------------------------------------------
# The boot reaper
# ---------------------------------------------------------------------------


def reap_orphan_bodies(
    *,
    directory: Optional[Any] = None,
    workspace_id: Optional[str] = None,
    proc: Optional[ProcTable] = None,
    timeout_s: Optional[float] = None,
    poll_s: Optional[float] = None,
) -> Dict[str, Any]:
    """Reap bodies a PREVIOUS server incarnation left behind. Never raises.

    For each record, in this order:

    * :func:`record_matches_workspace` fails -> WARNING, NO signal, record KEPT
      (``refused``). A foreign workspace's live body passes every identity
      fact, so it must be excluded by SCOPE before identity is even consulted.
    * :func:`record_origin` answers ``unknown`` -> the record does not name the
      server that wrote it, so ownership cannot be established at all: WARNING
      (``WORKER-BODY-ORPHAN-UNKNOWN-ORIGIN``), NO signal, record KEPT
      (``refused``). Identity alone would pass here, which is exactly why this
      state may not be folded into "not ours".
    * :func:`record_origin` answers ``ours`` -> this server incarnation owns it;
      untouched (``ours``).
    * pid not alive -> nothing to kill; the record is dropped (``disappeared``).
    * :func:`identify_body` fails -> WARNING, NO signal, record KEPT
      (``refused``). A pid we cannot identify may be somebody else's now.
    * identified -> SIGKILL, bounded wait, then verify. Death drops the record
      (``reaped``); survival keeps it and is logged (``failed``).

    One INFO summary at the end counts all of the above. The return value
    carries the same numbers plus ``details`` (one line per record) so a caller
    -- or a test -- can see the decision, not just the total.

    Where :func:`procfs_available` answers ``False`` the sweep still runs and
    still says, per record, exactly what it decided -- but it announces the
    capability gap once (``WORKER-BODY-REAPER-INERT``) and reports it in
    ``identity_supported`` / ``identity_unsupported_reason``: an empty sweep on
    such a platform means "could not look", not "nothing there".
    """
    proc = proc if proc is not None else ProcTable()
    timeout = REAP_TIMEOUT_S if timeout_s is None else max(float(timeout_s), 0.0)
    poll = REAP_POLL_S if poll_s is None else max(float(poll_s), 0.0)
    identity_supported = procfs_available(proc=proc)
    summary: Dict[str, Any] = {
        "seen": 0,
        "ours": 0,
        "reaped": 0,
        "refused": 0,
        "disappeared": 0,
        "failed": 0,
        "identity_supported": identity_supported,
        "identity_unsupported_reason": (
            None if identity_supported else PROCFS_REQUIRED_REASON
        ),
        "details": [],
    }
    details: List[str] = summary["details"]
    if not identity_supported:
        _LOGGER.info(
            "WORKER-BODY-REAPER-INERT platform=%s reason=%s: no process table to "
            "identify a body with, so nothing is signalled and every record is "
            "kept",
            sys.platform,
            PROCFS_REQUIRED_REASON,
        )
    for record in load_body_records(directory=directory):
        summary["seen"] += 1
        try:
            pid: Optional[int] = int(record.get("pid"))
        except (TypeError, ValueError):
            pid = None
        if pid is None or pid <= 0:
            summary["refused"] += 1
            reason = record.get("_error") or "record has no usable pid"
            _LOGGER.warning(
                "WORKER-BODY-ORPHAN-REFUSED pid=None path=%s: %s; record kept "
                "(an unreadable record still points at a body)",
                record.get("_path"),
                reason,
            )
            details.append(f"refused pid=None: {reason}")
            continue
        in_scope, scope_reason = record_matches_workspace(record, workspace_id)
        if not in_scope:
            summary["refused"] += 1
            _LOGGER.warning(
                "WORKER-BODY-ORPHAN-REFUSED pid=%s worker=%r workspace=%r: %s; "
                "NOT killed and the record is kept -- a body outside this "
                "workspace is not ours to signal",
                pid,
                record.get("worker"),
                record.get("workspace_id"),
                scope_reason,
            )
            details.append(f"refused pid={pid}: {scope_reason}")
            continue
        origin, origin_reason = record_origin(record, proc=proc)
        if origin == UNKNOWN_ORIGIN:
            # The record does not say which server wrote it, so this body is
            # neither ours nor a known orphan. Refuse: the identity check below
            # would pass (alive, spawn marker, own starttime) and that only
            # proves it IS a body, never whose.
            summary["refused"] += 1
            _LOGGER.warning(
                "WORKER-BODY-ORPHAN-UNKNOWN-ORIGIN pid=%s worker=%r "
                "server_pid=%r server_starttime=%r: %s; NOT killed and the "
                "record is kept -- a body whose owner cannot be identified "
                "must not be signalled",
                pid,
                record.get("worker"),
                record.get("server_pid"),
                record.get("server_starttime"),
                origin_reason,
            )
            details.append(f"refused pid={pid}: unknown origin ({origin_reason})")
            continue
        if origin == OUR_ORIGIN:
            # Ours: this server incarnation wrote it, so its owner may still
            # exist. (The machine boot id decides nothing here -- a restart
            # keeps it, so it would protect every leaked body forever.)
            summary["ours"] += 1
            details.append(f"ours pid={pid}: {origin_reason}")
            continue
        if not proc.alive(pid):
            # Verified DISAPPEARANCE -- the only case where a record may be
            # dropped without a kill.
            remove_body_record(pid, directory=directory)
            summary["disappeared"] += 1
            details.append(f"disappeared pid={pid}")
            continue
        identity_ok, reason = identify_body(record, proc=proc)
        if not identity_ok:
            summary["refused"] += 1
            _LOGGER.warning(
                "WORKER-BODY-ORPHAN-REFUSED pid=%s worker=%r boot_id=%r "
                "server_pid=%r: %s; NOT killed and the record is kept -- a pid "
                "we cannot identify may now belong to something else",
                pid,
                record.get("worker"),
                record.get("boot_id"),
                record.get("server_pid"),
                reason,
            )
            details.append(f"refused pid={pid}: {reason}")
            continue
        try:
            proc.sigkill(pid)
        except Exception as exc:  # noqa: BLE001 - a failed signal is a refusal
            summary["failed"] += 1
            _LOGGER.warning(
                "WORKER-BODY-ORPHAN-SIGNAL-FAILED pid=%s worker=%r: %s: %s; "
                "record kept",
                pid,
                record.get("worker"),
                type(exc).__name__,
                exc,
            )
            details.append(f"signal-failed pid={pid}: {type(exc).__name__}")
            continue
        deadline = proc.monotonic() + timeout
        while proc.alive(pid) and proc.monotonic() < deadline:
            proc.sleep(poll)
        if proc.alive(pid):
            summary["failed"] += 1
            _LOGGER.warning(
                "WORKER-BODY-ORPHAN-SURVIVED pid=%s worker=%r: still alive after "
                "SIGKILL in %.1fs; record kept so the next boot tries again",
                pid,
                record.get("worker"),
                timeout,
            )
            details.append(f"survived pid={pid}")
            continue
        remove_body_record(pid, directory=directory)
        summary["reaped"] += 1
        details.append(f"reaped pid={pid}")
        _LOGGER.info(
            "WORKER-BODY-ORPHAN-REAPED pid=%s worker=%r boot_id=%r "
            "server_pid=%r: verified dead and its record removed",
            pid,
            record.get("worker"),
            record.get("boot_id"),
            record.get("server_pid"),
        )
    _LOGGER.info(
        "WORKER-BODY-ORPHAN-SWEEP seen=%d reaped=%d refused=%d ours=%d "
        "disappeared=%d failed=%d (refused = not killed, record kept)",
        summary["seen"],
        summary["reaped"],
        summary["refused"],
        summary["ours"],
        summary["disappeared"],
        summary["failed"],
    )
    return summary
