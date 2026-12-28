"""Instrument tests for ``tools/crash_forensics.py``.

These are REAL instrument tests.  Every case spawns a real child process, arms
the real ``faulthandler`` dump, and delivers real signals (SIGABRT / SIGUSR1 /
SIGKILL).  Nothing here mocks ``faulthandler``, ``/proc`` or the sentinel's
file layer, and nothing is skipped.

The module under test is imported exactly the way production imports it
(``web_ui/backend/server.py`` does ``from tools.crash_forensics import ...``),
so these tests exercise the real import path.  The repo root is derived from
this file's own location -- never a hard-coded absolute or worktree path -- so
the suite collects and runs from any checkout, including on CI.  The child
processes perform the same plain import.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

#: Repo root of *this* checkout, derived from the test file's own location.
#: Deliberately not an absolute or worktree path: the same file must work in a
#: linked worktree, in the primary checkout and in the CI checkout.
REPO_ROOT = Path(__file__).resolve().parents[1]

# Production imports ``from tools.crash_forensics import ...`` with the repo
# root importable, so the test does the same.  The insert below is what makes
# ``tools`` importable when pytest is started from elsewhere; it is computed,
# never hard-coded.
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools import crash_forensics as cf  # noqa: E402  (import after sys.path setup)

#: Child prelude: same plain import, then the child defines its own body.
_CHILD_PRELUDE = (
    "import os, signal, sys, time\n"
    f"REPO_ROOT = {str(REPO_ROOT)!r}\n"
    "sys.path.insert(0, REPO_ROOT)\n"
    "from tools import crash_forensics as cf\n"
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _child_env():
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(REPO_ROOT) + ((os.pathsep + existing) if existing else "")
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _spawn(tmp_path, body, name="child"):
    """Write *body* to a child script, run it, read stdout up to ``READY``.

    Any ``KEY=value`` line printed before ``READY`` (or before exit) is
    collected into the returned ``seen`` dict.
    """
    script = Path(tmp_path) / f"{name}.py"
    script.write_text(_CHILD_PRELUDE + body, encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(script)],
        cwd=str(REPO_ROOT),
        env=_child_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    seen = {}
    deadline = time.time() + 15.0
    while time.time() < deadline:
        line = proc.stdout.readline()
        if line == "":
            break
        line = line.strip()
        if line == "READY":
            break
        if "=" in line:
            key, _, value = line.partition("=")
            seen[key.strip()] = value.strip()
    return proc, seen


def _reap(proc):
    try:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)
    except Exception:
        pass


def _close(proc):
    _reap(proc)
    for stream in (proc.stdout, proc.stderr):
        try:
            if stream is not None:
                stream.close()
        except Exception:
            pass


def _dead_pid():
    """Return a pid that is guaranteed gone (a reaped child of this process)."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    pid = proc.pid
    assert not os.path.isdir(f"/proc/{pid}"), f"pid {pid} still exists"
    return pid


def _stderr(proc):
    try:
        return proc.stderr.read() if proc.stderr is not None else ""
    except Exception:
        return ""


def _fault_logs(directory, pid):
    return sorted(Path(directory).glob(f"fault-{pid}-*.log"))


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _wait_for_text(directory, pid, needle, timeout=5.0):
    """Poll the fault log of *pid* until *needle* shows up (or timeout)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for path in _fault_logs(directory, pid):
            text = _read(path)
            if needle in text:
                return True, text
        time.sleep(0.05)
    for path in _fault_logs(directory, pid):
        text = _read(path)
        if needle in text:
            return True, text
    return False, ""


# ---------------------------------------------------------------------------
# 1. fatal signal -> faulthandler dump on disk
# ---------------------------------------------------------------------------


def test_fatal_signal_writes_a_dump(tmp_path):
    directory = tmp_path / "logs" / "forensics"
    body = f"""
TMP = {str(tmp_path)!r}
TARGET = {str(directory)!r}
d = cf.forensics_dir(TMP)
cap = cf.FaultCapture.install(d)
print("target=" + str(cap.path), flush=True)
print("armed=" + str(cf.faulthandler.is_enabled()), flush=True)
print("READY", flush=True)
time.sleep(30)
"""
    proc, seen = _spawn(tmp_path, body, "fatal")
    try:
        assert seen.get("armed") == "True", f"faulthandler not enabled: {seen}"
        os.kill(proc.pid, signal.SIGABRT)
        rc = proc.wait(timeout=10)
        stderr = _stderr(proc)
    finally:
        _close(proc)

    assert rc == -signal.SIGABRT, f"returncode {rc} != {-signal.SIGABRT}; stderr={stderr}"
    logs = _fault_logs(directory, proc.pid)
    existing = sorted(p.name for p in Path(directory).iterdir())
    assert logs, f"no fault-{proc.pid}-*.log in {existing}"
    text = _read(logs[0])
    assert "Fatal Python error" in text, f"dump has no fatal header: {text[:400]!r}"
    assert "Current thread" in text, f"dump has no thread block: {text[:400]!r}"


# ---------------------------------------------------------------------------
# 2. SIGUSR1 registration is reported in-process, in the header and on disk
# ---------------------------------------------------------------------------


def test_sigusr1_registration_is_reported(tmp_path):
    directory = tmp_path / "logs" / "forensics"
    body = f"""
TMP = {str(tmp_path)!r}
d = cf.forensics_dir(TMP)
cap = cf.FaultCapture.install(d)
print("user_signal=" + str(cap.user_signal_registered), flush=True)
print("signal_name=" + str(cap.user_signal), flush=True)
print("reason=" + str(cap.user_signal_reason), flush=True)
print("logpath=" + str(cap.path), flush=True)
cap.close()
"""
    proc, seen = _spawn(tmp_path, body, "sigusr1_reg")
    try:
        rc = proc.wait(timeout=10)
        stderr = _stderr(proc)
    finally:
        _close(proc)

    assert rc == 0, f"child exited {rc}; stderr={stderr}; seen={seen}"
    assert seen.get("user_signal") == "True", f"not registered for a fresh child: {seen}"
    assert seen.get("reason") in ("None", ""), f"registered but gave a reason: {seen}"
    assert seen.get("signal_name") == "SIGUSR1", f"unexpected signal name: {seen}"

    logs = _fault_logs(directory, proc.pid)
    assert logs, f"no fault log for pid {proc.pid}"
    header_line = _read(logs[0]).splitlines()[0]
    header = json.loads(header_line)
    assert header.get("event") == "armed", header_line[:400]
    assert header.get("user_signal") == "SIGUSR1", header_line[:400]
    # The armed record is the receipt that the dump was armed: it must name the
    # user signal as JSON text too (tolerating the encoder's ": " separator).
    assert re.search(r'"user_signal"\s*:\s*"SIGUSR1"', header_line), header_line[:400]


# ---------------------------------------------------------------------------
# 3. SIGUSR1 dumps a LIVE process without killing it
# ---------------------------------------------------------------------------


def test_sigusr1_dumps_a_live_process(tmp_path):
    directory = tmp_path / "logs" / "forensics"
    body = f"""
TMP = {str(tmp_path)!r}
d = cf.forensics_dir(TMP)
cap = cf.FaultCapture.install(d)
print("user_signal=" + str(cap.user_signal_registered), flush=True)
print("READY", flush=True)
time.sleep(30)
"""
    proc, seen = _spawn(tmp_path, body, "sigusr1_live")
    try:
        assert seen.get("user_signal") == "True", f"SIGUSR1 not armed: {seen}"
        os.kill(proc.pid, signal.SIGUSR1)
        found, text = _wait_for_text(directory, proc.pid, "Current thread", timeout=5.0)
        assert found, (
            f"no live dump after SIGUSR1 for pid {proc.pid}; "
            f"logs={[p.name for p in _fault_logs(directory, proc.pid)]}"
        )
        assert "Fatal Python error" not in text, (
            "the SIGUSR1 dump looks like a fatal dump -- the process was not "
            f"supposed to die: {text[:400]!r}"
        )
        assert proc.poll() is None, (
            f"child died on SIGUSR1 (rc={proc.poll()}); stderr={_stderr(proc)}"
        )
    finally:
        _close(proc)


# ---------------------------------------------------------------------------
# 4. a SIGKILLed run leaves a postmortem
# ---------------------------------------------------------------------------


def test_killed_run_leaves_a_postmortem(tmp_path):
    directory = tmp_path / "logs" / "forensics"
    body = f"""
TMP = {str(tmp_path)!r}
d = cf.forensics_dir(TMP)
sentinel = cf.RunSentinel.start(d)
print("marker=" + str(sentinel.path), flush=True)
print("READY", flush=True)
os.kill(os.getpid(), signal.SIGKILL)
time.sleep(30)
"""
    proc, seen = _spawn(tmp_path, body, "killed")
    try:
        rc = proc.wait(timeout=10)
        stderr = _stderr(proc)
    finally:
        _close(proc)

    assert rc == -signal.SIGKILL, f"child was not SIGKILLed: rc={rc} stderr={stderr}"
    marker = Path(seen.get("marker", ""))
    assert re.fullmatch(
        rf"running-{proc.pid}-[0-9a-z]+\.json", marker.name
    ), f"unexpected marker {seen}"

    reports = cf.RunSentinel.check_previous_run(directory)
    assert len(reports) == 1, f"expected exactly one report, got {reports}"
    report = reports[0]
    assert report["verdict"] == "died_unknown_signal", report
    assert report["run_pid"] == proc.pid, report
    assert report["signal"] == "unknown", report
    assert report.get("signal_reason"), report
    assert report["boot_id_match"] is True, report

    postmortems = sorted(Path(directory).glob("postmortem-*.log"))
    assert len(postmortems) == 1, [p.name for p in postmortems]
    text = _read(postmortems[0])
    assert str(proc.pid) in postmortems[0].name or str(proc.pid) in text, text[:400]


# ---------------------------------------------------------------------------
# 5. a clean exit leaves nothing to report
# ---------------------------------------------------------------------------


def test_clean_exit_leaves_no_postmortem(tmp_path):
    directory = tmp_path / "logs" / "forensics"
    body = f"""
TMP = {str(tmp_path)!r}
d = cf.forensics_dir(TMP)
sentinel = cf.RunSentinel.start(d)
print("marker=" + str(sentinel.path), flush=True)
print("READY", flush=True)
sentinel.finish()
"""
    proc, seen = _spawn(tmp_path, body, "clean")
    try:
        rc = proc.wait(timeout=10)
        stderr = _stderr(proc)
    finally:
        _close(proc)

    assert rc == 0, f"child exited {rc}; stderr={stderr}"
    marker = Path(seen.get("marker", ""))
    assert re.fullmatch(rf"running-{proc.pid}-[0-9a-z]+\.json", marker.name), seen
    assert not marker.exists(), f"clean exit left the start marker behind: {marker}"
    receipts = sorted(Path(directory).glob(f"clean-{proc.pid}-*.json"))
    assert len(receipts) == 1, (
        f"no clean-exit receipt in {[p.name for p in Path(directory).iterdir()]}"
    )

    reports = cf.RunSentinel.check_previous_run(directory)
    assert reports == [], f"clean exit was reported as a death: {reports}"
    assert sorted(Path(directory).glob("postmortem-*.log")) == [], (
        "a postmortem file was written for a clean exit"
    )


# ---------------------------------------------------------------------------
# 6. exactly-once: the second check reports nothing
# ---------------------------------------------------------------------------


def test_postmortem_is_reported_exactly_once(tmp_path):
    directory = tmp_path / "logs" / "forensics"
    body = f"""
TMP = {str(tmp_path)!r}
d = cf.forensics_dir(TMP)
sentinel = cf.RunSentinel.start(d)
print("READY", flush=True)
os.kill(os.getpid(), signal.SIGKILL)
time.sleep(30)
"""
    proc, seen = _spawn(tmp_path, body, "killed_once")
    try:
        rc = proc.wait(timeout=10)
        stderr = _stderr(proc)
    finally:
        _close(proc)

    assert rc == -signal.SIGKILL, f"child was not SIGKILLed: rc={rc} stderr={stderr}"

    first = cf.RunSentinel.check_previous_run(directory)
    assert len(first) == 1, f"first check: {first}"
    assert first[0]["run_pid"] == proc.pid, first
    after_first = sorted(p.name for p in Path(directory).glob("postmortem-*.log"))
    assert len(after_first) == 1, after_first

    second = cf.RunSentinel.check_previous_run(directory)
    assert second == [], f"second check re-reported the same death: {second}"
    after_second = sorted(p.name for p in Path(directory).glob("postmortem-*.log"))
    assert after_second == after_first, f"a second postmortem file appeared: {after_second}"

    retired = sorted(Path(directory).glob(f"dead-{proc.pid}-*.json"))
    assert len(retired) == 1, (
        f"marker was not retired: {[p.name for p in Path(directory).iterdir()]}"
    )
    assert sorted(Path(directory).glob(f"running-{proc.pid}-*.json")) == [], (
        f"the marker survived retirement: "
        f"{[p.name for p in Path(directory).iterdir()]}"
    )


# ---------------------------------------------------------------------------
# 7. a live run is not a death
# ---------------------------------------------------------------------------


def test_a_live_marker_is_not_a_death(tmp_path):
    directory = tmp_path / "logs" / "forensics"
    body = f"""
TMP = {str(tmp_path)!r}
d = cf.forensics_dir(TMP)
sentinel = cf.RunSentinel.start(d)
print("marker=" + str(sentinel.path), flush=True)
print("READY", flush=True)
time.sleep(30)
"""
    proc, seen = _spawn(tmp_path, body, "alive")
    try:
        marker = Path(seen.get("marker", ""))
        assert re.fullmatch(rf"running-{proc.pid}-[0-9a-z]+\.json", marker.name), seen
        assert marker.exists(), f"live run has no start marker: {marker}"

        reports = cf.RunSentinel.check_previous_run(directory)
        assert [r for r in reports if r.get("run_pid") == proc.pid] == [], (
            f"a still-running process was reported as dead: {reports}"
        )
        assert reports == [], f"nothing should have been reported here: {reports}"
        assert proc.poll() is None, "the child died while we were checking"
        assert marker.exists(), "the live marker was consumed by the check"
        assert sorted(Path(directory).glob("postmortem-*.log")) == [], (
            "a postmortem file was written for a live run"
        )
    finally:
        _close(proc)  # kill + wait: this test's tmp_path is never reused anyway


# ---------------------------------------------------------------------------
# 8. an unreadable marker is evidence, not something to skip
# ---------------------------------------------------------------------------


def test_malformed_marker_is_reported_not_skipped(tmp_path):
    directory = cf.forensics_dir(tmp_path)
    marker = Path(directory) / "running-999999-00000000.json"
    marker.write_text("{not json", encoding="utf-8")

    reports = cf.RunSentinel.check_previous_run(directory)
    assert len(reports) == 1, f"malformed marker was skipped: {reports}"
    assert reports[0]["verdict"] == "unreadable_marker", reports[0]
    assert reports[0]["run_pid"] == 999999, reports[0]
    assert marker.exists(), (
        "the unreadable marker was retired; it is evidence and must be kept: "
        f"{[p.name for p in Path(directory).iterdir()]}"
    )
    postmortems = sorted(Path(directory).glob("postmortem-*.log"))
    assert len(postmortems) == 1, (
        "an unreadable marker left no durable record: "
        f"{[p.name for p in Path(directory).iterdir()]}"
    )
    assert "999999" in postmortems[0].name or "999999" in _read(postmortems[0]), (
        f"postmortem does not name the run: {_read(postmortems[0])[:400]!r}"
    )
    mode = postmortems[0].stat().st_mode & 0o777
    assert mode == 0o600, (
        f"postmortem {postmortems[0].name} is mode {oct(mode)}; it embeds the "
        "victim's argv/cwd and must not be world-readable"
    )


# ---------------------------------------------------------------------------
# 9. unmeasurable is None, never 0
# ---------------------------------------------------------------------------


def test_unmeasurable_is_none_never_zero():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    dead_pid = proc.pid
    assert not os.path.isdir(f"/proc/{dead_pid}"), f"pid {dead_pid} still exists"

    assert cf.rss_kb(dead_pid) is None, "rss_kb of a dead pid is not None"
    assert cf.fd_count(dead_pid) is None, "fd_count of a dead pid is not None"

    # 999999 is outside any live pid range on this host; guard the literal form
    # only when it really is unmeasurable, so the assertion can never be a lie.
    if not os.path.isdir("/proc/999999"):
        assert cf.rss_kb(999999) is None, "rss_kb(999999) is not None"
        assert cf.fd_count(999999) is None, "fd_count(999999) is not None"

    own = cf.rss_kb()
    assert own is not None, "rss_kb() of the current process is None"
    assert own > 0, f"rss_kb() == {own}, expected > 0"


# ---------------------------------------------------------------------------
# 10/11. server wiring: the entry point arms the instrument and reports deaths
# ---------------------------------------------------------------------------


def test_server_wiring_installs_and_reports(tmp_path):
    # Imported here on purpose: ``web_ui.backend.server`` builds the FastAPI app
    # at import time (no server is started), which is heavy enough that it is
    # worth paying only in the tests that need it.
    from web_ui.backend.server import _install_crash_forensics

    result = _install_crash_forensics(tmp_path)
    assert "unavailable" not in result, f"instrument failed to arm: {result}"

    fault_log = Path(result["fault_log"])
    assert fault_log.exists(), f"fault_log does not exist: {fault_log}"
    assert fault_log.parent == Path(tmp_path), fault_log

    marker = Path(result["sentinel"].path)
    assert re.fullmatch(
        rf"running-{os.getpid()}-[0-9a-z]+\.json", marker.name
    ), f"unexpected start-marker name: {marker.name}"
    assert marker.exists(), (
        f"no start marker for our own pid in "
        f"{sorted(p.name for p in Path(tmp_path).iterdir())}"
    )
    assert marker.parent == Path(tmp_path), marker
    assert isinstance(result["postmortems"], list), result

    # A second arming must never raise (the boot path may call it twice).
    second = _install_crash_forensics(tmp_path)
    assert isinstance(second, dict), second
    assert second.get("unavailable") is None, second

    try:
        for res in (result, second):
            res["sentinel"].finish()
    finally:
        assert not marker.exists(), "finish() did not retire our own marker"


def test_server_wiring_never_raises_when_dir_unusable():
    from web_ui.backend.server import _install_crash_forensics

    result = _install_crash_forensics("/proc/definitely-not-writable/x")
    assert isinstance(result, dict), result
    assert result.get("unavailable"), f"an unusable directory was reported as armed: {result}"
    assert "fault_log" not in result, result


def test_server_startup_path_owns_sigusr1_at_the_fault_log(tmp_path):
    """The server's own startup path is what the SIGUSR1 dump lands in.

    ``main()`` arms crash forensics as its first statement, and that
    registration is the one that makes ``kill -USR1 <pid>`` dump every
    thread's stack into the fault log.  A second registration anywhere in the
    server would silently retarget the dump to stderr, so this pins the target
    itself -- in a child, because a missing handler means SIGUSR1 kills the
    process, not that an assertion fails.
    """
    directory = tmp_path / "logs" / "forensics"
    body = f"""
TMP = {str(tmp_path)!r}
from web_ui.backend.server import _install_crash_forensics

result = _install_crash_forensics(cf.forensics_dir(TMP))
print("fault_log=" + str(result.get("fault_log")), flush=True)
print("READY", flush=True)
os.kill(os.getpid(), signal.SIGUSR1)
time.sleep(30)
"""
    proc, seen = _spawn(tmp_path, body, "server_sigusr1")
    try:
        fault_log = Path(seen.get("fault_log", ""))
        assert fault_log.is_file(), (
            f"the startup path armed no fault log: {seen}; stderr={_stderr(proc)}"
        )
        found, text = _wait_for_text(
            fault_log.parent, proc.pid, "Current thread", timeout=10.0
        )
        assert found, (
            f"no live stack dump in the fault log after SIGUSR1; "
            f"logs={[p.name for p in _fault_logs(directory, proc.pid)]}; "
            f"stderr={_stderr(proc)}"
        )
        assert "Fatal Python error" not in text, (
            "the SIGUSR1 dump looks like a fatal dump -- the process was not "
            f"supposed to die: {text[:400]!r}"
        )
        assert proc.poll() is None, (
            f"the server child died on SIGUSR1 (rc={proc.poll()}); "
            f"stderr={_stderr(proc)}"
        )
    finally:
        _close(proc)




# ---------------------------------------------------------------------------
# 12. F1: an unreadable boot_id must not promote a live pid to a death
# ---------------------------------------------------------------------------


def test_live_pid_with_unreadable_boot_id_is_not_a_death(tmp_path, monkeypatch):
    """boot_match is None when boot_id cannot be read -- and ``is not False``.

    Before the fix the guard was ``boot_match is True and alive is True``, so a
    missing boot_id made ``boot_match`` None and a *live* child was reported as
    a death.  The child here writes a real marker and then keeps running; only
    the parent's view of the boot is blinded.
    """
    directory = cf.forensics_dir(tmp_path)
    body = f"""
directory = cf.forensics_dir({str(tmp_path)!r})
sentinel = cf.RunSentinel.start(directory)
print("marker=" + str(sentinel.path))
print("READY")
time.sleep(30)
"""
    proc, seen = _spawn(tmp_path, body, "unreadable_boot")
    try:
        marker = Path(seen.get("marker", ""))
        assert marker.exists(), f"live child wrote no marker: {seen}"

        # Blind the parent: no boot_id on this side means boot_match is None.
        monkeypatch.setattr(cf, "read_boot_id", lambda *a, **k: None)
        assert cf.read_boot_id() is None, "the patch did not take effect"

        reports = cf.RunSentinel.check_previous_run(directory)
        assert [r for r in reports if r.get("run_pid") == proc.pid] == [], (
            "a still-running process was reported as dead because boot_id was "
            f"unreadable: {reports}"
        )
        assert marker.exists(), (
            "the live child's marker was retired: an unmeasurable boot must "
            "not be promoted to a death verdict"
        )
    finally:
        _close(proc)


# ---------------------------------------------------------------------------
# 13. F2: the same pid number from a DIFFERENT boot is not "us"
# ---------------------------------------------------------------------------


def test_previous_boot_pid_reuse_is_reported_not_skipped(tmp_path):
    """A previous boot's run handed our pid must still be reported.

    The old guard was ``run_pid == os.getpid()`` alone, which silently
    discarded the death receipt of any run that happened to share our pid
    number across a reboot -- exactly the case a pid is not unique for.
    """
    foreign_boot = "00000000-0000-0000-0000-000000000000"
    this_boot = "11111111-1111-1111-1111-111111111111"
    assert foreign_boot != this_boot

    directory = cf.forensics_dir(tmp_path)
    boot8 = cf._boot8(foreign_boot)
    marker = Path(directory) / f"running-{os.getpid()}-{boot8}.json"
    marker.write_text(
        json.dumps(
            {
                "event": "start",
                "ts": "2024-01-01T00:00:00Z",
                "pid": os.getpid(),
                "boot_id": foreign_boot,
                "boot8": boot8,
                "argv": ["python", "server.py"],
                "cwd": "/srv/app",
            }
        ),
        encoding="utf-8",
    )

    # ``this_boot`` is passed explicitly so the test does not depend on the
    # host having a readable /proc/sys/kernel/random/boot_id.
    reports = cf.RunSentinel.check_previous_run(directory, current_boot_id=this_boot)
    assert len(reports) == 1, (
        f"a previous boot's marker for our own pid was skipped as 'us': {reports}"
    )
    report = reports[0]
    assert report["verdict"] == "reboot", report
    assert report["run_pid"] == os.getpid(), report
    assert report["boot_id_match"] is False, report
    assert report["run_argv"] == ["python", "server.py"], report
    assert (Path(directory) / f"dead-{os.getpid()}-{boot8}.json").exists(), (
        "the foreign-boot marker was not retired: "
        f"{[p.name for p in Path(directory).iterdir()]}"
    )
    assert sorted(Path(directory).glob("postmortem-*.log")), (
        "a reported death left no durable record: "
        f"{[p.name for p in Path(directory).iterdir()]}"
    )


# ---------------------------------------------------------------------------
# 14. F4b: a clean exit that could not retire its marker is not a death
# ---------------------------------------------------------------------------


def test_stuck_marker_with_clean_receipt_is_not_a_death(tmp_path):
    """``finish()`` writes the receipt FIRST; the marker may survive it.

    If the unlink fails, the marker stays behind with no evidence of the clean
    exit unless the receipt is examined.  Without the receipt check that pair
    manufactured a postmortem for a run that shut down perfectly.
    """
    directory = cf.forensics_dir(tmp_path)
    boot_id = cf.read_boot_id()
    boot8 = cf._boot8(boot_id)
    dead_pid = _dead_pid()

    marker = Path(directory) / f"running-{dead_pid}-{boot8}.json"
    marker.write_text(
        json.dumps(
            {
                "event": "start",
                "ts": "2024-01-01T00:00:00Z",
                "pid": dead_pid,
                "boot_id": boot_id,
                "boot8": boot8,
                "argv": ["python", "server.py"],
                "cwd": "/srv/app",
            }
        ),
        encoding="utf-8",
    )
    receipt = Path(directory) / f"clean-{dead_pid}-{boot8}.json"
    receipt.write_text(
        json.dumps(
            {
                "event": "clean_exit_marker_stuck",
                "ts": "2024-01-01T00:00:01Z",
                "pid": dead_pid,
                "boot8": boot8,
                "marker_removed": False,
                "marker_remove_error": "PermissionError: simulated",
                "marker_path": str(marker),
            }
        ),
        encoding="utf-8",
    )

    reports = cf.RunSentinel.check_previous_run(directory)
    assert reports == [], f"a clean exit was reported as a death: {reports}"
    assert sorted(Path(directory).glob("postmortem-*.log")) == [], (
        "a clean exit wrote a postmortem: "
        f"{[p.name for p in Path(directory).iterdir()]}"
    )
    retired = Path(directory) / f"dead-{dead_pid}-{boot8}.json"
    assert retired.exists(), (
        "the stuck marker was not retired: "
        f"{[p.name for p in Path(directory).iterdir()]}"
    )
    assert not marker.exists(), (
        "the exonerated marker was left in place, so every later boot redoes "
        "the same bookkeeping"
    )
    assert receipt.exists(), (
        "the clean-exit receipt was deleted instead of used: "
        f"{[p.name for p in Path(directory).iterdir()]}"
    )


# ---------------------------------------------------------------------------
# 15. F6: an unreadable fault log has no tail -- None, not []
# ---------------------------------------------------------------------------


def test_unreadable_fault_log_tail_is_none_not_empty(tmp_path):
    """``[]`` would claim "this log is empty"; the truth is "cannot be read"."""
    directory = cf.forensics_dir(tmp_path)
    boot8 = cf._boot8(cf.read_boot_id())
    dead_pid = _dead_pid()

    marker = Path(directory) / f"running-{dead_pid}-{boot8}.json"
    marker.write_text(
        json.dumps(
            {
                "event": "start",
                "ts": "2024-01-01T00:00:00Z",
                "pid": dead_pid,
                "boot_id": cf.read_boot_id(),
                "boot8": boot8,
                "argv": ["python", "server.py"],
                "cwd": "/srv/app",
            }
        ),
        encoding="utf-8",
    )
    fault_log = Path(directory) / f"fault-{dead_pid}-20240101T000000Z.log"
    fault_log.write_text("Fatal Python error: Segmentation fault\n", encoding="utf-8")

    os.chmod(fault_log, 0o000)
    try:
        # chmod 0o000 cannot stop a root reader.  When this process can still
        # read it, the same unreadability is produced with a directory of the
        # same name (open() then raises IsADirectoryError).  The assertion is
        # identical either way -- only how the failure is induced adapts.
        try:
            fault_log.read_text(encoding="utf-8")
            readable_as_root = True
        except OSError:
            readable_as_root = False
        if readable_as_root:
            fault_log.unlink()
            fault_log.mkdir()
            made_unreadable_by = "directory"
        else:
            made_unreadable_by = "mode 0o000"

        reports = cf.RunSentinel.check_previous_run(directory)
        assert len(reports) == 1, (
            f"expected one postmortem for pid {dead_pid}, got {reports}"
        )
        fault_logs = reports[0]["fault_logs"]
        assert fault_logs is not None, reports[0]
        assert len(fault_logs) == 1, fault_logs
        assert fault_logs[0]["tail"] is None, (
            f"an unreadable fault log ({made_unreadable_by}) reported a tail of "
            f"{fault_logs[0]['tail']!r}; [] would claim it is empty"
        )
    finally:
        if fault_log.is_dir():
            fault_log.rmdir()
        else:
            os.chmod(fault_log, 0o600)


# ---------------------------------------------------------------------------
# 16. F9: prune caps the bookkeeping and never touches evidence
# ---------------------------------------------------------------------------


def test_prune_caps_markers_but_never_evidence(tmp_path):
    """``prune`` bounds ``dead-*``/``clean-*`` and leaves every log alone."""
    directory = cf.forensics_dir(tmp_path)
    for index in range(12):
        (Path(directory) / f"dead-{index + 1}-aaaaaaaa.json").write_text(
            "{}", encoding="utf-8"
        )
        (Path(directory) / f"clean-{index + 1}-aaaaaaaa.json").write_text(
            "{}", encoding="utf-8"
        )
    fault_log = Path(directory) / "fault-1-x.log"
    fault_log.write_text("Fatal Python error: Segmentation fault\n", encoding="utf-8")
    postmortem = Path(directory) / "postmortem-x-1.log"
    postmortem.write_text('{"verdict": "died_unknown_signal"}\n', encoding="utf-8")

    error = cf.prune(directory, keep=5)
    assert error is None, f"prune reported a failure: {error}"

    dead = sorted(Path(directory).glob("dead-*.json"))
    clean = sorted(Path(directory).glob("clean-*.json"))
    assert len(dead) <= 5, f"prune kept {len(dead)} dead markers: {[p.name for p in dead]}"
    assert len(clean) <= 5, f"prune kept {len(clean)} receipts: {[p.name for p in clean]}"
    assert len(dead) + len(clean) == 5, (
        "prune did not keep exactly the 5 newest bookkeeping files: "
        f"{[p.name for p in Path(directory).iterdir()]}"
    )
    assert fault_log.exists(), (
        "prune deleted a fault log: fault logs are evidence, not bookkeeping"
    )
    assert postmortem.exists(), "prune deleted a postmortem file"

    # The one receipt prune must NOT delete is the one that still has its
    # marker: that pair is the clean-exit exoneration F4b relies on.  Both
    # halves are pinned, so a safeguard that protects nothing (or everything)
    # cannot pass.
    protected_boot8 = "bbbbbbbb"
    protected_marker = Path(directory) / f"running-424242-{protected_boot8}.json"
    protected_marker.write_text("{}", encoding="utf-8")
    protected_receipt = Path(directory) / f"clean-424242-{protected_boot8}.json"
    protected_receipt.write_text("{}", encoding="utf-8")

    assert cf.prune(directory, keep=0) is None
    assert protected_receipt.exists(), (
        "prune deleted the receipt whose marker is still present: that is the "
        "pair that proves a clean exit"
    )
    assert protected_marker.exists(), "prune deleted a live marker"

    protected_marker.unlink()
    assert cf.prune(directory, keep=0) is None
    assert not protected_receipt.exists(), (
        "prune kept a receipt whose marker is gone: receipts would accumulate "
        "without bound"
    )

    # A normal directory must prune cleanly -- an error string here would mean
    # the instrument complains on every single boot.
    sentinel = cf.RunSentinel.start(directory)
    try:
        assert sentinel.prune_error is None, sentinel.prune_error
    finally:
        sentinel.finish()


# ---------------------------------------------------------------------------
# 17. F3: the marker name carries the boot id
# ---------------------------------------------------------------------------


def test_marker_name_carries_the_boot_id(tmp_path):
    """Two boots can hand the same pid number; the name must disambiguate."""
    directory = cf.forensics_dir(tmp_path)
    expected_boot8 = cf._boot8(cf.read_boot_id())

    sentinel = cf.RunSentinel.start(directory)
    try:
        assert sentinel.boot8 == expected_boot8, (sentinel.boot8, expected_boot8)
        names = sorted(
            p.name for p in Path(directory).glob(f"running-{os.getpid()}-*.json")
        )
        assert len(names) == 1, (
            f"expected one marker for pid {os.getpid()}: "
            f"{[p.name for p in Path(directory).iterdir()]}"
        )
        assert names[0] == f"running-{os.getpid()}-{expected_boot8}.json", names[0]
        assert re.fullmatch(rf"running-{os.getpid()}-[0-9a-z]+\.json", names[0]), names
        assert not (Path(directory) / f"running-{os.getpid()}.json").exists(), (
            "a bare running-<pid>.json was written: the boot id is missing"
        )
        payload = json.loads(
            (Path(directory) / names[0]).read_text(encoding="utf-8")
        )
        assert payload["boot8"] == expected_boot8, payload
    finally:
        sentinel.finish()



# ---------------------------------------------------------------------------
# portability guard
# ---------------------------------------------------------------------------


def test_module_imports_without_a_sandbox_path():
    """The module must import, and this file must not name an authoring path.

    A hard-coded absolute or worktree path in this file is not a failing test:
    at module import it raises ``FileNotFoundError`` and aborts *collection*
    of the whole suite.  So the file is checked against its own source.

    The needles below are built by concatenation on purpose: written whole
    they would appear in the source being searched and the check would be
    circular (it would always fail).  Concatenation keeps the literal out of
    the file while still matching the forbidden text.
    """
    from tools import crash_forensics as reimported

    assert reimported is cf, "the imports must resolve to the same module object"
    assert reimported.__file__ is not None
    assert str(REPO_ROOT) in reimported.__file__, (reimported.__file__, REPO_ROOT)

    source = Path(__file__).read_text(encoding="utf-8")
    forbidden = ("/" + "workspace", "." + "worktrees/")
    for needle in forbidden:
        assert needle not in source, (
            f"this test file depends on where it was authored: {needle!r} found"
        )
    # No bespoke by-path loader: production imports the module by name.
    assert "spec_from_file" + "_location" not in source

