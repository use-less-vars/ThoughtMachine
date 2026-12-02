"""Tests for scripts/tm_witness.py.

Each test fails if the requirement it covers breaks:
  1 signal record carries the real sender (si_pid/si_uid) from /proc
  2 the child actually RECEIVED the forwarded signal and exited gracefully
    (this is the inherited-sigmask bug detector)
  3 exit record present with the right returncode
  4 a SIGKILLed child produces verdict "hard_kill_no_signal" on the next start
  5 boot_id comparison: different boot_id -> "reboot" (no real reboot needed)
  6 the ledger is append-only: earlier bytes are byte-identical after a rerun
"""

import hashlib
import json
import os
import pathlib
import signal
import subprocess
import sys
import threading
import time
import traceback

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
WITNESS = REPO_ROOT / "scripts" / "tm_witness.py"
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import tm_witness  # noqa: E402  (needs scripts/ on sys.path)

pytestmark = pytest.mark.timeout(60)

#: Why THIS host cannot supervise, or None when it can -- the module's own probe,
#: the same one the witness refuses on, so the skip verdict and the runtime
#: verdict can never disagree.  Probed by capability, not by a platform name.
UNSUPPORTED = tm_witness.unsupported_reason()

#: Every test that drives the real witness needs the real capability: without
#: signal.sigwaitinfo there is no sender provenance to assert on, and without a
#: readable /proc/sys/kernel/random/boot_id there is no boot identity to compare.
#: The refusal test below must run everywhere (a green skip would prove nothing),
#: so it is the one test that does not carry this mark.
LINUX_ONLY = pytest.mark.skipif(
    UNSUPPORTED is not None,
    reason="tm_witness needs signal.sigwaitinfo and /proc (Linux); %s" % (UNSUPPORTED,),
)

CHILD_SOURCE = '''
import pathlib
import signal
import sys
import time

marker = pathlib.Path(sys.argv[1])


def _graceful(signo, _frame):
    marker.write_text("graceful %d" % signo)
    raise SystemExit(0)


signal.signal(signal.SIGTERM, _graceful)
signal.signal(signal.SIGINT, _graceful)
signal.signal(signal.SIGHUP, _graceful)
pathlib.Path(str(marker) + ".ready").write_text("ready")
while True:
    time.sleep(0.02)
'''

QUICK_SOURCE = "raise SystemExit(0)\n"


def _write_script(tmp_path, name, source):
    script = tmp_path / name
    script.write_text(source)
    return script


def _start(tmp_path, ledger=None, target=None):
    ledger = pathlib.Path(ledger) if ledger is not None else tmp_path / "ledger.jsonl"
    if target is None:
        target = _write_script(tmp_path, "child.py", CHILD_SOURCE)
    marker = tmp_path / "marker.txt"
    argv = [
        sys.executable, str(WITNESS),
        "--ledger", str(ledger),
        "--",
        sys.executable, str(target), str(marker),
    ]
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return proc, ledger, marker


def _records(path):
    try:
        text = pathlib.Path(path).read_text()
    except FileNotFoundError:
        return []
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _events(records, name):
    return [r for r in records if r.get("event") == name]


def _wait_for(predicate, timeout=20.0, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None


def _term_scenario(tmp_path):
    """Start the witness, wait for the child to install its handlers, then send
    SIGTERM *from this test process* to the witness (which must forward it)."""
    proc, ledger, marker = _start(tmp_path)
    try:
        ready = _wait_for(lambda: pathlib.Path(str(marker) + ".ready").exists())
        assert ready, "child never became ready; stderr=%r" % (proc.stderr.read() if proc.poll() is not None else "")
        assert _wait_for(lambda: _events(_records(ledger), "birth")), "no birth record"
        os.kill(proc.pid, signal.SIGTERM)
        proc.wait(timeout=25)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    return proc, ledger, marker, _records(ledger)


@LINUX_ONLY
def test_signal_record_captures_sender_provenance(tmp_path):
    proc, ledger, marker, records = _term_scenario(tmp_path)
    signals = _events(records, "signal")
    assert signals, "no signal record in ledger: %r" % (records,)
    record = signals[0]
    assert record["signo"] == int(signal.SIGTERM)
    assert record["signame"] == "SIGTERM"
    assert record["si_pid"] == os.getpid(), "si_pid is not the test process"
    assert record["si_uid"] == os.getuid()
    assert record["origin"] == "proc"
    assert record["sender_comm"], "sender_comm not resolved from /proc"
    assert isinstance(record["ts"], str) and record["ts"].endswith("+00:00")


@LINUX_ONLY
def test_child_received_forwarded_signal_and_exited_gracefully(tmp_path):
    proc, ledger, marker, records = _term_scenario(tmp_path)
    assert marker.exists(), "child never ran its SIGTERM handler (signal was not delivered)"
    assert marker.read_text().strip() == "graceful %d" % int(signal.SIGTERM)
    exits = _events(records, "exit")
    assert exits, "no exit record"
    assert exits[-1]["signaled_by"] is None, "child was killed instead of exiting gracefully"
    assert proc.returncode == 0


@LINUX_ONLY
def test_exit_record_has_correct_returncode(tmp_path):
    proc, ledger, marker, records = _term_scenario(tmp_path)
    exits = _events(records, "exit")
    assert len(exits) == 1, "expected exactly one exit record, got %r" % (exits,)
    assert exits[0]["returncode"] == 0
    assert exits[0]["returncode"] == proc.returncode
    assert exits[0]["signaled_by"] is None
    assert exits[0]["dirty_shutdown"] is False
    assert isinstance(exits[0]["duration_s"], float)
    snapshots = _events(records, "snapshot")
    assert len(snapshots) == 1, "no death-time snapshot record"
    assert "live_children" in snapshots[0]
    assert "backend_startup_log" in snapshots[0]


@LINUX_ONLY
def test_sigkilled_child_yields_hard_kill_verdict(tmp_path):
    ledger = tmp_path / "killed.jsonl"
    proc, _ledger, _marker = _start(tmp_path, ledger=ledger)
    try:
        birth = _wait_for(lambda: _events(_records(ledger), "birth"))
        assert birth, "no birth record"
        os.kill(birth[0]["pid"], signal.SIGKILL)
        proc.wait(timeout=25)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)

    records = _records(ledger)
    exits = _events(records, "exit")
    assert exits, "no exit record after SIGKILL"
    assert exits[-1]["signaled_by"] == int(signal.SIGKILL)
    assert not _events(records, "signal"), "unexpected signal record for an unobserved SIGKILL"

    quick = _write_script(tmp_path, "quick.py", QUICK_SOURCE)
    proc2, _l, _m = _start(tmp_path, ledger=ledger, target=quick)
    try:
        proc2.wait(timeout=25)
    finally:
        if proc2.poll() is None:
            proc2.kill()
            proc2.wait(timeout=10)

    verdicts = _events(_records(ledger), "verdict")
    assert verdicts, "restart emitted no verdict record"
    assert verdicts[-1]["verdict"] == "hard_kill_no_signal"
    assert verdicts[-1]["prior_run_id"] == birth[0]["run_id"]


@LINUX_ONLY
def test_boot_id_comparison_classifies_reboot_without_rebooting(tmp_path):
    current_boot_id = tm_witness.read_boot_id()
    assert current_boot_id, "/proc/sys/kernel/random/boot_id unreadable"
    stale_boot_id = "00000000-0000-0000-0000-00000000dead"
    assert stale_boot_id != current_boot_id

    ledger = tmp_path / "fabricated.jsonl"
    birth = {
        "event": "birth", "ts": "2026-01-01T00:00:00+00:00", "run_id": "stale-run",
        "boot_id": stale_boot_id, "pid": 4242, "ppid": 1, "sid": 4242, "pgid": 4242,
        "argv": ["fake"], "cwd": "/", "git_head": None, "python": "3.12.3", "uptime_s": 1.0,
    }
    ledger.write_text(json.dumps(birth) + "\n")
    record = tm_witness.evaluate_previous_run(tm_witness.load_records(ledger), current_boot_id, "new-run")
    assert record is not None, "no verdict for an unfinished run"
    assert record["verdict"] == "reboot"
    assert record["prior_run_id"] == "stale-run"
    assert record["event"] == "verdict"

    same_boot_birth = dict(birth, run_id="same-boot-run", boot_id=current_boot_id)
    ledger.write_text(json.dumps(same_boot_birth) + "\n")
    record2 = tm_witness.evaluate_previous_run(tm_witness.load_records(ledger), current_boot_id, "new-run")
    assert record2["verdict"] == "hard_kill_no_signal"

    exited = dict(same_boot_birth, event="exit", returncode=0, signaled_by=None,
                  duration_s=1.0, dirty_shutdown=False, run_id="same-boot-run")
    ledger.write_text(json.dumps(same_boot_birth) + "\n" + json.dumps(exited) + "\n")
    assert tm_witness.evaluate_previous_run(tm_witness.load_records(ledger), current_boot_id, "new-run") is None


@LINUX_ONLY
def test_ledger_is_append_only_across_runs(tmp_path):
    quick = _write_script(tmp_path, "quick.py", QUICK_SOURCE)
    ledger = tmp_path / "append.jsonl"

    proc1, _l, _m = _start(tmp_path, ledger=ledger, target=quick)
    try:
        proc1.wait(timeout=25)
    finally:
        if proc1.poll() is None:
            proc1.kill()
            proc1.wait(timeout=10)
    first = ledger.read_bytes()
    assert first, "first run wrote nothing"

    proc2, _l, _m = _start(tmp_path, ledger=ledger, target=quick)
    try:
        proc2.wait(timeout=25)
    finally:
        if proc2.poll() is None:
            proc2.kill()
            proc2.wait(timeout=10)
    second = ledger.read_bytes()

    assert len(second) > len(first), "second run appended nothing"
    assert second[: len(first)] == first, "earlier bytes changed: ledger is not append-only"
    assert hashlib.sha256(second[: len(first)]).hexdigest() == hashlib.sha256(first).hexdigest()

    records = _records(ledger)
    assert records[0]["event"] == "birth", "record 1 is no longer the first birth record"
    assert len(_events(records, "birth")) == 2

# --------------------------------------------------------------------------- #
# TASK A: the child must die with the supervisor (PR_SET_PDEATHSIG)
# --------------------------------------------------------------------------- #
def _pid_gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


#: A throwaway supervisor for the capability probe below: it arms
#: PR_SET_PDEATHSIG=SIGKILL in its OWN child, reports "armed", then waits to be
#: SIGKILLed.  Nothing here touches the witness.
_PDEATHSIG_PROBE_SOURCE = '''
import subprocess, sys, time

child = (
    "import ctypes, os, sys, time\\n"
    "libc = ctypes.CDLL(None, use_errno=True)\\n"
    "if libc.prctl(1, 9, 0, 0, 0) != 0:\\n"
    "    print('prctl-failed', flush=True)\\n"
    "    sys.exit(3)\\n"
    "print('armed', flush=True)\\n"
    "time.sleep(60)\\n"
)
proc = subprocess.Popen([sys.executable, "-c", child], stdout=subprocess.PIPE, text=True)
print("child %d" % proc.pid, flush=True)
print("state %s" % (proc.stdout.readline().strip() or "no-output"), flush=True)
time.sleep(60)
'''


def _pdeathsig_observable(tmp_path):
    """Is PR_SET_PDEATHSIG HONOURED here, or merely ACCEPTED?

    Probed against libc directly, never through the witness: a throwaway
    supervisor arms PR_SET_PDEATHSIG=SIGKILL in its own child, is then SIGKILLed
    itself, and we watch whether the child really goes away.  An environment that
    accepts the prctl and never delivers the signal makes the capability
    unobservable -- a fact about THIS container, not about the code.
    """
    probe = tmp_path / "pdeathsig_probe.py"
    probe.write_text(_PDEATHSIG_PROBE_SOURCE)
    supervisor = subprocess.Popen(
        [sys.executable, str(probe)],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    child_pid = None
    state = None
    try:
        deadline = time.time() + 10.0
        while time.time() < deadline:
            line = supervisor.stdout.readline()
            if not line:
                break
            parts = line.split()
            if len(parts) == 2 and parts[0] == "child":
                child_pid = int(parts[1])
            elif len(parts) == 2 and parts[0] == "state":
                state = parts[1]
                break
        if child_pid is None or state != "armed":
            return False
        supervisor.kill()  # SIGKILL the probe's supervisor: nothing catchable
        supervisor.wait(timeout=10)
        return bool(_wait_for(lambda: _pid_gone(child_pid), timeout=3.0, interval=0.05))
    finally:
        if supervisor.poll() is None:
            supervisor.kill()
            supervisor.wait(timeout=10)
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except OSError:
                pass


@LINUX_ONLY
def test_child_dies_with_the_witness_even_on_sigkill(tmp_path):
    """If kill_thoughtmachine.sh SIGKILLs the witness, the backend must not be
    left behind holding the port.  Remove the prctl() call and this fails."""
    # Capability-gated, never skipped for convenience: where PDEATHSIG is not
    # OBSERVABLE (probed directly against libc, below) the guarantee is
    # unverified HERE -- which is not the same claim as "it passed".
    if not _pdeathsig_observable(tmp_path):
        pytest.skip(
            "PR_SET_PDEATHSIG is not observable in this environment (tested: child "
            "survived the supervisor's SIGKILL); the guarantee is unverified HERE, "
            "not disproven"
        )
    ledger = tmp_path / "pdeath.jsonl"
    argv = [
        sys.executable, str(WITNESS),
        "--ledger", str(ledger),
        "--",
        sys.executable, "-c", "import time; time.sleep(120)",
    ]
    proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    child_pid = None
    try:
        birth = _wait_for(lambda: _events(_records(ledger), "birth"))
        assert birth, "no birth record for the sleep child"
        child_pid = birth[0]["pid"]
        assert not _pid_gone(child_pid), "child was already dead before the test"
        proc.kill()  # SIGKILL the supervisor: nothing catchable, no forwarding
        proc.wait(timeout=10)
        gone = _wait_for(lambda: _pid_gone(child_pid), timeout=3.0, interval=0.05)
        assert gone, (
            "child %d survived the supervisor's SIGKILL (PR_SET_PDEATHSIG missing): "
            "it would orphan the backend and hold the port" % child_pid
        )
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except OSError:
                pass


# --------------------------------------------------------------------------- #
# TASK B: size rotation must not lose or reorder a single record
# --------------------------------------------------------------------------- #
@LINUX_ONLY
def test_rotation_by_size_keeps_every_record_and_prunes_archives(tmp_path):
    path = tmp_path / "ledger.jsonl"
    ledger = tm_witness.Ledger(str(path))
    payload = "x" * 65536
    first_bytes = None
    written = 0
    total = 0
    try:
        while total <= 9 * 1024 * 1024:
            total += ledger.append({"event": "probe", "seq": written, "payload": payload})
            written += 1
            if first_bytes is None:
                first_bytes = path.read_bytes()
    finally:
        ledger.close()

    assert written > 100, "test did not write enough data to rotate: %d records" % written
    archives = sorted(p for p in path.parent.iterdir() if p.name != "ledger.jsonl")
    assert archives, "no rotated archive appeared after %d bytes" % total
    for archive in archives:
        assert archive.name.startswith("ledger.") and archive.name.endswith(".jsonl"), archive.name

    live = path.read_bytes()
    ordered = [a.read_bytes() for a in archives] + [live]
    assert ordered[0].startswith(first_bytes), (
        "the oldest archive does not start with the very first record: "
        "rotation lost or rewrote the beginning of the ledger"
    )
    seqs = []
    for chunk in ordered:
        for line in chunk.splitlines():  # a partial record would fail json.loads
            record = json.loads(line)
            if record.get("event") == "probe":
                seqs.append(record["seq"])
    assert seqs == list(range(written)), (
        "records lost/reordered across rotation boundaries: %d of %d survived"
        % (len(seqs), written)
    )

    # pruning keeps exactly N archives
    pruned_dir = tmp_path / "prune"
    pruned_dir.mkdir()
    pruned = tm_witness.Ledger(str(pruned_dir / "ledger.jsonl"),
                               rotate_bytes=4096, keep_archives=2)
    try:
        for seq in range(40):
            pruned.append({"event": "probe", "seq": seq, "payload": "y" * 1024})
    finally:
        pruned.close()
    kept = sorted(p.name for p in pruned_dir.iterdir() if p.name != "ledger.jsonl")
    assert len(kept) == 2, "expected exactly 2 kept archives, got %r" % (kept,)
    # The newest record may legitimately be the one that triggered the last
    # rotation, leaving the live file empty; what must never happen is losing
    # the newest record entirely.  Check the survivors, not the live size.
    survivors = []
    for name in kept + ["ledger.jsonl"]:
        for line in (pruned_dir / name).read_bytes().splitlines():
            if line.strip():
                survivors.append(json.loads(line)["seq"])
    assert max(survivors) == 39, "the newest record was lost by pruning: %r" % (survivors,)



# --------------------------------------------------------------------------- #
# TASK B: fork() must happen while the process is still SINGLE-THREADED
#
# The waiter thread used to be started before os.fork().  On Python 3.12 that
# makes os.fork() emit
#     DeprecationWarning: This process (pid=...) is multi-threaded, use of
#     fork() may lead to deadlocks in the child.
# A signal that arrives in that window is also recorded before the child pid is
# published, so it can only be delivered by sigwaitinfo() once the waiter runs.
# Moving waiter.start() back above the fork makes this test fail on the
# "multi-threaded" assertion.
# --------------------------------------------------------------------------- #
SLEEP_SOURCE = "import time\ntime.sleep(120)\n"


def _queued_signal_probe(ledger_path):
    """Fork-side half of block (c): block SIGTERM, queue one at *this* process,
    then prove the waiter sees it and forwards it to the child.

    This may only ever run in a forked child -- the pending SIGTERM is aimed at
    getpid(), and the pytest process must never be that pid.  Success is a
    normal return; every failure raises, for the child to report and then leave
    through os._exit().
    """
    queue = tm_witness.Ledger(ledger_path)
    dummy = None
    mask = {int(signal.SIGTERM)}
    try:
        # Spawn the dummy BEFORE installing the mask: an exec'd child inherits
        # the blocking mask, so a dummy forked after the block would ignore the
        # very SIGTERM this probe proves is forwarded.
        dummy = subprocess.Popen([sys.executable, "-c", SLEEP_SOURCE])
        signal.pthread_sigmask(signal.SIG_BLOCK, mask)
        os.kill(os.getpid(), signal.SIGTERM)  # blocked -> only queued
        assert signal.SIGTERM in signal.sigpending(), "signal was not queued"
        state = {"lock": threading.Lock(), "child_pid": dummy.pid, "pending": []}
        threading.Thread(
            target=tm_witness._signal_waiter,
            args=(queue, "queued-run", mask, state),
            name="tm-witness-sigwait-test",
            daemon=True,
        ).start()
        recorded = _wait_for(lambda: _events(_records(ledger_path), "signal"))
        assert recorded, "the waiter never saw the queued SIGTERM"
        assert recorded[0]["signo"] == int(signal.SIGTERM), recorded[0]
        assert recorded[0]["si_pid"] == os.getpid(), recorded[0]
        assert _wait_for(lambda: dummy.poll() is not None, timeout=15), (
            "the queued SIGTERM was recorded but never forwarded to the child"
        )
        assert dummy.returncode == -int(signal.SIGTERM), dummy.returncode
    finally:
        # Drain before unblocking: a still-pending SIGTERM kills whoever
        # unblocks the mask.  Here that is a throwaway child, and an empty
        # sigpending() also proves the waiter CONSUMED the queued signal.
        while signal.SIGTERM in signal.sigpending():
            signal.sigtimedwait(mask, 0.1)
        signal.pthread_sigmask(signal.SIG_SETMASK, [])
        if dummy is not None and dummy.poll() is None:
            dummy.kill()
            dummy.wait(timeout=10)
        queue.close()


@LINUX_ONLY
def test_fork_happens_before_the_waiter_thread_starts(tmp_path):
    # --- (a) a normal run must not fork from a multi-threaded process -------
    ledger = tmp_path / "single_threaded.jsonl"
    quick = _write_script(tmp_path, "quick.py", QUICK_SOURCE)
    proc, _ledger, _marker = _start(tmp_path, ledger=ledger, target=quick)
    try:
        _out, err = proc.communicate(timeout=25)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    assert proc.returncode == 0, "witness failed: %r" % (err,)
    assert "multi-threaded" not in err, (
        "os.fork() ran in a multi-threaded process (waiter thread started "
        "before the fork): %r" % (err,)
    )

    # --- (b) SIGTERM racing the fork must still be recorded AND forwarded ---
    race_ledger = tmp_path / "race.jsonl"
    sleepy = _write_script(tmp_path, "sleepy.py", SLEEP_SOURCE)
    argv = [
        sys.executable, str(WITNESS),
        "--ledger", str(race_ledger),
        "--",
        sys.executable, str(sleepy),
    ]
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        birth = _wait_for(lambda: _events(_records(race_ledger), "birth"))
        assert birth, "no birth record"
        os.kill(proc.pid, signal.SIGTERM)  # immediately after the birth record
        _out, err = proc.communicate(timeout=25)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)

    assert "multi-threaded" not in err, "fork() ran multi-threaded: %r" % (err,)
    race_records = _records(race_ledger)
    signals = _events(race_records, "signal")
    assert signals, "the racy SIGTERM was never recorded: %r" % (race_records,)
    assert signals[0]["signo"] == int(signal.SIGTERM)
    assert signals[0]["si_pid"] == os.getpid(), "sender provenance lost in the race"
    exits = _events(race_records, "exit")
    assert exits, "no exit record after the racy SIGTERM"
    assert exits[-1]["signaled_by"] == int(signal.SIGTERM), (
        "the racy SIGTERM was recorded but not forwarded to the child"
    )
    assert proc.returncode == 128 + int(signal.SIGTERM)

    # --- (c) deterministic proof that a QUEUED signal is still delivered ----
    # The signal is blocked in the main thread and sent to ourselves while NO
    # waiter exists yet, so it can only sit pending in the kernel.  The waiter,
    # started afterwards, must see it and forward it -- exactly the case the old
    # ordering dropped on the floor.
    #
    # It runs in a fork()ed CHILD, never in the pytest process.  A still-pending
    # SIGTERM is a live grenade: the in-process version killed the whole run
    # with exit 143 as soon as the block unwound with the signal still queued,
    # so a broken waiter looked like a crashed CI job instead of a failed test.
    # The child is the only getpid() that signal can reach, it always leaves
    # through os._exit(), and the parent re-derives the verdict from the wait
    # status and then from the ledger.
    queue_ledger = tmp_path / "queued.jsonl"
    report = tmp_path / "queued-child-report.txt"
    queued_pid = os.fork()
    if queued_pid == 0:
        # ---- child: the ONLY target of the self-directed SIGTERM -----------
        rc = 1
        try:
            _queued_signal_probe(queue_ledger)
            rc = 0
        except BaseException:  # noqa: BLE001 -- report, then leave for good
            try:
                report.write_text("forked probe failed:\n" + traceback.format_exc())
            except BaseException:  # noqa: BLE001 -- the exit code says it anyway
                pass
        finally:
            os._exit(rc)  # never unwind into the parent's stack
    # ---- parent: no signal was ever sent to THIS process -------------------
    deadline = time.time() + 30
    status = None
    while time.time() < deadline:
        reaped, raw_status = os.waitpid(queued_pid, os.WNOHANG)
        if reaped == queued_pid:
            status = raw_status
            break
        time.sleep(0.02)
    if status is None:
        os.kill(queued_pid, signal.SIGKILL)
        os.waitpid(queued_pid, 0)
    assert status is not None, "the forked queued-signal probe never finished"
    detail = report.read_text() if report.exists() else "<no report written>"
    assert os.WIFEXITED(status), (
        "the forked probe died on a signal (wait status %r) instead of exiting: "
        "the queued SIGTERM was not consumed by the waiter.\n%s" % (status, detail)
    )
    assert os.WEXITSTATUS(status) == 0, (
        "the forked probe failed (exit %d).\n%s" % (os.WEXITSTATUS(status), detail)
    )
    queued_records = _records(queue_ledger)
    queued_signals = _events(queued_records, "signal")
    assert queued_signals, (
        "the waiter never saw the queued SIGTERM: %r" % (queued_records,)
    )
    assert queued_signals[0]["signo"] == int(signal.SIGTERM)
    assert queued_signals[0]["si_pid"] == queued_pid, (
        "sender provenance lost: the queued SIGTERM came from the forked probe "
        "(pid %d), not from %r" % (queued_pid, queued_signals[0]["si_pid"])
    )



# --------------------------------------------------------------------------- #
# FIX A: `shutdown` is decided by PROVENANCE, not by "was it signalled?"
#
# `dirty_shutdown = signaled_by is not None` calls every signalled death dirty.
# The backend we supervise is uvicorn, whose capture_signals() restores the
# original handlers and then re-raises the signal, so a SIGTERM we forwarded
# ourselves ends in a *signalled* death that is the orderly outcome.  Each test
# below pins one branch of classify_shutdown().
# --------------------------------------------------------------------------- #
def _send_and_wait(tmp_path, ledger_name, target, signo, to_child=False):
    """Run the witness on `target`, send `signo` (to the witness, or straight to
    the child pid from the birth record), and return the exit record."""
    ledger = tmp_path / ledger_name
    proc, _ledger, _marker = _start(tmp_path, ledger=ledger, target=target)
    try:
        birth = _wait_for(lambda: _events(_records(ledger), "birth"))
        assert birth, "no birth record"
        os.kill(birth[0]["pid"] if to_child else proc.pid, signo)
        proc.wait(timeout=25)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    records = _records(ledger)
    exits = _events(records, "exit")
    assert exits, "no exit record; records=%r" % (records,)
    return proc, records, exits[-1]


@LINUX_ONLY
def test_forwarded_sigterm_is_an_orderly_shutdown(tmp_path):
    """A SIGTERM WE forwarded, answered by a clean exit: orderly, not dirty."""
    proc, ledger, marker, records = _term_scenario(tmp_path)
    exit_record = _events(records, "exit")[-1]
    assert exit_record["signaled_by"] is None
    assert exit_record["shutdown"] == "orderly", (
        "a SIGTERM this witness forwarded is reported as %r" % (exit_record["shutdown"],)
    )
    assert exit_record["dirty_shutdown"] is False


@LINUX_ONLY
def test_forwarded_sighup_is_unhandled_signal(tmp_path):
    """uvicorn's HANDLED_SIGNALS is (SIGINT, SIGTERM): it installs NO SIGHUP
    handler, so a HUP we forward kills the backend.  That is not orderly."""
    sleepy = _write_script(tmp_path, "sleepy.py", SLEEP_SOURCE)
    proc, records, exit_record = _send_and_wait(
        tmp_path, "hup.jsonl", sleepy, signal.SIGHUP,
    )
    assert [r["signo"] for r in _events(records, "signal")] == [int(signal.SIGHUP)]
    assert exit_record["signaled_by"] == int(signal.SIGHUP)
    assert exit_record["shutdown"] == "unhandled_signal"
    assert exit_record["dirty_shutdown"] is True
    assert proc.returncode == 128 + int(signal.SIGHUP)


@LINUX_ONLY
def test_sigterm_we_never_forwarded_is_unattributed(tmp_path):
    """Somebody killed the child behind our back: that must not be reported as
    the orderly stop we perform, and it must be dirty."""
    sleepy = _write_script(tmp_path, "sleepy.py", SLEEP_SOURCE)
    proc, records, exit_record = _send_and_wait(
        tmp_path, "direct-term.jsonl", sleepy, signal.SIGTERM, to_child=True,
    )
    assert not _events(records, "signal"), "the witness never saw that SIGTERM"
    assert exit_record["signaled_by"] == int(signal.SIGTERM)
    assert exit_record["shutdown"] == "unattributed_signal", (
        "an unwitnessed kill is reported as %r" % (exit_record["shutdown"],)
    )
    assert exit_record["dirty_shutdown"] is True


@LINUX_ONLY
def test_direct_sigkill_is_reported_as_killed(tmp_path):
    """SIGKILL can never be forwarded, so it is always somebody else's doing."""
    sleepy = _write_script(tmp_path, "sleepy.py", SLEEP_SOURCE)
    proc, records, exit_record = _send_and_wait(
        tmp_path, "direct-kill.jsonl", sleepy, signal.SIGKILL, to_child=True,
    )
    assert exit_record["signaled_by"] == int(signal.SIGKILL)
    assert exit_record["shutdown"] == "killed"
    assert exit_record["dirty_shutdown"] is True
    assert proc.returncode == 128 + int(signal.SIGKILL)


@LINUX_ONLY
def test_nonzero_exit_is_a_crash_not_a_clean_exit(tmp_path):
    """The child chose to fail: exit code 3 is a crash, and dirty."""
    crash = _write_script(tmp_path, "crash.py", "raise SystemExit(3)\n")
    ledger = tmp_path / "crash.jsonl"
    proc, _ledger, _marker = _start(tmp_path, ledger=ledger, target=crash)
    try:
        proc.wait(timeout=25)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    exits = _events(_records(ledger), "exit")
    assert exits, "no exit record"
    exit_record = exits[-1]
    assert exit_record["returncode"] == 3
    assert exit_record["signaled_by"] is None
    assert exit_record["shutdown"] == "crash"
    assert exit_record["dirty_shutdown"] is True, (
        "exit code 3 was reported as a clean shutdown"
    )
    assert proc.returncode == 3


# --------------------------------------------------------------------------- #
# FIX B: live_children -- who is STILL ALIVE when the child dies
#
# `probe_leftover_children()` only reaped and returned the pids of processes
# that had ALREADY EXITED, i.e. it reported the opposite of a leftover.  The
# cases below need a survivor that stays parented to the witness: a bash
# process substitution is forked by bash BEFORE `exec "$@"`, so after the exec
# the /bin/sleep is a child of the witness, with no PR_SET_PDEATHSIG of its own.
# --------------------------------------------------------------------------- #
def _start_under_bash(tmp_path, survivor):
    """Run the witness with `survivor` set up as a process substitution."""
    ledger = tmp_path / "survivor.jsonl"
    quick = _write_script(tmp_path, "quick.py", QUICK_SOURCE)
    argv = [
        "bash", "-c", 'exec "$@" > >(%s)' % (survivor,), "bash",
        sys.executable, str(WITNESS),
        "--ledger", str(ledger),
        "--",
        sys.executable, str(quick),
    ]
    # Both streams go to /dev/null: the survivor inherits the write ends, so a
    # pipe here would never reach EOF and communicate() would hang.
    proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    return proc, ledger


@LINUX_ONLY
def test_live_child_is_reported_in_the_death_snapshot(tmp_path):
    """A process still running when the backend dies is a real leftover."""
    proc, ledger = _start_under_bash(tmp_path, "/bin/sleep 60")
    try:
        proc.wait(timeout=25)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    assert proc.returncode == 0, "witness failed with %r" % (proc.returncode,)

    snapshots = _events(_records(ledger), "snapshot")
    assert snapshots, "no death-time snapshot record"
    live = snapshots[0]["live_children"]
    survivors = [child for child in live if child.get("comm") == "sleep"]
    try:
        assert survivors, (
            "the surviving /bin/sleep 60 was not reported in live_children: %r" % (live,)
        )
        assert survivors[0]["cmdline"] == ["/bin/sleep", "60"], survivors[0]
        assert isinstance(survivors[0]["pid"], int)
    finally:
        for child in survivors:
            try:
                os.kill(child["pid"], signal.SIGKILL)
            except OSError:
                pass


@LINUX_ONLY
def test_exited_child_is_not_reported_as_a_leftover(tmp_path):
    """A child that already exited is a zombie, not a leftover: reporting the
    pids of processes we merely have not reaped yet is exactly the old bug."""
    proc, ledger = _start_under_bash(tmp_path, "/bin/sh -c 'exit 0'")
    try:
        proc.wait(timeout=25)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    assert proc.returncode == 0, "witness failed with %r" % (proc.returncode,)
    snapshots = _events(_records(ledger), "snapshot")
    assert snapshots, "no death-time snapshot record"
    assert snapshots[0]["live_children"] == [], (
        "an already-exited child was reported as a leftover: %r"
        % (snapshots[0]["live_children"],)
    )


@LINUX_ONLY
def test_read_git_head_matches_git_rev_parse():
    """read_git_head() parses git's own files instead of spawning git, so it
    must still agree with the answer git itself gives for this checkout."""
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    try:
        git = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:  # no git installed
        pytest.skip("git is unavailable: %r" % (exc,))
    if git.returncode != 0:
        pytest.skip("git cannot resolve HEAD here: %s" % git.stderr.strip()[:200])
    assert tm_witness.read_git_head() == git.stdout.strip()


def test_unsupported_host_is_refused_before_anything_is_forked(tmp_path, capsys):
    """A host that cannot attribute a signal must be REFUSED, not half-started.

    Runs on every platform and is deliberately NOT marked LINUX_ONLY: the
    interesting case is precisely the host that cannot supervise, and a skipped
    test would make that case unobservable.  Both capabilities are simulated in
    turn -- deleting ``signal.sigwaitinfo`` is the real absence, and stubbing the
    boot-id read covers the other probe without needing a fake /proc.
    """
    marker = tmp_path / "child-ran"
    command = [sys.executable, "-c", "open(%r, 'w').write('ran')" % str(marker)]

    cases = [
        (
            "sigwaitinfo",
            tmp_path / "no-sigwaitinfo.jsonl",
            # raising=False: on a host where the capability is ALREADY absent this
            # test must still run (that is the host it exists for), so deleting it
            # must be a no-op rather than an AttributeError.
            lambda mp: mp.delattr(signal, "sigwaitinfo", raising=False),
        ),
        (
            "boot_id",
            tmp_path / "no-boot-id.jsonl",
            lambda mp: mp.setattr(tm_witness, "read_boot_id", lambda: None),
        ),
    ]

    for capability, ledger, break_capability in cases:
        # The capability must stay broken for the whole run, not merely while it is
        # asserted on: the detector and ``main`` are both read inside this block.
        # (Collecting the cases first and running them afterwards would silently
        # restore the capability and turn this into a test of a working host.)
        with pytest.MonkeyPatch.context() as mp:
            break_capability(mp)
            assert tm_witness.unsupported_reason() is not None, (
                "the detector did not notice that %s is unusable" % (capability,)
            )
            rc = tm_witness.main(["--ledger", str(ledger), "--"] + command)
            err = capsys.readouterr().err

            assert rc == tm_witness.EX_UNSUPPORTED, (
                "refusal used exit %r, not the documented %r (EX_CONFIG)"
                % (rc, tm_witness.EX_UNSUPPORTED)
            )
            # The refusal must name the capability that is really missing.  On a
            # host where signal.sigwaitinfo is genuinely absent the boot-id case
            # can never be reached -- the first probe refuses -- so sigwaitinfo is
            # then the only honest name, and demanding the exact sentence keeps
            # that escape hatch from swallowing a real misattribution.
            named = capability in err or (
                capability == "boot_id"
                and "signal.sigwaitinfo is missing" in err
                and not hasattr(signal, "sigwaitinfo")
            )
            assert named, (
                "stderr does not name the missing capability %r: %r" % (capability, err)
            )
            assert "provenance" in err, (
                "stderr does not say what is impossible: %r" % (err,)
            )

            # (c) nothing was forked: no ledger at all, therefore no birth record,
            # and the command never ran.
            assert not ledger.exists(), (
                "the ledger was created although the witness refused to supervise: %r"
                % (ledger,)
            )
            births = _events(_records(ledger), "birth") if ledger.exists() else []
            assert births == [], "a birth record was written: %r" % (births,)
            assert not marker.exists(), (
                "the command ran although the witness cannot supervise: %r" % (marker,)
            )


# --------------------------------------------------------------------------- #
# memory / cgroup sampling -- the only evidence a SIGKILL can leave behind
# --------------------------------------------------------------------------- #
#: The interval a sampling test runs at.  Small on purpose: the sampler takes its
#: first sample IMMEDIATELY and then one per interval, so a short-lived child at
#: the production 10.0 s interval would only ever leave ONE sample behind and the
#: ring/bounding claims would be vacuously true.
SAMPLE_INTERVAL_SMALL = 0.05

#: A child that simply lives for ~3 s: long enough for several samples to land at
#: SAMPLE_INTERVAL_SMALL, short enough to keep the suite fast.  Any extra argv
#: (the marker the other child needs) is ignored.
SLEEPER_SOURCE = '''
import time

time.sleep(3.0)
'''

#: How a launched witness has a module CONSTANT patched.  The witness runs in its
#: own process, so `monkeypatch` in this one cannot reach it: the constant is
#: seeded into the witness process' module namespace before `main()` runs, which
#: is what a monkeypatch *is* -- just on the other side of the process boundary.
#: Nothing else is replaced: the fork, the child, the signals, the sampler and
#: the ledger are all the real thing.
LAUNCHER_TEMPLATE = '''
import sys

sys.path.insert(0, %(scripts)r)
import tm_witness

tm_witness.__dict__.update(%(overrides)r)
# `Sampler.__init__` binds `SAMPLE_INTERVAL_S` as a PYTHON DEFAULT at import time,
# so patching the module constant alone would never reach the sampler the
# supervisor constructs (`Sampler(child_pid)` uses the bound default).  The
# default is re-bound FROM the patched constant so the constant is what runs.
tm_witness.Sampler.__init__.__defaults__ = (
    tm_witness.SAMPLE_INTERVAL_S, tm_witness.SAMPLE_BUFFER, None,
)
sys.argv = %(argv)r
raise SystemExit(tm_witness.main())
'''


def _start_patched(tmp_path, overrides, ledger=None, target=None):
    """Start the real witness with module constants patched (see LAUNCHER_TEMPLATE)."""
    ledger = pathlib.Path(ledger) if ledger is not None else tmp_path / "ledger.jsonl"
    if target is None:
        target = _write_script(tmp_path, "child.py", CHILD_SOURCE)
    marker = tmp_path / "marker.txt"
    argv = [
        str(WITNESS),
        "--ledger", str(ledger),
        "--",
        sys.executable, str(target), str(marker),
    ]
    launcher = tmp_path / "launcher.py"
    launcher.write_text(LAUNCHER_TEMPLATE % {
        "scripts": str(REPO_ROOT / "scripts"),
        "overrides": dict(overrides),
        "argv": argv,
    })
    proc = subprocess.Popen(
        [sys.executable, str(launcher)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    return proc, ledger, marker


def _finish(proc):
    """Wait for the witness, killing it only if it overran (never as a happy path)."""
    try:
        proc.wait(timeout=25)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
    return proc


@LINUX_ONLY
def test_sampler_records_real_samples(tmp_path):
    """A living child leaves a real RSS trajectory, and the ring stays bounded."""
    sleeper = _write_script(tmp_path, "sleeper.py", SLEEPER_SOURCE)
    ledger = tmp_path / "sampled.jsonl"
    proc, _l, _m = _start_patched(
        tmp_path, {"SAMPLE_INTERVAL_S": SAMPLE_INTERVAL_SMALL}, ledger=ledger, target=sleeper,
    )
    assert _wait_for(lambda: _events(_records(ledger), "birth")), (
        "no birth record; stderr=%r" % (proc.stderr.read() if proc.poll() is not None else "",)
    )
    _finish(proc)

    records = _records(ledger)
    exits = _events(records, "exit")
    assert exits, "no exit record for a child that slept 3 s: %r" % (records,)
    exit_record = exits[-1]

    taken = exit_record["samples_taken"]
    assert isinstance(taken, int), "samples_taken is not an int: %r" % (taken,)
    assert taken >= 2, (
        "a 3 s child sampled every %ss must leave several samples, got %r"
        % (SAMPLE_INTERVAL_SMALL, taken)
    )
    assert exit_record["sample_errors"] == 0, (
        "the sampler reported errors while the child was alive: %r / %r"
        % (exit_record["sample_errors"], exit_record["first_sample_error"])
    )
    rss_peak = exit_record["rss_kb_peak"]
    assert isinstance(rss_peak, int) and rss_peak > 0, (
        "rss_kb_peak is not a positive int (None/0 would be a failed measurement): %r" % (rss_peak,)
    )
    last = exit_record["last_samples"]
    assert isinstance(last, list) and last, "last_samples is not a non-empty list: %r" % (last,)
    assert len(last) <= 12, "last_samples ring is unbounded: %d entries" % (len(last),)
    assert len(last) <= tm_witness.SAMPLE_BUFFER, (
        "last_samples carries %d entries, more than SAMPLE_BUFFER=%d"
        % (len(last), tm_witness.SAMPLE_BUFFER)
    )
    # The ring is not the whole run: it really did discard older samples.
    assert taken > len(last), (
        "expected the %d-taken ring to have dropped samples, got %d of %d"
        % (taken, len(last), taken)
    )
    assert all(isinstance(entry.get("ts"), str) for entry in last), last


@LINUX_ONLY
def test_a_read_after_the_reap_is_not_a_sampling_error():
    """The child LEAVING is the sampler's own ending, not a failed measurement.

    The deterministic form of the CI failure: instead of hoping a tick lands in
    the window between waitpid() and sampler.stop(), the reap is done here and
    the sampler is then given several intervals to notice it.  A sampler that
    cannot tell "gone" from "broken" counts the departure as a sampling error,
    and the counter stops describing the child's health (which is how the 3.13
    leg read as a failure when nothing had gone wrong).
    """
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    sampler = tm_witness.Sampler(child.pid, interval=SAMPLE_INTERVAL_SMALL)
    try:
        sampler.start()
        assert _wait_for(lambda: sampler.taken >= 2), (
            "the sampler never took 2 samples of a live child: %r taken / %r"
            % (sampler.taken, sampler.first_error)
        )
        os.kill(child.pid, signal.SIGKILL)
        reaped, _status = os.waitpid(child.pid, 0)
        assert reaped == child.pid
        # waitpid() was ours, so keep Popen's bookkeeping consistent with it.
        child.returncode = -signal.SIGKILL
        # Several intervals AFTER the reap: the post-reap read is the case under
        # test, so it must actually happen (asserted below, not assumed).
        time.sleep(5 * SAMPLE_INTERVAL_SMALL)
    finally:
        sampler.stop()
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)

    stats = sampler.stats()
    assert stats["sample_errors"] == 0, (
        "a read after the reap was counted as a sampling error: %r / %r"
        % (stats["sample_errors"], stats["first_sample_error"])
    )
    assert stats["first_sample_error"] is None, stats["first_sample_error"]
    assert stats["stopped_because_child_gone"] is True, (
        "the sampler did not report that the child had left -- so no post-reap "
        "read happened and the assertions above proved nothing; stats=%r" % (stats,)
    )


@LINUX_ONLY
def test_an_unreadable_live_child_is_still_a_sampling_error(monkeypatch):
    """The other half of the distinction: unmeasured-but-alive must still count."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    monkeypatch.setattr(tm_witness, "read_status_fields", lambda pid: None)
    sampler = tm_witness.Sampler(child.pid, interval=SAMPLE_INTERVAL_SMALL)
    try:
        sampler.start()
        assert _wait_for(lambda: sampler.errors >= 1), (
            "an unreadable status file for a LIVE child was not counted: %r"
            % (sampler.first_error,)
        )
        time.sleep(2 * SAMPLE_INTERVAL_SMALL)
    finally:
        sampler.stop()
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)

    stats = sampler.stats()
    assert stats["sample_errors"] >= 1, stats
    assert "live child" in (stats["first_sample_error"] or ""), (
        "the error text does not say the child was still there: %r"
        % (stats["first_sample_error"],)
    )
    assert stats["stopped_because_child_gone"] is False, stats


@LINUX_ONLY
def test_unreadable_cgroup_is_null_with_a_reason(tmp_path, monkeypatch):
    """An unreadable hierarchy yields null WITH a reason -- never a claimed 0."""
    missing = tmp_path / "no-such-cgroup-mount"
    assert not missing.exists()
    monkeypatch.setattr(tm_witness, "CGROUP_MOUNT", str(missing))

    # (a) directly: `mount` defaults resolve CGROUP_MOUNT at CALL time.
    direct = tm_witness.discover_cgroup(os.getpid())
    assert direct["mount"] == str(missing)
    assert direct["readable"] is False, "a non-existent mount was reported readable"
    assert direct["oom"] is None, "unreadable oom was turned into %r" % (direct["oom"],)
    assert direct["oom_kill"] is None, "unreadable oom_kill became a claimed %r" % (direct["oom_kill"],)
    assert direct["memory_max_bytes"] is None, (
        "unreadable memory.max became a claimed %r" % (direct["memory_max_bytes"],)
    )
    assert isinstance(direct["reason"], str) and direct["reason"].strip(), (
        "an unreadable cgroup must carry a reason, got %r" % (direct["reason"],)
    )

    # (b) the same through a REAL run: the birth record must carry the nulls.
    quick = _write_script(tmp_path, "quick.py", QUICK_SOURCE)
    ledger = tmp_path / "nocgroup.jsonl"
    proc, _l, _m = _start_patched(
        tmp_path, {"CGROUP_MOUNT": str(missing)}, ledger=ledger, target=quick,
    )
    _finish(proc)

    records = _records(ledger)
    births = _events(records, "birth")
    assert births, "no birth record: %r" % (records,)
    cgroup = births[-1]["cgroup"]
    assert cgroup["mount"] == str(missing)
    assert cgroup["readable"] is False, "birth cgroup claimed readable with no hierarchy"
    assert cgroup["oom"] is None, "birth cgroup oom is %r, not null" % (cgroup["oom"],)
    assert cgroup["oom_kill"] is None, "birth cgroup oom_kill is %r, not null" % (cgroup["oom_kill"],)
    assert cgroup["memory_max_bytes"] is None, (
        "birth cgroup memory_max_bytes is %r, not null" % (cgroup["memory_max_bytes"],)
    )
    assert isinstance(cgroup["reason"], str) and cgroup["reason"].strip(), (
        "unreadable birth cgroup carries no reason: %r" % (cgroup["reason"],)
    )

    # ...and a counter neither side could read must not become a delta of 0.
    exits = _events(records, "exit")
    assert exits, "no exit record: %r" % (records,)
    assert exits[-1]["oom_kill_delta"] is None, (
        "unreadable counters produced a delta of %r" % (exits[-1]["oom_kill_delta"],)
    )
    assert isinstance(exits[-1]["oom_kill_delta_reason"], str), exits[-1]


def test_oom_kill_delta_arithmetic():
    """The delta is arithmetic on two readable counters, and null on anything else."""
    assert tm_witness.oom_kill_delta({"oom_kill": 3}, {"oom_kill": 5}) == (2, None)
    assert tm_witness.oom_kill_delta({"oom_kill": 7}, {"oom_kill": 7}) == (0, None)

    delta, reason = tm_witness.oom_kill_delta(
        {"oom_kill": None, "reason": "birth unreadable"}, {"oom_kill": 5},
    )
    assert delta is None, "a null birth counter produced a delta of %r" % (delta,)
    assert isinstance(reason, str) and reason.strip(), "no reason for the null delta"
    assert "birth unreadable" in reason, reason

    delta, reason = tm_witness.oom_kill_delta(
        {"oom_kill": 3}, {"oom_kill": None, "reason": "exit unreadable"},
    )
    assert delta is None, "a null exit counter produced a delta of %r" % (delta,)
    assert isinstance(reason, str) and "exit unreadable" in reason, reason

    # A missing side is null too: absence is not zero either.
    delta, reason = tm_witness.oom_kill_delta({}, {"oom_kill": 1})
    assert delta is None and isinstance(reason, str) and reason.strip(), (delta, reason)


def _post_mortem(birth_cgroup_path, shutdown, delta, delta_reason=None):
    """A birth + exit pair shaped like the ledger's, for evaluate_previous_run."""
    birth = {
        "event": "birth", "ts": "2026-01-01T00:00:00+00:00", "run_id": "prior-run",
        "boot_id": "boot-x", "pid": 4242, "ppid": 1, "sid": 4242, "pgid": 4242,
        "argv": ["fake"], "cwd": "/", "git_head": None, "python": "3.12.3",
        "uptime_s": 1.0,
        "cgroup": {
            "path": birth_cgroup_path, "mount": "/sys/fs/cgroup", "readable": True,
            "oom": 0, "oom_kill": 0, "memory_max_bytes": 512 * 1024 * 1024, "reason": None,
        },
    }
    exit_record = {
        "event": "exit", "ts": "2026-01-01T00:00:02+00:00", "run_id": "prior-run",
        "returncode": -int(signal.SIGKILL), "signaled_by": int(signal.SIGKILL),
        "duration_s": 2.0, "shutdown": shutdown, "dirty_shutdown": True,
        "oom_kill_delta": delta, "oom_kill_delta_reason": delta_reason,
        "rss_kb_peak": 4096, "rss_kb_last": 4096, "samples_taken": 3,
        "sample_errors": 0, "first_sample_error": None, "psi_full_avg10_peak": 0.0,
        "last_samples": [],
    }
    return [birth, exit_record]


def test_verdict_oom_kill_when_the_counter_moved():
    """A killed run whose cgroup oom_kill counter rose is an OOM kill -- as EVIDENCE."""
    cgroup_path = "/sys/fs/cgroup/my.slice/tm-witness.scope"
    records = _post_mortem(cgroup_path, "killed", 1)
    record = tm_witness.evaluate_previous_run(records, "boot-x", "new-run")
    assert record is not None, "no verdict for a killed prior run"
    assert record["verdict"] == "oom_kill", record
    assert record["prior_run_id"] == "prior-run"

    evidence = record["evidence"]
    assert isinstance(evidence, str) and evidence.strip(), "the verdict carries no evidence"
    assert "1" in evidence, "the evidence does not name the delta: %r" % (evidence,)
    assert "rose by 1" in evidence, "the evidence does not say the counter rose: %r" % (evidence,)
    assert cgroup_path in evidence, "the evidence does not name the cgroup path: %r" % (evidence,)
    # The caveat is the point: this is circumstantial, not proof.
    lowered = evidence.lower()
    assert "whole cgroup" in lowered, (
        "the evidence does not say the counter is cgroup-wide: %r" % (evidence,)
    )
    assert "not proof" in lowered, "the evidence claims proof: %r" % (evidence,)
    assert "uncatchable" in lowered, (
        "the evidence does not say SIGKILL is uncatchable: %r" % (evidence,)
    )


def test_verdict_stays_hard_kill_when_the_counter_did_not_move_or_is_unknown():
    """delta 0 and delta null both stay hard_kill -- and null is never read as zero."""
    unmoved = tm_witness.evaluate_previous_run(
        _post_mortem("/sys/fs/cgroup/unmoved.scope", "killed", 0), "boot-x", "new-run",
    )
    assert unmoved is not None, "no verdict for an unmoved counter"
    assert unmoved["verdict"] == "hard_kill_no_signal", unmoved
    assert "did not move" in unmoved["evidence"], (
        "the evidence does not say the counter stayed put: %r" % (unmoved["evidence"],)
    )
    assert "/sys/fs/cgroup/unmoved.scope" in unmoved["evidence"], unmoved["evidence"]

    unknown = tm_witness.evaluate_previous_run(
        _post_mortem(
            "/sys/fs/cgroup/unknown.scope", "killed", None,
            delta_reason="memory.events is unreadable at '/sys/fs/cgroup/unknown.scope'",
        ),
        "boot-x", "new-run",
    )
    assert unknown is not None, "a null delta produced no verdict"
    assert unknown["verdict"] == "hard_kill_no_signal", unknown
    assert unknown["verdict"] != "oom_kill", "an unreadable counter was read as an OOM kill"
    lowered = unknown["evidence"].lower()
    assert "unreadable" in lowered, (
        "the evidence does not say the counters were unreadable: %r" % (unknown["evidence"],)
    )
    assert "neither confirmed nor ruled out" in lowered, (
        "the evidence overstates what an unreadable counter proves: %r"
        % (unknown["evidence"],)
    )
    assert "not a zero" in lowered, (
        "the evidence does not distinguish null from zero: %r" % (unknown["evidence"],)
    )
    # The two cases are not the same claim: one ruled OOM out, the other did not.
    assert unmoved["evidence"] != unknown["evidence"]


@LINUX_ONLY
def test_sigkilled_child_carries_the_new_fields_and_stops_the_sampler(tmp_path):
    """A real SIGKILL leaves the sampler fields on BOTH records, and no live thread."""
    ledger = tmp_path / "fields.jsonl"
    proc, _l, _m = _start(tmp_path, ledger=ledger)
    try:
        birth = _wait_for(lambda: _events(_records(ledger), "birth"))
        assert birth, "no birth record"
        # Let at least one sample land before the death (the first one is immediate).
        time.sleep(0.5)
        os.kill(birth[0]["pid"], signal.SIGKILL)
        _finish(proc)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)

    records = _records(ledger)
    exits = _events(records, "exit")
    snapshots = _events(records, "snapshot")
    assert exits, "no exit record after SIGKILL: %r" % (records,)
    assert snapshots, "no death snapshot after SIGKILL: %r" % (records,)
    for record in (exits[-1], snapshots[-1]):
        event = record["event"]
        assert "oom_kill_delta" in record, (
            "%s record does not carry oom_kill_delta: %r" % (event, sorted(record))
        )
        delta = record["oom_kill_delta"]
        assert delta is None or isinstance(delta, int), (
            "%s record's oom_kill_delta is neither an int nor None: %r" % (event, delta)
        )
        assert "oom_kill_delta_reason" in record, "%s record has no delta reason" % (event,)
        assert "samples_taken" in record, "%s record has no samples_taken" % (event,)
        assert record["samples_taken"] >= 1, (
            "%s record: the sampler took no sample at all (%r)" % (event, record["samples_taken"])
        )
        assert record["samples_taken"] == exits[-1]["samples_taken"], (
            "exit and snapshot disagree about samples_taken"
        )

    # The sampler must not outlive the run: it is a daemon thread named as below.
    assert not [t for t in threading.enumerate() if t.name == "tm-witness-sample"], (
        "a tm-witness-sample thread is still alive after the witness exited"
    )

    # The pre-existing SIGKILL verdict stays exactly what it was; this container's
    # counter does not move for an outside kill, so it must NOT read as an OOM kill.
    quick = _write_script(tmp_path, "quick.py", QUICK_SOURCE)
    proc2, _l2, _m2 = _start(tmp_path, ledger=ledger, target=quick)
    _finish(proc2)

    verdicts = _events(_records(ledger), "verdict")
    assert verdicts, "restart emitted no verdict record"
    assert verdicts[-1]["verdict"] == "hard_kill_no_signal", verdicts[-1]
    assert verdicts[-1]["verdict"] != "oom_kill", verdicts[-1]
    assert verdicts[-1]["prior_run_id"] == birth[0]["run_id"]
    if exits[-1]["oom_kill_delta"] is not None:
        assert exits[-1]["oom_kill_delta"] == 0, (
            "this container moved its cgroup oom_kill counter (%r) without an OOM"
            % (exits[-1]["oom_kill_delta"],)
        )

