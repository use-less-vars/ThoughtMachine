"""C112 — a transient ``status.json`` lock timeout must not eat a publish.

The publish is temp-file-then-``os.replace`` under ``FileLock(status.json)``.
Before the retry, a single ``FileLockTimeoutError`` was swallowed by the broad
``except (OSError, Exception)`` in ``WorkerThread._write_status_file``: the temp
file was unlinked, the ERROR was logged, and ``status.json`` kept its PREVIOUS
payload — a frozen mirror that reads exactly like a quiet worker.

What is pinned here:

* a transient holder costs a retry, not the publish (T1);
* exhausting the bounded attempts leaves the old file in place and says so in
  the log, naming the staleness, with no exception escaping (T2);
* an uncontended publish acquires ONCE and renames ONCE — the retry must not
  turn one publish into several (T3).

Hermetic: ``tmp_path`` only, no real lock contention, no Docker, no LLM.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from session.lock import FileLockTimeoutError  # noqa: E402
from tools.workspace import worker_thread as wt_mod  # noqa: E402

STATUS_LOG = "tools.workspace.worker"


# ── the fake lock ───────────────────────────────────────────────────────────


class _ScriptedFileLock:
    """Stands in for ``wt_mod.FileLock``: the first *fail_times* acquires time out.

    Records every attempt and every ``timeout=`` budget it was handed, so a test
    can assert BOTH the retry count and that each attempt is bounded.
    """

    def __init__(self, fail_times: int) -> None:
        self.fail_times = fail_times
        self.attempts = 0
        self.budgets: list[object] = []

    def __call__(self, path, timeout=None):
        return _ScriptedAcquire(self, path, timeout)


class _ScriptedAcquire:
    def __init__(self, factory: _ScriptedFileLock, path, timeout) -> None:
        self._factory = factory
        self._path = path
        self._timeout = timeout

    def __enter__(self):
        self._factory.attempts += 1
        self._factory.budgets.append(self._timeout)
        if self._factory.attempts <= self._factory.fail_times:
            raise FileLockTimeoutError(
                f"could not acquire {self._path} within {self._timeout}s"
            )
        return self

    def __exit__(self, *exc_info):
        return False


def _stub_worker_thread(tmp_path: Path):
    """A ``WorkerThread`` shell that can run the REAL ``_write_status_file``.

    Built with ``object.__new__`` (no ``__init__``: no agent, no WLM, no thread
    start).  Attributes set are exactly the ones the method reads:
    ``status``, ``current_task``, ``last_heartbeat``, ``error``, ``session_id``,
    ``get_current_context_tokens()``, ``max_context_tokens`` (a read-only
    property over ``_agent_config_dict``), ``started_at``, ``last_query_at``,
    ``_manual_only_pause``, ``_worker_dir``, ``_frame_sink``.
    """
    thread = object.__new__(wt_mod.WorkerThread)
    thread.status = "running"
    thread.current_task = None
    thread.last_heartbeat = "2024-01-01T00:00:00+00:00"
    thread.error = None
    thread.session_id = "sess-retry"
    thread._agent_config_dict = {"model": "gpt-4o"}
    thread.started_at = "2024-01-01T00:00:00+00:00"
    thread.last_query_at = None
    thread._manual_only_pause = False
    thread._worker_dir = tmp_path
    thread._frame_sink = None
    thread.get_current_context_tokens = lambda: 0
    return thread


def _temps(tmp_path: Path) -> list[Path]:
    return sorted(tmp_path.glob(".status_*.tmp"))


# ── T1 ──────────────────────────────────────────────────────────────────────


def test_a_transient_lock_timeout_still_publishes(tmp_path, monkeypatch, caplog):
    """One contended acquire must cost a retry, not the publish."""
    if wt_mod.FileLock is None:  # pragma: no cover - platform without flock
        pytest.skip("session.lock.FileLock unavailable on this platform")

    lock = _ScriptedFileLock(fail_times=1)
    monkeypatch.setattr(wt_mod, "FileLock", lock)
    thread = _stub_worker_thread(tmp_path)

    with caplog.at_level(logging.WARNING, logger=STATUS_LOG):
        thread._write_status_file()

    status_path = tmp_path / "status.json"
    assert status_path.is_file(), (
        "a single transient lock timeout ate the publish: status.json was never "
        "installed, so the previously published status stays published"
    )
    assert json.loads(status_path.read_text(encoding="utf-8"))["runtime_status"] == "running"

    # The temp file was RENAMED on the second attempt, not left behind.
    assert _temps(tmp_path) == [], (
        f"leftover status temp files after a successful retry: {_temps(tmp_path)}"
    )

    # Exactly two attempts, each bounded by the retry budget.
    assert lock.attempts == 2, f"expected one retry, saw {lock.attempts} acquires"
    assert lock.budgets == [wt_mod._STATUS_PUBLISH_TIMEOUT] * 2, lock.budgets

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("attempt 2 of 3" in m for m in warnings), (
        f"the retry was not announced with its attempt number: {warnings}"
    )


# ── T2 ──────────────────────────────────────────────────────────────────────


def test_a_persistent_lock_timeout_publishes_nothing_and_says_so(tmp_path, monkeypatch, caplog):
    """All attempts exhausted: no file, no exception, and an ERROR naming STALE."""
    if wt_mod.FileLock is None:  # pragma: no cover - platform without flock
        pytest.skip("session.lock.FileLock unavailable on this platform")

    lock = _ScriptedFileLock(fail_times=99)
    monkeypatch.setattr(wt_mod, "FileLock", lock)
    thread = _stub_worker_thread(tmp_path)

    with caplog.at_level(logging.WARNING, logger=STATUS_LOG):
        thread._write_status_file()  # must not raise: best-effort contract

    assert not (tmp_path / "status.json").exists(), (
        "a publish landed even though every lock attempt timed out"
    )
    assert _temps(tmp_path) == [], (
        f"the temp file must be unlinked exactly once on exhaustion: {_temps(tmp_path)}"
    )
    assert lock.attempts == wt_mod._STATUS_PUBLISH_ATTEMPTS == 3, (
        f"expected exactly {wt_mod._STATUS_PUBLISH_ATTEMPTS} acquires, saw {lock.attempts}"
    )

    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert any("STALE" in m for m in errors), (
        f"a dropped publish must name its own staleness, got: {errors}"
    )


# ── T3 ──────────────────────────────────────────────────────────────────────


def test_no_contention_publishes_once(tmp_path, monkeypatch):
    """The retry must not turn one publish into several."""
    if wt_mod.FileLock is None:  # pragma: no cover - platform without flock
        pytest.skip("session.lock.FileLock unavailable on this platform")

    lock = _ScriptedFileLock(fail_times=0)
    monkeypatch.setattr(wt_mod, "FileLock", lock)

    real_replace = wt_mod.os.replace
    replaces: list[tuple[str, str]] = []

    def spy_replace(src, dst, *args, **kwargs):
        replaces.append((str(src), str(dst)))
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(wt_mod.os, "replace", spy_replace)
    thread = _stub_worker_thread(tmp_path)

    thread._write_status_file()

    status_path = tmp_path / "status.json"
    assert status_path.is_file()
    assert lock.attempts == 1, f"an uncontended publish acquired {lock.attempts} times"
    assert len(replaces) == 1, f"an uncontended publish renamed {len(replaces)} times: {replaces}"
    assert replaces[0][1] == str(status_path)
