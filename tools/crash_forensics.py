"""Python-level crash evidence for the backend process.

WHY THIS EXISTS
---------------
The backend was killed with no explanation: the supervisor's witness ledger
records the death (``hard_kill_no_signal``) but nothing at the Python level
survived it, so there was no stack, no signal name and no measurement of what
the process was doing.  This module is the missing evidence layer.  It is
**not a gate** and it does not decide anything: it only arms a fault dump,
writes a start marker before the process does real work, and turns a marker
that was never followed by a clean exit into a persisted postmortem report.
Everything it learns goes to a file under ``logs/forensics/`` so that the next
run -- or an operator hours later -- can read it without a live process.

WHAT THIS CANNOT COVER
----------------------
* ``SIGKILL`` (9) and ``SIGSTOP`` (19) **cannot be caught by any handler**, so
  no in-process instrumentation can ever witness them.  A ``killed`` exit is
  therefore reported here with ``signal="unknown"``, always; the process-level
  verdict belongs to the witness ledger (``logs/witness/ledger.jsonl``), which
  observes the death from outside the victim.
* An OOM kill is a ``SIGKILL`` from the kernel: it leaves **no** Python trace
  at all.  The only corroboration is external (dmesg / the ledger / the
  launcher's receipt journal ``logs/backend_death.log``).
* A ``SIGSEGV``/``SIGABRT`` dump only exists when ``faulthandler`` actually
  wrote one before the process died; its absence is not proof of a clean exit.

CONVENTIONS
-----------
* stdlib only: this module is imported on the launch path, so it must never
  pull in ``web_ui``, ``agent`` or ``tools``, never print, and never configure
  logging.  Importing it must not raise and must not emit output.
* An unreadable measurement is ``None`` -- **never** a default and never ``0``.
  ``0`` is a measurement ("zero children") and would be a lie when the real
  answer is "could not be measured here".
* An unreadable measurement is ``None`` (see above), and so is an
  unreadable fault-log tail or the fault logs of a run whose pid is unknown:
  ``[]`` would read as the measurement "this run has none".
* No fault log and no postmortem is ever deleted, truncated or rewritten: a
  ``fault-*.log`` is only created and then read, and a postmortem is only
  appended to.  Start *markers* are a different story -- a marker is renamed
  to ``dead-<pid>-<boot8>.json`` when a death is reported, unlinked on a clean
  exit, and old ``dead-*``/``clean-*`` receipts are pruned (``prune``).  The
  accurate claim is therefore "no fault or postmortem evidence is ever
  removed", not "nothing here deletes or moves evidence".

A FORKED CHILD'S DUMP LANDS IN THE PARENT'S LOG
-----------------------------------------------
``fork`` inherits the armed faulthandler file descriptor, so a fatal signal in
whatever child the server forks writes *that child's* stack into the
**parent's** ``fault-<parent-pid>-*.log``: the file name attributes it to the
parent while the ``Current thread`` block inside it belongs to the child.
PEP 446 makes the descriptor non-inheritable across ``exec`` only, so
``multiprocessing`` *spawn* children are unaffected -- and they never call
``install``, so they write neither a fault log nor a marker.

WHERE THE EVIDENCE LANDS (WORKTREE CAVEAT)
------------------------------------------
``REPO_ROOT`` is derived from ``__file__``, so a backend launched from a git
worktree (``.worktrees/<name>/tools/crash_forensics.py``) writes into
``.worktrees/<name>/logs/forensics/`` and leaves the main checkout's
``logs/forensics/`` empty.  Read the directory of the tree that actually ran.
"""

from __future__ import annotations

import faulthandler
import json
import os
import platform
import re
import signal
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "REPO_ROOT",
    "DIRNAME",
    "forensics_dir",
    "read_boot_id",
    "rss_kb",
    "fd_count",
    "child_pids",
    "thread_count",
    "prune",
    "FaultCapture",
    "RunSentinel",
]

#: Repository root, derived from this file's own location (``tools/<this>``).
REPO_ROOT: Path = Path(__file__).resolve().parents[1]

#: Directory name (under ``logs/``) that holds every forensics artefact.
DIRNAME: str = "forensics"

#: Signals ``faulthandler`` can arm a dump on under Linux.
_FATAL_SIGNAL_NAMES: tuple = ("SIGSEGV", "SIGBUS", "SIGFPE", "SIGILL", "SIGABRT")

#: Signals no handler can ever catch -- recorded so no reader expects a dump.
_CANNOT_CATCH: tuple = ("SIGKILL", "SIGSTOP")

#: Why a run that vanished has no Python-side signal attribution.
_SIGNAL_REASON: str = (
    "SIGKILL cannot be caught by any handler and a fatal-signal dump only "
    "exists when faulthandler wrote one"
)

#: Root of the process filesystem.  Every pid-scoped reader in this module goes
#: through this constant, which makes it the ONE seam for "can this platform
#: report processes at all": point it at a path that does not exist and the
#: module takes the portable path it would take on macOS.
_PROC = "/proc"

#: Boot identity as a FILE, deliberately not derived from ``_PROC``: boot
#: identity is a separate capability with its own portable source
#: (:func:`_boot_id_from_sysctl`), so blinding the process-inspection root must
#: not blind the boot identity as a side effect.
_BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"


# ---------------------------------------------------------------------------
# Small, honest helpers
# ---------------------------------------------------------------------------


def _utcnow() -> str:
    """Return the current UTC time as an ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _stamp() -> str:
    """Return a filename-safe UTC stamp (``%Y%m%dT%H%M%S.%fZ``)."""
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")


def _read_text(path: str) -> Optional[str]:
    """Read a small file, returning ``None`` when it cannot be read."""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def forensics_dir(repo_root: Optional[os.PathLike | str] = None) -> Path:
    """Return ``<root>/logs/forensics``, creating/tightening it to ``0700``.

    Errors are **not** swallowed: an unwritable evidence directory is a real
    failure and the caller logs it.  (``OSError`` is therefore allowed out.)
    """
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    directory = root / "logs" / DIRNAME
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    # ``mode=`` only applies at creation and is filtered by the umask, so an
    # already-existing directory keeps whatever width it had.  Tighten it.
    # Best effort: a failed chmod is no reason to refuse to write evidence and
    # the resulting mode is visible with ``ls -ld``.
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    return directory


def read_boot_id() -> Optional[str]:
    """Return the kernel's boot identity, or ``None`` when it cannot be read.

    Two channels, in order:

    1. ``/proc/sys/kernel/random/boot_id`` -- the kernel's boot UUID on Linux.
    2. ``sysctl -n kern.boottime`` -- the boot timestamp on macOS and the BSDs,
       which have no procfs at all.  Rendered ``<sec>.<usec>`` so it stays
       comparable across processes and safe in a filename.

    ``None`` -- never a placeholder -- when neither channel answers: an
    unmeasurable boot must not be reported as a known one.
    """
    raw = _read_text(_BOOT_ID_PATH)
    if raw is not None:
        boot_id = raw.strip()
        if boot_id:
            return boot_id
        # An empty boot_id file is not a boot identity: fall through.
    return _boot_id_from_sysctl()


def _parse_boottime(raw: bytes) -> Optional[str]:
    """Parse ``sysctl -n kern.boottime`` output into ``<sec>.<usec>``.

    The shape is ``{ sec = 1770000000, usec = 123456 } Mon Feb  2 ...``; the
    trailing date is present on macOS and absent on some BSDs, so neither is
    required. ``None`` -- never a placeholder -- when there is no sec/usec pair
    to read: an unparseable boot time is unmeasurable, not "now".
    """
    if not raw:
        return None
    match = re.search(rb"sec\s*=\s*(\d+).*?usec\s*=\s*(\d+)", raw, re.DOTALL)
    if match is None:
        return None
    return f"{int(match.group(1))}.{int(match.group(2))}"


def _boot_id_from_sysctl() -> Optional[str]:
    """Boot identity from ``sysctl -n kern.boottime``; ``None`` if unavailable.

    The capability is PROBED, not inferred from a platform name:
    ``kern.boottime`` exists on macOS and the BSDs and does not exist on Linux,
    which is exactly the question being asked.  The output looks like::

        { sec = 1770000000, usec = 123456 } Mon Feb  2 03:04:05 2026

    A missing ``sysctl``, a non-zero exit, a timeout or unparseable output all
    mean "unmeasurable here" and therefore ``None``.

    The parsing is separated out into :func:`_parse_boottime` so it can be
    measured without executing a binary.
    """
    for executable in ("sysctl", "/usr/sbin/sysctl"):
        try:
            completed = subprocess.run(
                [executable, "-n", "kern.boottime"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue  # no such binary / cannot be run here: try the next one
        if completed.returncode != 0:
            continue  # this platform has no kern.boottime
        parsed = _parse_boottime(completed.stdout)
        if parsed is not None:
            return parsed
    return None


def _boot8(boot_id: Optional[str] = None) -> str:
    """Return the first 8 hex chars of the boot id, or ``noboot`` if unknown.

    Every marker, receipt and retired-marker filename carries this suffix: a
    pid is only unique *within* one boot, so a run handed the same pid number
    by a later boot must not overwrite the earlier boot's evidence.
    """
    value = read_boot_id() if boot_id is None else boot_id
    if not value:
        return "noboot"
    cleaned = "".join(char for char in value if char.isalnum()).lower()
    return cleaned[:8] if cleaned else "noboot"


def _marker_fields(marker: Path) -> Tuple[Optional[int], Optional[str]]:
    """Split ``running-<pid>-<boot8>.json`` into ``(pid, boot8)``.

    A legacy ``running-<pid>.json`` (two segments) yields ``(pid, None)``
    rather than a wrong boot: guessing a boot suffix would let a marker from
    another boot match this boot's clean-exit receipt.
    """
    parts = Path(marker).stem.split("-")
    pid = _parse_int(parts[1]) if len(parts) >= 2 else None
    boot8 = parts[2] if len(parts) >= 3 and parts[2] else None
    return pid, boot8


def _clean_receipt_exists(
    directory: Path, run_pid: Optional[int], boot8: Optional[str]
) -> bool:
    """Is there a ``clean-<pid>-<boot8>.json`` receipt?  Read-only."""
    if run_pid is None:
        return False
    return (Path(directory) / f"clean-{run_pid}-{boot8}.json").is_file()


def rss_kb(pid: Optional[int] = None) -> Optional[int]:
    """Return ``VmRSS`` in kB for ``pid``, or ``None`` if unmeasurable."""
    target = os.getpid() if pid is None else pid
    if os.path.isdir(_PROC):
        raw = _read_text(f"{_PROC}/{target}/status")
        if raw is None:
            return None
        for line in raw.splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2:
                    return _parse_int(parts[1])
                return None
        return None
    # No procfs (macOS): another process's RSS is genuinely unmeasurable, so
    # ``None`` is the honest answer for it -- but THIS process can be measured.
    return _self_rss_kb() if target == os.getpid() else None


def _self_rss_kb() -> Optional[int]:
    """Peak RSS of THIS process in kB, via ``getrusage``; ``None`` if unavailable.

    ``resource`` is POSIX-only, so it is imported here rather than at module
    level: importing this module must not raise on any platform.

    ``ru_maxrss`` is documented in KILOBYTES on Linux and in BYTES on macOS
    (and the other BSDs), so the unit is decided from ``sys.platform`` and the
    value normalised to kB -- a silent factor of 1024 is a wrong measurement,
    not a missing one.  It is a PEAK, not the current RSS: it never decreases,
    so it is an upper bound on what the process holds now.
    """
    try:
        import resource  # noqa: PLC0415 - POSIX only, see the docstring

        usage = resource.getrusage(resource.RUSAGE_SELF)
    except (ImportError, OSError):
        return None
    peak = _parse_int(usage.ru_maxrss)
    if peak is None or peak <= 0:
        return None
    if sys.platform == "darwin":
        return peak // 1024  # bytes -> kB
    return peak


def fd_count(pid: Optional[int] = None) -> Optional[int]:
    """Return the number of open fds for ``pid``, or ``None`` if unmeasurable."""
    target = os.getpid() if pid is None else pid
    try:
        return len(os.listdir(f"{_PROC}/{target}/fd"))
    except OSError:
        return None


def thread_count(pid: Optional[int] = None) -> Optional[int]:
    """Return the thread count for ``pid``, or ``None`` if unmeasurable."""
    target = os.getpid() if pid is None else pid
    try:
        return len(os.listdir(f"{_PROC}/{target}/task"))
    except OSError:
        return None


def _parse_int(token: Any) -> Optional[int]:
    """Parse ``token`` as ``int``, returning ``None`` instead of raising."""
    try:
        return int(token)
    except (TypeError, ValueError):
        return None


def child_pids(pid: Optional[int] = None) -> Optional[List[int]]:
    """Return the direct children of ``pid``, or ``None`` if unmeasurable.

    Primary source: ``/proc/<pid>/task/*/children`` (space-separated pids).
    Fallback: a ``/proc/*/stat`` scan.  ``stat``'s second field is ``comm`` in
    parentheses and may itself contain ``)`` and spaces, so it is parsed by
    splitting on the **last** ``)`` -- splitting on the first one truncates any
    process whose name contains a parenthesis and silently mis-attributes the
    ppid.

    ``[]`` means "measured: no children".  ``None`` means "could not measure",
    which is not the same claim.
    """
    target = os.getpid() if pid is None else pid
    if not os.path.isdir(_PROC):
        return None

    measured = False
    children: List[int] = []

    task_dir = Path(f"{_PROC}/{target}/task")
    try:
        task_entries = list(task_dir.iterdir())
    except OSError:
        task_entries = []
    for task in task_entries:
        try:
            blob = (task / "children").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        measured = True
        for token in blob.split():
            value = _parse_int(token)
            if value is not None and value not in children:
                children.append(value)
    if measured:
        return children

    # Fallback: scan every proc entry's stat and compare ppid.
    try:
        entries = list(Path(_PROC).iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        blob = _read_text(str(entry / "stat"))
        if not blob:
            continue
        close = blob.rfind(")")
        if close < 0:
            continue
        fields = blob[close + 1:].split()
        if len(fields) < 2:
            continue
        measured = True
        parent = _parse_int(fields[1])
        if parent == target:
            value = _parse_int(entry.name)
            if value is not None:
                children.append(value)
    return children if measured else None


def _pid_alive(pid: Optional[int]) -> Optional[bool]:
    """Is ``pid`` a live process?  ``None`` when liveness is unmeasurable.

    ``<proc root>/<pid>`` is the fast path where procfs exists.  Where it does
    not (macOS) the same question is answered with the portable probe
    ``os.kill(pid, 0)``: ``ProcessLookupError`` means gone, ``PermissionError``
    means alive but not ours to signal, and no exception at all means alive.

    The three outcomes stay distinct: ``None`` -- never ``True``, never
    ``False`` -- when neither channel can answer, so "unmeasurable" is never
    promoted to a verdict of alive or dead.
    """
    if pid is None or pid <= 0:
        return None
    if os.path.isdir(_PROC):
        return os.path.isdir(f"{_PROC}/{pid}")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, just not ours to signal
    except OSError:
        return None  # the probe itself could not run: unmeasurable, not dead
    return True


def _atomic_write_json(directory: Path, path: Path, payload: Dict[str, Any]) -> None:
    """Write ``payload`` as one JSON line to ``path`` via tmp file + replace."""
    fd, tmp = tempfile.mkstemp(
        dir=str(directory), prefix=f"{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, sort_keys=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _tail_lines(
    path: Path, limit: int = 40, max_bytes: int = 65536
) -> Optional[List[str]]:
    """Return the last ``limit`` lines of ``path``, or ``None`` if unreadable.

    ``None``, not ``[]``: an empty list is a measurement ("this file has no
    lines") and would be a lie about a file that could not be opened at all.
    """
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(max(0, size - max_bytes))
            blob = handle.read()
    except OSError:
        return None
    return blob.decode("utf-8", "replace").splitlines()[-limit:]


def _fatal_signals() -> List[int]:
    """The fatal signal numbers ``faulthandler`` arms, per this interpreter."""
    numbers: List[int] = []
    for name in _FATAL_SIGNAL_NAMES:
        value = getattr(signal, name, None)
        if isinstance(value, int):
            numbers.append(int(value))
    return numbers


def _repo_root_from_dir(directory: Path) -> Path:
    """Recover ``<root>`` from ``<root>/logs/forensics``."""
    return Path(directory).resolve().parent.parent


# ---------------------------------------------------------------------------
# FaultCapture: faulthandler output for fatal signals
# ---------------------------------------------------------------------------


class FaultCapture:
    """An armed ``faulthandler`` dump, plus the receipt that says it was armed.

    The dump file handle is kept alive on the instance on purpose: faulthandler
    writes to the raw fd, so a handle that is garbage-collected (and therefore
    closed) turns this into a **silent** no-instrument -- the worst possible
    outcome for an evidence layer.
    """

    def __init__(self) -> None:
        self.path: Optional[Path] = None
        self.user_signal_registered: bool = False
        self.user_signal_reason: Optional[str] = None
        self.user_signal: Optional[str] = None
        self.fatal_signals: List[int] = []
        #: Was a faulthandler dump already armed when we armed ours?  Arming
        #: over somebody else's target is visible here instead of silent.
        self.replaced_existing: bool = False
        self._file: Any = None
        self._closed: bool = False

    # -- arming ------------------------------------------------------------
    @classmethod
    def install(
        cls,
        directory: os.PathLike | str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> "FaultCapture":
        """Arm faulthandler into ``<directory>/fault-<pid>-<UTC>.log``.

        Nothing is armed until every fact the header needs has been collected:
        gathering metadata can fail (a deleted cwd makes ``os.getcwd()``
        raise), and a raise *after* ``faulthandler.enable`` would leave the
        process armed to a headerless file while the caller reports the
        instrument unavailable.  Order is: gather, open, enable, register.

        ``metadata`` is merged into the header record; the fixed keys win, so a
        caller cannot overwrite the facts this module is responsible for.
        """
        capture = cls()
        directory = Path(directory)

        # 1. gather -- nothing is armed yet, so a raise here changes nothing.
        pid = os.getpid()
        facts: Dict[str, Any] = {
            "pid": pid,
            "ppid": os.getppid(),
            "argv": list(sys.argv),
            "cwd": os.getcwd(),
            "python": platform.python_version(),
            "platform": platform.platform(),
            "boot_id": read_boot_id(),
        }
        # Read the pre-state BEFORE arming: taking the dump target away from
        # whoever set it must be visible in the receipt, not silent.
        replaced_existing = bool(faulthandler.is_enabled())
        path = directory / f"fault-{pid}-{_stamp()}.log"

        # 2. open (0600: a dump can carry argv and local paths).
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        capture._file = os.fdopen(
            fd, "a", buffering=1, encoding="utf-8", errors="replace"
        )
        capture.path = path
        capture.replaced_existing = replaced_existing
        capture.fatal_signals = _fatal_signals()

        # 3. enable the fatal-signal dump.
        faulthandler.enable(file=capture._file, all_threads=True)

        # 4. register SIGUSR1 -- an operator's live stack dump, but only if
        # nobody else owns it.  Stealing an existing handler would break
        # whatever installed it, and skipping silently would leave an operator
        # believing they can dump a live process.  So: register when free,
        # otherwise record WHY.  This runs after ``enable``, so it must not
        # raise: a failure is reported as a reason, never as an exception.
        if not hasattr(signal, "SIGUSR1"):
            capture.user_signal = None
            capture.user_signal_reason = "SIGUSR1 is not available on this platform"
        else:
            existing = signal.getsignal(signal.SIGUSR1)
            if existing is signal.SIG_DFL:
                try:
                    faulthandler.register(
                        signal.SIGUSR1,
                        file=capture._file,
                        all_threads=True,
                        chain=False,
                    )
                except (OSError, RuntimeError, ValueError) as exc:
                    capture.user_signal_registered = False
                    capture.user_signal = None
                    capture.user_signal_reason = (
                        "faulthandler.register(SIGUSR1) failed: %s: %s"
                        % (type(exc).__name__, exc)
                    )
                else:
                    capture.user_signal_registered = True
                    capture.user_signal = "SIGUSR1"
                    capture.user_signal_reason = None
            else:
                capture.user_signal_registered = False
                capture.user_signal = None
                capture.user_signal_reason = "SIGUSR1 already handled by %r" % (
                    existing,
                )

        header: Dict[str, Any] = {
            "event": "armed",
            "ts": _utcnow(),
            "pid": facts["pid"],
            "ppid": facts["ppid"],
            "argv": facts["argv"],
            "cwd": facts["cwd"],
            "python": facts["python"],
            "platform": facts["platform"],
            "boot_id": facts["boot_id"],
            "boot8": _boot8(facts["boot_id"]),
            "fatal_signals": capture.fatal_signals,
            "cannot_catch": list(_CANNOT_CATCH),
            "user_signal": capture.user_signal,
            "user_signal_reason": capture.user_signal_reason,
            "replaced_existing": capture.replaced_existing,
        }
        for key, value in (metadata or {}).items():
            header.setdefault(key, value)
        capture._file.write(json.dumps(header, sort_keys=False) + "\n")
        capture._file.flush()
        return capture

    # -- disarming ---------------------------------------------------------
    def close(self) -> None:
        """Disarm in the only safe order, then close.  Idempotent.

        Order matters: ``faulthandler.disable()`` first, then
        ``unregister(SIGUSR1)``, and only then close the file.  A dump written
        into an already-closed fd is not a dump -- the fd number may have been
        reused by an unrelated file by then, so the fatal-signal output would
        either be lost or land in somebody else's file.
        """
        if self._closed:
            return
        self._closed = True
        faulthandler.disable()
        if self.user_signal_registered and hasattr(signal, "SIGUSR1"):
            faulthandler.unregister(signal.SIGUSR1)
            self.user_signal_registered = False
        handle, self._file = self._file, None
        if handle is not None:
            try:
                handle.flush()
            except (OSError, ValueError):
                pass
            try:
                handle.close()
            except (OSError, ValueError):
                pass


# ---------------------------------------------------------------------------
# RunSentinel: did the previous run die without saying goodbye?
# ---------------------------------------------------------------------------


class RunSentinel:
    """A start marker plus a clean-exit receipt.

    A marker that outlives its process is the only in-process evidence a
    killed run can leave behind: ``running-<pid>.json`` is written before the
    work starts and removed only on a clean exit, so any marker found by the
    next run describes a run that did not get to say goodbye.
    """

    def __init__(self) -> None:
        self.path: Optional[Path] = None
        self.pid: int = os.getpid()
        #: First 8 chars of this boot's id (``noboot`` when unreadable), part
        #: of every filename this class writes: a pid is only unique within
        #: one boot, so the suffix stops a reused pid from clobbering the
        #: evidence of the boot that had it first.
        self.boot8: str = "noboot"
        #: ``None`` when pruning succeeded, else ``"<Type>: <msg>"``.
        self.prune_error: Optional[str] = None
        self._directory: Optional[Path] = None
        self._finished: bool = False

    @classmethod
    def start(
        cls,
        directory: os.PathLike | str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> "RunSentinel":
        """Atomically write ``<directory>/running-<pid>-<boot8>.json``.

        The ``<boot8>`` suffix is what keeps two runs that were handed the same
        pid number by different boots from overwriting each other's marker.
        Old receipts are pruned afterwards; a pruning failure is reported on
        the returned object as ``.prune_error`` and never stops the marker
        from being written.
        """
        sentinel = cls()
        directory = Path(directory)
        sentinel._directory = directory
        sentinel.pid = os.getpid()
        boot = read_boot_id()
        sentinel.boot8 = _boot8(boot)
        sentinel.path = directory / f"running-{sentinel.pid}-{sentinel.boot8}.json"

        payload: Dict[str, Any] = {
            "event": "start",
            "ts": _utcnow(),
            "pid": sentinel.pid,
            "ppid": os.getppid(),
            "boot_id": boot,
            "boot8": sentinel.boot8,
            "argv": list(sys.argv),
            "cwd": os.getcwd(),
            "python": platform.python_version(),
            "rss_kb": rss_kb(),
            "fd_count": fd_count(),
            "child_pids": child_pids(),
        }
        for key, value in (metadata or {}).items():
            payload[key] = value
        _atomic_write_json(directory, sentinel.path, payload)
        sentinel.prune_error = prune(directory)
        return sentinel

    def _clean_path(self) -> Path:
        """``<directory>/clean-<pid>-<boot8>.json``: this run's receipt."""
        directory = self._directory if self._directory is not None else Path(".")
        return directory / f"clean-{self.pid}-{self.boot8}.json"

    def finish(self) -> None:
        """Write the clean-exit receipt and remove the marker.  Idempotent.

        The receipt is what stops a marker from being mistaken for a death, so
        ``marker_removed`` records what actually happened rather than what was
        intended: when the marker cannot be unlinked the receipt is written as
        ``clean_exit_marker_stuck`` with the reason, and
        :meth:`check_previous_run` treats that pair as a clean exit.  Without
        that, a failed unlink here would manufacture a false death on the next
        boot.  ``FileNotFoundError`` counts as removed -- "no marker left
        behind" already holds, however it got gone.
        """
        if self._finished:
            return
        self._finished = True
        directory = self._directory
        if directory is None:
            return

        marker_removed = True
        remove_error: Optional[str] = None
        if self.path is not None:
            try:
                os.unlink(self.path)
            except FileNotFoundError:
                pass  # already gone: the postcondition holds
            except OSError as exc:
                marker_removed = False
                remove_error = f"{type(exc).__name__}: {exc}"

        receipt: Dict[str, Any] = {
            "event": "clean_exit" if marker_removed else "clean_exit_marker_stuck",
            "ts": _utcnow(),
            "pid": self.pid,
            "boot8": self.boot8,
            "marker_removed": marker_removed,
        }
        if self.path is not None:
            receipt["marker_path"] = str(self.path)
        if remove_error is not None:
            receipt["marker_remove_error"] = remove_error
        _atomic_write_json(directory, self._clean_path(), receipt)

    # -- postmortem --------------------------------------------------------
    @classmethod
    def check_previous_run(
        cls,
        directory: os.PathLike | str,
        current_boot_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Report every marker whose run never cleaned it up.

        No verdict is ever guessed.  A marker is skipped only when it is *this*
        process on *this* boot (same pid **and** ``boot_id`` not different -- a
        previous boot's run that happened to be handed our pid number is not
        us), or when its pid is still alive -- measured through
        ``<proc root>/<pid>`` where procfs exists and through ``os.kill(pid,
        0)`` where it does not, so a platform without procfs can still answer
        the question -- even when ``boot_id`` could not be read at all, or when
        it has a matching ``clean-<pid>-<boot8>.json`` receipt -- a run that
        exited cleanly and only failed to retire its marker, which is retired
        here silently rather than reported as a death.  A marker whose
        ``boot_id`` DIFFERS from this boot is decided as a ``reboot`` BEFORE
        liveness is consulted: that fact is decidable without liveness, so an
        unmeasurable liveness must not be allowed to downgrade it to
        "unknown".  Everything else is attributed to a ``SIGKILL``-shaped death
        carrying ``signal="unknown"`` by construction, or reported as
        ``unknown_no_proc`` when NEITHER liveness channel (a procfs entry, or
        the signal-0 probe) yields an answer.

        Each report is appended to ``postmortem-<UTCstamp>-<pid>.log`` (JSON
        line + human block) and the marker is then renamed to
        ``dead-<pid>-<boot8>.json``.  That retire is best-effort, **not**
        exactly-once: a failed rename is recorded as ``marker_retire_error``
        inside the report and the marker stays, so the next call reports the
        same death again.  An unreadable marker is left in place on purpose and
        is re-reported on every call.
        """
        directory = Path(directory)
        boot = current_boot_id if current_boot_id is not None else read_boot_id()
        root = _repo_root_from_dir(directory)
        reports: List[Dict[str, Any]] = []

        for marker in sorted(directory.glob("running-*.json")):
            filename_pid, marker_boot8 = _marker_fields(marker)
            try:
                data = json.loads(
                    marker.read_text(encoding="utf-8", errors="replace")
                )
                if not isinstance(data, dict):
                    raise ValueError("marker is not a JSON object")
            except (OSError, ValueError) as exc:
                report = {
                    "event": "postmortem",
                    "ts": _utcnow(),
                    "verdict": "unreadable_marker",
                    "evidence": f"could not parse {marker.name}: {exc!r}",
                    "run_pid": filename_pid,
                    "run_started_ts": None,
                    "run_argv": None,
                    "run_cwd": None,
                    "boot_id_match": None,
                    "signal": "unknown",
                    "signal_reason": _SIGNAL_REASON,
                    "fault_logs": _fault_logs_for(directory, filename_pid),
                    "launcher_receipt": _launcher_receipt(root),
                }
                reports.append(report)
                # Persisted as well as returned: a control that cannot read its
                # own evidence must still leave a durable record -- an in-memory
                # return value dies with the process that failed to parse.
                _persist_postmortem(directory, filename_pid, report)
                # Left in place on purpose: an unreadable marker is itself
                # evidence and must not be quietly retired.
                continue

            run_pid = filename_pid
            if data.get("pid") is not None:
                run_pid = _parse_int(data.get("pid"))

            marker_boot = data.get("boot_id")
            if marker_boot is None or boot is None:
                boot_match: Optional[bool] = None
            else:
                boot_match = marker_boot == boot

            if marker_boot8 is None:
                marker_boot8 = _boot8(marker_boot)
            retire_label = run_pid if run_pid is not None else "unknown"
            retire_name = f"dead-{retire_label}-{marker_boot8}.json"

            # "This is us" needs BOTH halves: the same pid number on a
            # DIFFERENT boot is a previous run that was handed our pid, and
            # skipping it would silently discard a real death receipt.
            if (
                run_pid is not None
                and run_pid == os.getpid()
                and boot_match is not False
            ):
                continue  # this is us on this boot, not a death

            # A differing boot decides on its own: the pid space observable now
            # says nothing about a run from a boot that is gone, so liveness is
            # not consulted at all -- an undecidable probe must not be allowed
            # to mask a decidable fact.
            previously_booted = boot_match is False

            # A live pid is never a death -- not even when boot_id could not be
            # read on either side: a missing measurement must not be promoted
            # to a verdict of "died".
            alive = None if previously_booted else _pid_alive(run_pid)
            if alive is True:
                continue  # still running: not a death

            # A stale marker with a matching clean-exit receipt is a run that
            # said goodbye and only failed to retire its marker: retire it and
            # report nothing.  This is what keeps a failed unlink in
            # ``finish()`` from manufacturing a false death on the next boot.
            if _clean_receipt_exists(directory, run_pid, marker_boot8):
                try:
                    os.replace(marker, directory / retire_name)
                except OSError:
                    # Not fatal: the receipt stays, so the next call exonerates
                    # the marker again instead of reporting a death.
                    pass
                continue

            if previously_booted:
                verdict = "reboot"
                evidence = (
                    f"marker {marker.name} (pid {run_pid}) is from boot "
                    f"{marker_boot} but this boot is {boot}: the machine went "
                    "down, so the marker is a death receipt rather than a crash "
                    "verdict"
                )
            elif alive is False:
                verdict = "died_unknown_signal"
                evidence = (
                    f"marker {marker.name} (pid {run_pid}) has no clean-exit "
                    "receipt and the liveness probe reports it GONE on this same "
                    f"boot ({boot}): the process died without running its "
                    "shutdown path; the signal cannot be named from inside the "
                    "process"
                )
            else:
                verdict = "unknown_no_proc"
                evidence = (
                    f"marker {marker.name} (pid {run_pid}) was never cleaned up, "
                    "and liveness cannot be measured on this platform "
                    f"({_PROC} is absent and the pid probe was inconclusive), so "
                    "'still running' and 'died' are indistinguishable here"
                )

            report: Dict[str, Any] = {
                "event": "postmortem",
                "ts": _utcnow(),
                "verdict": verdict,
                "evidence": evidence,
                "run_pid": run_pid,
                "run_started_ts": data.get("ts"),
                "run_argv": data.get("argv"),
                "run_cwd": data.get("cwd"),
                "boot_id_match": boot_match,
                "signal": "unknown",
                "signal_reason": _SIGNAL_REASON,
                "fault_logs": _fault_logs_for(directory, run_pid),
                "launcher_receipt": _launcher_receipt(root),
            }
            reports.append(report)
            _persist_postmortem(directory, run_pid, report)

            try:
                os.replace(marker, directory / retire_name)
            except OSError as exc:
                # Name the failure.  Without it the marker stays and every
                # later call reports this same death again -- a duplicate that
                # is only explainable if the reason is on disk, in the same
                # report file as the report it belongs to.
                report["marker_retire_error"] = f"{type(exc).__name__}: {exc}"
                _persist_postmortem(
                    directory,
                    run_pid,
                    report,
                    path=Path(str(report.get("postmortem_path"))),
                )

        return reports


def _fault_logs_for(
    directory: Path, run_pid: Optional[int]
) -> Optional[List[Dict[str, Any]]]:
    """Describe (never move, never delete) the fault logs of one run.

    ``None`` -- not ``[]`` -- when the run's pid is unknown: "I cannot say
    which fault logs belong to this run" is not the measurement "this run has
    none".
    """
    if run_pid is None:
        return None
    described: List[Dict[str, Any]] = []
    for path in sorted(directory.glob(f"fault-{run_pid}-*.log")):
        try:
            size: Optional[int] = path.stat().st_size
        except OSError:
            size = None
        described.append(
            {"path": str(path), "size": size, "tail": _tail_lines(path, limit=40)}
        )
    return described


def _launcher_receipt(root: Path) -> Dict[str, Any]:
    """Point at the launcher's independent receipt journal."""
    return {
        "path": str(root / "logs" / "backend_death.log"),
        "note": "the launcher's own receipt journal; cross-reference by pid",
    }


def _persist_postmortem(
    directory: Path,
    run_pid: Optional[int],
    report: Dict[str, Any],
    path: Optional[Path] = None,
) -> None:
    """Append the report as a JSON line plus a readable block to one file.

    Opened ``0600``: a postmortem embeds the victim's ``argv`` and ``cwd``,
    which are not public.  ``path`` lets a later note about the same run (a
    failed marker retire) land in the file it belongs to instead of inventing
    a second postmortem for one death.
    """
    pid_label = run_pid if run_pid is not None else "unknown"
    if path is None:
        path = directory / f"postmortem-{_stamp()}-{pid_label}.log"
    report.setdefault("postmortem_path", str(path))
    block = "\n".join(
        [
            f"--- postmortem {report.get('ts')} pid {run_pid} "
            f"verdict {report.get('verdict')} ---",
            f"evidence: {report.get('evidence')}",
            f"argv: {report.get('run_argv')!r}",
            f"cwd: {report.get('run_cwd')!r}",
            f"started: {report.get('run_started_ts')!r} "
            f"boot_id_match: {report.get('boot_id_match')!r}",
            f"signal: {report.get('signal')} ({report.get('signal_reason')})",
            "fault_logs: "
            f"{[entry.get('path') for entry in report.get('fault_logs') or []]}",
            f"launcher_receipt: {report.get('launcher_receipt')}",
            "",
        ]
    )
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(report, sort_keys=False) + "\n")
        handle.write(block + "\n")
        handle.flush()



def prune(directory: os.PathLike | str, keep: int = 100) -> Optional[str]:
    """Delete all but the ``keep`` newest ``dead-*.json`` / ``clean-*.json``.

    Those two families are the only files this module ever deletes.  A
    ``dead-*`` is a retired marker and a ``clean-*`` is an exit receipt, and
    the pair exists to answer one question -- "did the last run die?" -- for
    which the newest handful is enough.  Left alone they accumulate one file
    per run forever.

    Two things are deliberately out of reach:

    * ``fault-*.log`` and ``postmortem-*.log`` are evidence, not bookkeeping.
      No call here removes them, whatever ``keep`` says.
    * A ``clean-*`` receipt whose ``running-<pid>-<boot8>.json`` marker is
      still present is kept.  That pair is exactly the "exited cleanly, only
      failed to retire its marker" case
      :meth:`RunSentinel.check_previous_run` uses to avoid reporting a false
      death; pruning the receipt first would turn that stale marker into a
      fabricated postmortem.

    Returns ``None`` on success, or ``"<Type>: <msg>"`` when a removal failed.
    A failure is reported, never raised: pruning is housekeeping and must not
    be able to take down the process that is trying to instrument itself.
    """
    directory = Path(directory)
    keep = max(0, keep)
    try:
        entries: List[Tuple[int, Path]] = []
        for pattern in ("dead-*.json", "clean-*.json"):
            for path in directory.glob(pattern):
                try:
                    entries.append((path.stat().st_mtime_ns, path))
                except OSError:
                    continue  # vanished mid-scan: nothing to delete
        entries.sort(key=lambda item: item[0])

        for _, path in entries[: len(entries) - keep]:
            if path.name.startswith("clean-"):
                parts = path.stem.split("-")
                receipt_pid = _parse_int(parts[1]) if len(parts) >= 2 else None
                receipt_boot8 = parts[2] if len(parts) >= 3 else None
                if receipt_pid is None or not receipt_boot8:
                    continue  # unparseable name: keep what cannot be verified
                # The receipt is protected by the *marker* it belongs to, so
                # the test is for running-<pid>-<boot8>.json.  Asking
                # ``_clean_receipt_exists`` here would match the receipt
                # itself and protect every receipt forever.
                marker_for_receipt = (
                    directory / f"running-{receipt_pid}-{receipt_boot8}.json"
                )
                if marker_for_receipt.exists():
                    continue  # marker still present: this pair is evidence
            try:
                os.unlink(path)
            except FileNotFoundError:
                continue
            except OSError as exc:
                return f"{type(exc).__name__}: {exc}"
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"
    return None

