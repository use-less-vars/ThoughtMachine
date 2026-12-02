"""Portable-channel instrument for ``tools/crash_forensics.py``.

The module no longer assumes procfs, but on Linux every CI leg takes the
procfs branch, so the portable code -- the path macOS actually runs -- is
unreachable by any test there.  These tests blind the SEAM instead of the
platform: ``cf._PROC`` is pointed at a path that does not exist, which is
exactly the state of a machine without ``/proc``.

The only thing replaced is the proc root; nothing here mocks ``faulthandler``,
the sentinel file layer or the marker machinery -- the reboot-before-liveness
ordering is covered by ``tests/test_crash_forensics.py``.

The boundary left uncovered here is the sysctl INVOCATION loop (two candidate
paths, timeout, DEVNULL): it is thin ``subprocess`` glue, and the only platform
where a ``sysctl`` binary exists to be found is macOS, where the macOS gate runs
it for real.  What is covered here instead is the part that can be wrong
anywhere -- the parsing -- which needs no binary at all.
"""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path

#: Repo root of *this* checkout, derived from this file's own location: the same
#: file must work in a linked worktree, in the primary checkout and on CI.
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

#: Imported by NAME, exactly as production does (``from tools.crash_forensics
#: import ...``): no path is hard-coded anywhere in this file.
cf = importlib.import_module("tools.crash_forensics")


def _blind_proc(monkeypatch, tmp_path) -> str:
    """Point the proc-root seam at a path that does not exist (= no procfs)."""
    blinded = tmp_path / "no-procfs"
    assert not blinded.exists()
    monkeypatch.setattr(cf, "_PROC", str(blinded))
    return str(blinded)


def _spawn_and_reap() -> int:
    """Start a child that exits at once, reap it, return its (now dead) pid."""
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    assert child.wait() == 0
    return child.pid


# ---------------------------------------------------------------------------
# liveness
# ---------------------------------------------------------------------------


def test_liveness_is_measured_without_procfs(monkeypatch, tmp_path):
    """``os.kill(pid, 0)`` answers the question where procfs cannot."""
    _blind_proc(monkeypatch, tmp_path)
    assert cf._pid_alive(os.getpid()) is True
    assert cf._pid_alive(_spawn_and_reap()) is False
    # Unmeasurable stays a distinct answer -- never "alive", never "dead".
    assert cf._pid_alive(None) is None


# ---------------------------------------------------------------------------
# memory
# ---------------------------------------------------------------------------


def test_rss_is_measured_for_self_without_procfs(monkeypatch, tmp_path):
    """``getrusage(RUSAGE_SELF)`` measures THIS process; others stay unmeasured."""
    _blind_proc(monkeypatch, tmp_path)
    rss = cf.rss_kb()
    assert isinstance(rss, int) and rss > 0
    # Another process's RSS genuinely cannot be measured without procfs: the
    # honest answer is None, never 0 ("measured no memory" is a different lie).
    assert cf.rss_kb(_spawn_and_reap()) is None


# ---------------------------------------------------------------------------
# boot identity
# ---------------------------------------------------------------------------


def test_boot_identity_survives_a_blinded_proc_root(monkeypatch, tmp_path):
    """Blinding the process root must not blind the boot identity with it."""
    _blind_proc(monkeypatch, tmp_path)
    # ``_BOOT_ID_PATH`` is left exactly as the module ships it: boot identity is
    # a separate capability on a separate seam, which is the whole point.
    assert cf.read_boot_id() is not None


def test_boottime_parsing_is_total():
    """Every output the sysctl channel can produce parses to a pair or to None."""
    assert cf._parse_boottime(
        b"{ sec = 1770000000, usec = 123456 } Mon Feb  2 03:04:05 2026"
    ) == "1770000000.123456"
    # No trailing date: some BSDs print the bare pair, and it must still parse.
    assert cf._parse_boottime(b"{ sec = 1700000000, usec = 0 }") == "1700000000.0"
    # Empty or unparseable output is unmeasurable -- never a placeholder.
    assert cf._parse_boottime(b"") is None
    assert cf._parse_boottime(b"kern.boottime: { sec = notanumber, usec = 1 }") is None
