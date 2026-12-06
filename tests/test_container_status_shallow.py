"""``ContainerManager.status()`` is a DAEMON-ONLY read by default.

The status path is polled (the container list refresh + the status tool), so it
must not execute anything inside the target container. The exec-derived values
(``pip list``, ``du -sh``, the usage-log tail) are therefore opt-in: they are
only collected when the caller asks for ``deep=True``, and the collector caches
them per container identity + ``StartedAt`` with ONE documented TTL.

Contract pinned here:

* default ``status()`` performs ZERO ``exec_run`` calls and reports the
  exec-derived fields as ``None`` (UNPROBED -- never ``[]``/``0``);
* ``status()`` reports WHY the deep probe did not run in ``deep_probe``;
* ``deep=True`` collects them and reports ``deep_probe.performed``;
* a second ``deep=True`` inside the TTL re-uses the cached values (no execs);
* the cache key includes ``StartedAt`` (a restart re-probes);
* ``invalidate_deep_probe()`` drops the cache, and ``exec()`` calls it.

``container.top()`` is a PASSIVE daemon read (``GET /containers/{id}/top``), so
``running_processes`` stays on the cheap path.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from infra import container_manager as cm_module
from infra.container_manager import ContainerManager


def _started_at(seconds_ago=120):
    """Docker-style ``StartedAt`` string ``seconds_ago`` in the past."""
    ts = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return ts.isoformat().replace("+00:00", "Z")


def _dispatcher(pip_output=None):
    """Fake ``exec_run`` dispatcher matching the probes ``_exec_checked`` issues."""

    def dispatcher(cmd, **kwargs):
        # The payload is the LAST element: mechanism C prepends
        # ``["/bin/sh", "-c", <pidfile script>, "tm-exec"]`` to every payload
        # exec, so ``cmd[2]`` is the wrapper script, not the command.
        command = cmd[-1] if isinstance(cmd, list) and len(cmd) >= 3 else str(cmd)
        if "usage.log" in command:
            return (0, (b"2025-01-01T00:00:00+00:00 | s1 | echo hi\n", b""))
        if "pip list --format=json" in command:
            return (0, (pip_output or b'[{"name":"requests","version":"2.31.0"}]', b""))
        if "du -sh /workspace" in command:
            return (0, (b"12M\t/workspace\n3M\t/home/agent/.local\n", b""))
        if "echo hello" in command:
            return (0, (b"hello\n", b""))
        return (0, (b"", b""))

    return dispatcher


def _manager(dispatcher=None):
    """A manager built without ``__init__`` (no docker daemon); returns (mgr, fake)."""
    manager = ContainerManager.__new__(ContainerManager)  # skip docker.from_env()
    client = MagicMock()
    fake = MagicMock()
    fake.id = "c1"
    fake.name = "tm-1"
    fake.status = "running"
    fake.attrs = {"State": {"StartedAt": _started_at(120)}}
    fake.top.return_value = {
        "Titles": ["PID", "CMD"],
        "Processes": [[1, "/bin/sh"], [42, "python3 main.py"]],
    }
    fake.exec_run.side_effect = dispatcher or _dispatcher()
    client.containers.get.return_value = fake
    client.stats.return_value = {"memory_stats": {"usage": 1234}}
    manager.client = client
    manager.workspace_id = "ws-1"
    manager.session_id = "sess-1"
    manager.container_notes = {}
    manager.workspace_config = {}
    return manager, fake


# ── the cheap path ───────────────────────────────────────────────────────────

def test_default_status_performs_zero_execs():
    """Default status(): no exec, and exec-derived fields are None (unprobed)."""
    manager, fake = _manager()

    result = manager.status("c1")

    fake.exec_run.assert_not_called()
    assert result["status"] == "running"
    assert result["container_id"] == "c1"
    assert result["name"] == "tm-1"
    assert result["memory_usage_bytes"] == 1234
    assert isinstance(result["uptime_seconds"], int)
    assert result["installed_packages"] is None
    assert result["disk_usage"] is None
    assert result["recent_commands"] is None


def test_default_status_reports_why_the_probe_was_skipped():
    manager, _ = _manager()

    probe = manager.status("c1")["deep_probe"]

    assert probe["performed"] is False
    assert probe["cached"] is False
    assert "deep=True" in probe["reason"]


def test_default_status_keeps_the_passive_process_scan():
    """``container.top()`` is a daemon read, not an exec: it stays on the cheap path."""
    manager, fake = _manager()

    result = manager.status("c1")

    assert result["running_processes"] == [
        {"pid": 1, "command": "/bin/sh"},
        {"pid": 42, "command": "python3 main.py"},
    ]
    fake.top.assert_called_once()
    fake.exec_run.assert_not_called()


def test_stopped_container_shallow_reports_no_probe():
    manager, fake = _manager()
    fake.status = "exited"

    result = manager.status("c1")

    assert result["status"] == "exited"
    assert result["deep_probe"]["performed"] is False
    assert result["installed_packages"] is None
    assert result["disk_usage"] is None
    assert result["recent_commands"] is None
    fake.exec_run.assert_not_called()
    fake.top.assert_not_called()


# ── the opt-in deep path ─────────────────────────────────────────────────────

def test_deep_status_collects_the_exec_derived_fields():
    manager, _ = _manager()

    result = manager.status("c1", deep=True)

    assert result["installed_packages"] == [
        {"name": "requests", "version": "2.31.0"}
    ]
    assert result["disk_usage"] == {"workspace": "12M", "packages": "3M"}
    assert result["recent_commands"] == [
        "2025-01-01T00:00:00+00:00 | s1 | echo hi"
    ]
    assert result["deep_probe"] == {"performed": True, "cached": False, "reason": ""}


def test_deep_status_cache_hit_issues_no_further_execs():
    manager, fake = _manager()

    manager.status("c1", deep=True)
    first_execs = fake.exec_run.call_count
    assert first_execs > 0

    second = manager.status("c1", deep=True)

    assert fake.exec_run.call_count == first_execs
    assert second["deep_probe"] == {"performed": True, "cached": True, "reason": ""}
    assert second["installed_packages"] == [
        {"name": "requests", "version": "2.31.0"}
    ]


def test_cache_key_includes_started_at():
    """A restarted container (new StartedAt) is re-probed, not served stale."""
    manager, fake = _manager()

    manager.status("c1", deep=True)
    first_execs = fake.exec_run.call_count

    fake.attrs = {"State": {"StartedAt": _started_at(5)}}
    result = manager.status("c1", deep=True)

    assert fake.exec_run.call_count > first_execs
    assert result["deep_probe"]["cached"] is False


def test_ttl_expiry_reprobes(monkeypatch):
    manager, fake = _manager()

    manager.status("c1", deep=True)
    first_execs = fake.exec_run.call_count

    monkeypatch.setattr(cm_module, "CONTAINER_DEEP_PROBE_TTL_SECONDS", 0)
    manager.status("c1", deep=True)

    assert fake.exec_run.call_count > first_execs


def test_invalidate_deep_probe_forces_a_reprobe():
    manager, fake = _manager()

    manager.status("c1", deep=True)
    first_execs = fake.exec_run.call_count

    manager.invalidate_deep_probe("c1")
    result = manager.status("c1", deep=True)

    assert fake.exec_run.call_count > first_execs
    assert result["deep_probe"]["cached"] is False


def test_invalidate_deep_probe_without_argument_clears_everything():
    manager, fake = _manager()

    manager.status("c1", deep=True)
    first_execs = fake.exec_run.call_count

    manager.invalidate_deep_probe()
    manager.status("c1", deep=True)

    assert fake.exec_run.call_count > first_execs


def test_exec_invalidates_the_cached_probe():
    """Running a command can change packages/disk/history: the cache must drop."""
    manager, fake = _manager()

    manager.status("c1", deep=True)
    before_exec = fake.exec_run.call_count

    assert manager.exec("c1", "echo hello")["stdout"] == "hello\n"
    after_exec = fake.exec_run.call_count
    assert after_exec > before_exec

    result = manager.status("c1", deep=True)

    assert fake.exec_run.call_count > after_exec
    assert result["deep_probe"]["cached"] is False


def test_invalidate_deep_probe_never_raises_without_a_cache():
    manager = ContainerManager.__new__(ContainerManager)  # no __init__

    manager.invalidate_deep_probe()  # must not raise
    manager.invalidate_deep_probe("c1")


@pytest.mark.parametrize("status", ["created", "paused"])
def test_non_running_container_skips_an_opted_in_probe(status):
    manager, fake = _manager()
    fake.status = status

    result = manager.status("c1", deep=True)

    assert result["deep_probe"]["performed"] is False
    assert "not running" in result["deep_probe"]["reason"]
    assert result["installed_packages"] is None
    fake.exec_run.assert_not_called()


def test_ttl_is_read_from_the_config_constant(monkeypatch):
    """The deep-probe TTL is a CONFIG constant, not a module literal.

    Two sources of truth would let ``agent/config/defaults.py`` and this module
    disagree about how long a probe is trustworthy.
    """
    from agent.config import defaults

    assert (cm_module.CONTAINER_DEEP_PROBE_TTL_SECONDS
            is defaults.CONTAINER_DEEP_PROBE_TTL_SECONDS)
    assert defaults.CONTAINER_DEEP_PROBE_TTL_SECONDS == 30
    assert not hasattr(cm_module, "_DEEP_PROBE_TTL_SECONDS"), (
        "the private TTL literal survived the move to config: two sources of "
        "truth for the same number")
