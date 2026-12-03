"""L3: a worker body must be findable WITHOUT the reference that spawned it.

The bug these legs lock down was measured, not imagined: a live worker body
(host pid 347906) existed that no registry instance referenced and no sweep
looked for. A stop had been unable to kill it, the only object that knew its
pid was discarded, and the OS disagreed with the registry's "stopped".

So there are two halves here, and both are tested without spawning anything:

* the RECORD -- written at the spawn site, dropped only on a verified death;
* the REAPER -- which must identify a stale pid before it may signal it, and
  must refuse (keeping the record, logging a WARNING) when it cannot.

Every ``/proc`` read and the signal itself go through ``ProcTable``, replaced
here by a fake rooted in ``tmp_path``. No real process is created, killed or
waited for.
"""

from __future__ import annotations

import json
import logging
import os

import pytest

import tools.workspace.worker_bodies as body_module
import tools.workspace.worker_runtime_process as process_module
from tools.workspace.worker_bodies import (
    ProcTable,
    body_record_dir,
    list_body_records,
    reap_orphan_bodies,
    record_path,
    write_body_record,
)
from tools.workspace.worker_runtime import WorkerRuntimeHandle

CURRENT_BOOT = "boot-current"
STALE_BOOT = "boot-previous"
#: The boot id a leg writes when the MACHINE's own is not the subject. Nothing
#: reads it back: ``boot_id`` is evidence, never the ownership test (rule 1), so
#: a synthetic value proves exactly as much as the running kernel's would -- and
#: keeps the leg runnable where ``/proc/sys/kernel/random/boot_id`` does not
#: exist.
BOOT_UNDER_TEST = "boot-under-test"
PID = 4242
STARTTIME = 99112233
SPAWN_CMDLINE = b"python\x00-c\x00from multiprocessing.spawn import spawn_main\x00"


# ---------------------------------------------------------------------------
# The sweeper's scope, and the identity of OTHER server incarnations. A record
# written by a previous server is still in scope (same workspace) and must be
# reaped; a record of another workspace is in every identity sense a body we
# could kill, and must never be.
WORKSPACE = "ws-ours"
OTHER_WORKSPACE = "ws-foreign"
FOREIGN_SERVER_PID = 5001
FOREIGN_SERVER_STARTTIME = 7008009
OUR_STARTTIME = 8009001


# ---------------------------------------------------------------------------
# Seams: a fake /proc, a fake clock, and a kill that only records
# ---------------------------------------------------------------------------


class FakeProc(ProcTable):
    """``ProcTable`` rooted in ``tmp_path`` with a counted, never-real kill."""

    def __init__(self, root, *, clock=None):
        self.killed = []
        self.root = root
        self._now = clock if clock is not None else [0.0]

    def alive(self, pid):
        # The pid here is a fixture, not a real process: liveness is the fake
        # /proc entry, never ``os.kill``.
        return (self.root / str(pid) / "stat").exists()

    # time: monotonic advances on every read so a bounded wait always ends
    def monotonic(self):
        self._now[0] += 1.0
        return self._now[0]

    def sleep(self, seconds):
        return None

    def sigkill(self, pid):
        self.killed.append(pid)
        # A real SIGKILL makes the pid vanish; model that here so the
        # verification loop sees a death it can prove.
        self.remove(pid)

    # helpers for the fixtures below
    def add(self, pid, *, starttime=STARTTIME, cmdline=SPAWN_CMDLINE):
        directory = self.root / str(pid)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "cmdline").write_bytes(cmdline)
        # Fields 3..22 after the last ')': state, then 18 fillers, then
        # field 22 (starttime) -- index 19 of the remainder.
        fields = ["S"] + ["0"] * 18 + [str(starttime)]
        (directory / "stat").write_text(f"{pid} (python) " + " ".join(fields) + " ")

    def remove(self, pid):
        for name in ("cmdline", "stat"):
            path = self.root / str(pid) / name
            if path.exists():
                path.unlink()


@pytest.fixture
def record_dir(tmp_path, monkeypatch):
    """Point the durable-record directory at ``tmp_path`` for this test."""
    directory = tmp_path / "worker-bodies"
    monkeypatch.setenv(body_module.BODY_RECORD_DIR_ENV, str(directory))
    return directory


@pytest.fixture
def fake_proc(tmp_path):
    root = tmp_path / "proc"
    root.mkdir()
    return FakeProc(root)


def _stale_record(pid=PID, starttime=STARTTIME, boot=STALE_BOOT, **extra):
    payload = {
        "pid": pid,
        "boot_id": boot,
        "worker": "w",
        "starttime": starttime,
        "started_at": 1000.0,
        # Scope and ownership anchors. ``boot_id`` above is EVIDENCE only: the
        # reaper decides scope from ``workspace_id`` and ownership from the
        # writing server's identity, because a restart keeps the boot id.
        "workspace_id": WORKSPACE,
        "server_pid": FOREIGN_SERVER_PID,
        "server_starttime": FOREIGN_SERVER_STARTTIME,
    }
    payload.update(extra)
    return payload


def _write_raw(record_dir, payload):
    """Write a record VERBATIM, bypassing ``write_body_record``'s stamping."""
    record_dir.mkdir(parents=True, exist_ok=True)
    path = record_dir / f"{payload['pid']}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# T-a: written at spawn, dropped only after a VERIFIED death
# ---------------------------------------------------------------------------


def test_record_is_written_at_the_spawn_site(record_dir):
    """The spawn site persists pid, worker and session identity (T-a)."""
    spec = {
        "worker": "w",
        "instance": 1,
        "epoch": 7,
        "incarnation_id": "inc-1",
        "worker_kwargs": {"session_id": "s1", "workspace_id": "ws1",
                          "workspace_dir": "/tmp/wd"},
    }

    process_module._record_spawned_body(spec, PID)

    path = record_path(PID, record_dir)
    assert path.is_file(), "the body must be findable without its reference"
    record = json.loads(path.read_text())
    assert record["pid"] == PID
    assert record["worker"] == "w"
    assert record["session_id"] == "s1"
    assert record["workspace_id"] == "ws1"
    assert record["generation"] == 7
    assert record["incarnation_id"] == "inc-1"
    assert record["started_at"], "started_at is what a reader reasons about"
    assert "boot_id" in record and "starttime" in record


def test_record_is_removed_after_a_verified_death(record_dir):
    """``_reap_body`` deletes the record only once the body is verified gone."""
    write_body_record(_stale_record(boot=CURRENT_BOOT), directory=record_dir)
    assert record_path(PID, record_dir).exists()

    class _DeadBody:
        child_pid = PID

        def is_body_alive(self):
            return False  # verified dead: nothing to wait for

    class _Worker:
        _generation = 1
        worker_name = "w"
        _runtime_handle = None

    handle = WorkerRuntimeHandle(_Worker(), mode="process")
    handle._process_runtime = _DeadBody()

    assert handle._reap_body(handle._process_runtime) is True
    assert not record_path(PID, record_dir).exists(), (
        "a verified death must take its record with it, or the next boot "
        "chases a pid that is already gone"
    )


def test_record_survives_an_unverified_death(record_dir):
    """A body that outlived SIGKILL keeps its record: that is the whole point."""
    write_body_record(_stale_record(boot=CURRENT_BOOT), directory=record_dir)

    class _ImmortalBody:
        child_pid = PID

        def is_body_alive(self):
            return True

        def close(self, *, grace_ms=None):
            return None

    class _Worker:
        _generation = 1
        worker_name = "w"
        _runtime_handle = None

    handle = WorkerRuntimeHandle(_Worker(), mode="process")
    handle._process_runtime = _ImmortalBody()

    assert handle._reap_body(handle._process_runtime, verify_ms=0) is False
    assert record_path(PID, record_dir).exists()


# ---------------------------------------------------------------------------
# T-b: an identified orphan is killed and its record removed
# ---------------------------------------------------------------------------


def test_reaper_kills_an_identified_orphan_and_removes_its_record(
    record_dir, fake_proc
):
    fake_proc.add(PID)
    write_body_record(_stale_record(), directory=record_dir)

    summary = reap_orphan_bodies(
        directory=record_dir,
        workspace_id=WORKSPACE,
        proc=fake_proc,
        timeout_s=0.01,
        poll_s=0.0,
    )

    assert fake_proc.killed == [PID]
    assert summary["reaped"] == 1
    assert summary["refused"] == 0
    assert not record_path(PID, record_dir).exists()


# ---------------------------------------------------------------------------
# T-c: refusals -- never kill a pid we cannot positively identify
# ---------------------------------------------------------------------------


def test_reaper_refuses_when_cmdline_is_not_a_spawn(
    record_dir, fake_proc, caplog
):
    fake_proc.add(PID, cmdline=b"/usr/bin/python3\x00-m\x00http.server\x00")
    write_body_record(_stale_record(), directory=record_dir)

    with caplog.at_level(logging.WARNING, logger=body_module.__name__):
        summary = reap_orphan_bodies(
            directory=record_dir,
            workspace_id=WORKSPACE,
            proc=fake_proc,
            timeout_s=0.01,
            poll_s=0.0,
        )

    assert fake_proc.killed == [], "an unidentified pid must never be signalled"
    assert summary["refused"] == 1
    assert summary["reaped"] == 0
    assert record_path(PID, record_dir).exists(), "a refusal KEEPS the record"
    assert any("WORKER-BODY-ORPHAN-REFUSED" in m for m in caplog.messages)


def test_reaper_refuses_when_starttime_does_not_match(record_dir, fake_proc, caplog):
    fake_proc.add(PID, starttime=STARTTIME + 1)  # the pid has been reused
    write_body_record(_stale_record(), directory=record_dir)

    with caplog.at_level(logging.WARNING, logger=body_module.__name__):
        summary = reap_orphan_bodies(
            directory=record_dir,
            workspace_id=WORKSPACE,
            proc=fake_proc,
            timeout_s=0.01,
            poll_s=0.0,
        )

    assert fake_proc.killed == []
    assert summary["refused"] == 1
    assert record_path(PID, record_dir).exists()
    assert any("starttime mismatch" in m for m in caplog.messages)


def test_reaper_drops_the_record_when_the_pid_is_already_gone(
    record_dir, fake_proc
):
    """A verified DISAPPEARANCE is the one case needing no signal."""
    write_body_record(_stale_record(), directory=record_dir)

    summary = reap_orphan_bodies(
        directory=record_dir,
        workspace_id=WORKSPACE,
        proc=fake_proc,
        timeout_s=0.01,
        poll_s=0.0,
    )

    assert fake_proc.killed == []
    assert summary["disappeared"] == 1
    assert summary["reaped"] == 0
    assert not record_path(PID, record_dir).exists()


# ---------------------------------------------------------------------------
# T-d: this boot's records are ours and are left alone
# ---------------------------------------------------------------------------


def test_records_from_this_server_incarnation_are_not_touched(record_dir, fake_proc):
    """A record THIS server wrote is left alone: its owner may still exist."""
    fake_proc.add(PID)
    fake_proc.add(os.getpid(), starttime=OUR_STARTTIME)
    write_body_record(
        _stale_record(server_pid=os.getpid(), server_starttime=OUR_STARTTIME),
        directory=record_dir,
    )

    summary = reap_orphan_bodies(
        directory=record_dir,
        workspace_id=WORKSPACE,
        proc=fake_proc,
        timeout_s=0.01,
        poll_s=0.0,
    )

    assert fake_proc.killed == []
    assert summary["ours"] == 1
    assert summary["seen"] == 1
    assert record_path(PID, record_dir).exists()


# ---------------------------------------------------------------------------
# T-e: SAME machine boot, EARLIER server incarnation -- the regression
# ---------------------------------------------------------------------------


def test_reaper_reaps_a_body_leaked_by_an_earlier_server_in_the_same_boot(
    record_dir, fake_proc
):
    """A server restart does not change the boot id (rule 1).

    The record names the CURRENT machine boot and the body is alive and fully
    identifiable, so every fact a boot-equality test reads says "ours" -- and
    that is exactly the bug: the previous server's leaked body would be
    protected until the next reboot, which already killed it.
    """
    fake_proc.add(PID)
    write_body_record(_stale_record(boot=BOOT_UNDER_TEST), directory=record_dir)
    # server_pid stays FOREIGN: this record was written by an EARLIER server.

    summary = reap_orphan_bodies(
        directory=record_dir,
        workspace_id=WORKSPACE,
        proc=fake_proc,
        timeout_s=0.01,
        poll_s=0.0,
    )

    assert summary["ours"] == 0, "the boot id may not make a dead server's body ours"
    assert fake_proc.killed == [PID], "an earlier incarnation's body must be reaped"
    assert summary["reaped"] == 1
    assert not record_path(PID, record_dir).exists()


# ---------------------------------------------------------------------------
# T-f: another WORKSPACE's live body is never signalled, never removed
# ---------------------------------------------------------------------------


def test_reaper_refuses_a_record_from_another_workspace(
    record_dir, fake_proc, caplog
):
    """Identity cannot decide scope: a foreign body passes all of it."""
    fake_proc.add(PID)
    write_body_record(
        _stale_record(workspace_id=OTHER_WORKSPACE), directory=record_dir
    )

    record = body_module.load_body_records(directory=record_dir)[0]
    assert body_module.identify_body(record, proc=fake_proc) == (True, "identified"), (
        "the premise of this leg: the foreign body is fully identifiable"
    )

    with caplog.at_level(logging.WARNING, logger=body_module.__name__):
        summary = reap_orphan_bodies(
            directory=record_dir,
            workspace_id=WORKSPACE,
            proc=fake_proc,
            timeout_s=0.01,
            poll_s=0.0,
        )

    assert fake_proc.killed == [], "another workspace's body is not ours to signal"
    assert summary["refused"] == 1
    assert summary["reaped"] == 0
    assert summary["ours"] == 0
    assert record_path(PID, record_dir).exists(), "a refusal KEEPS the record"
    assert any("another workspace" in m for m in caplog.messages)


# ---------------------------------------------------------------------------
# T-g: a record with no server identity cannot be proved ours
# ---------------------------------------------------------------------------


def test_reaper_refuses_a_record_without_server_identity(record_dir, fake_proc):
    payload = _stale_record()
    payload.pop("server_pid")
    payload.pop("server_starttime")
    _write_raw(record_dir, payload)
    fake_proc.add(PID)

    summary = reap_orphan_bodies(
        directory=record_dir,
        workspace_id=WORKSPACE,
        proc=fake_proc,
        timeout_s=0.01,
        poll_s=0.0,
    )

    assert fake_proc.killed == []
    assert summary["refused"] == 1
    assert summary["reaped"] == 0
    assert record_path(PID, record_dir).exists()


# ---------------------------------------------------------------------------
# T-h: a REUSED server pid is not this incarnation
# ---------------------------------------------------------------------------


def test_a_reused_server_pid_is_not_ours(record_dir, fake_proc):
    """Same pid, different starttime: the old incarnation is gone."""
    fake_proc.add(PID)
    fake_proc.add(os.getpid(), starttime=OUR_STARTTIME)
    write_body_record(
        _stale_record(server_pid=os.getpid(), server_starttime=OUR_STARTTIME + 1),
        directory=record_dir,
    )

    summary = reap_orphan_bodies(
        directory=record_dir,
        workspace_id=WORKSPACE,
        proc=fake_proc,
        timeout_s=0.01,
        poll_s=0.0,
    )

    assert summary["ours"] == 0
    assert fake_proc.killed == [PID]
    assert summary["reaped"] == 1
    assert not record_path(PID, record_dir).exists()


# ---------------------------------------------------------------------------
# T-i: a platform with NO process table -- the macOS shape, SIMULATED
#
# SIMULATION, not a macOS run: ``ProcTable.root`` is pointed at a directory with
# no ``<pid>/stat`` beneath it, which is exactly what every read looks like where
# there is no procfs. These legs assert what the CODE must answer when a read it
# cannot answer comes back -- never that anything about Darwin was observed.
# ---------------------------------------------------------------------------


def _blinded_proc(tmp_path):
    """``(ProcTable, killed)`` for a table that cannot see any process.

    The pid used with it is always ``os.getpid()``: :meth:`ProcTable.alive` then
    uses ``os.kill`` and answers ``True`` honestly, so nothing about liveness is
    faked and only the state reads are blinded.
    """
    killed = []
    proc = ProcTable(tmp_path / "no-procfs-on-this-platform", sigkill=killed.append)
    return proc, killed


def test_a_blinded_table_answers_none_never_zero(tmp_path):
    """An unreadable state is ``None``, never ``0``.

    ``0`` is the dangerous answer: it compares EQUAL to a record written on the
    same platform, so an identity check built on it would answer "identified"
    for a pid nobody looked at -- and then kill it.
    """
    proc, _killed = _blinded_proc(tmp_path)

    assert proc.starttime(os.getpid()) is None
    assert proc.cmdline(os.getpid()) is None
    assert body_module.procfs_available(proc=proc) is False, (
        "a table that cannot report OUR OWN starttime cannot report anyone's"
    )


def test_a_blinded_record_carries_no_starttime_and_its_origin_is_unknown(
    record_dir, tmp_path
):
    """The writer of a blinded record is UNKNOWN, not OTHER.

    "The writer is gone" is a measurement; "neither starttime could be read" is
    not, and substituting the first for the second is how an unanswerable read
    becomes a kill.
    """
    proc, _killed = _blinded_proc(tmp_path)
    path = write_body_record(
        {
            "pid": os.getpid(),
            "worker": "w",
            "boot_id": CURRENT_BOOT,
            "workspace_id": WORKSPACE,
        },
        directory=record_dir,
        proc=proc,
    )
    record = json.loads(path.read_text(encoding="utf-8"))

    assert record["starttime"] is None
    assert record["server_starttime"] is None
    origin, reason = body_module.record_origin(record, proc=proc)
    assert origin == body_module.UNKNOWN_ORIGIN
    assert reason


def test_a_blinded_reaper_refuses_a_previous_servers_body(
    record_dir, tmp_path, caplog
):
    """A record of a previous incarnation survives a sweep that cannot identify.

    Ownership is answerable here (the writer is provably another incarnation) and
    liveness is answerable (the pid is this very process, via ``os.kill``). The
    identity check is what cannot be answered -- so it must refuse, not kill.
    """
    proc, killed = _blinded_proc(tmp_path)
    _write_raw(record_dir, _stale_record(pid=os.getpid(), boot=CURRENT_BOOT))

    with caplog.at_level(logging.WARNING, logger=body_module.__name__):
        summary = reap_orphan_bodies(
            directory=record_dir,
            workspace_id=WORKSPACE,
            proc=proc,
            timeout_s=0.01,
            poll_s=0.0,
        )

    assert summary["identity_supported"] is False
    assert killed == [], "an unidentifiable pid is never signalled"
    assert summary["reaped"] == 0
    assert summary["refused"] == 1
    assert record_path(os.getpid(), record_dir).exists(), "a refusal KEEPS the record"
    assert any("WORKER-BODY-ORPHAN-REFUSED" in message for message in caplog.messages)


def test_a_blinded_reaper_refuses_its_own_record_as_unknown_origin(
    record_dir, tmp_path, caplog
):
    """A server that cannot read starttimes cannot prove its own records either.

    The record IS this server's (``server_pid`` is this pid), yet ownership stays
    unprovable without the starttime, so the sweep must say so once and keep the
    record instead of reporting a clean, empty sweep.
    """
    proc, killed = _blinded_proc(tmp_path)
    write_body_record(
        {
            "pid": os.getpid(),
            "worker": "w",
            "boot_id": CURRENT_BOOT,
            "workspace_id": WORKSPACE,
        },
        directory=record_dir,
        proc=proc,
    )

    with caplog.at_level(logging.INFO, logger=body_module.__name__):
        summary = reap_orphan_bodies(
            directory=record_dir,
            workspace_id=WORKSPACE,
            proc=proc,
            timeout_s=0.01,
            poll_s=0.0,
        )

    assert summary["identity_supported"] is False
    assert summary["identity_unsupported_reason"]
    assert killed == []
    assert summary["reaped"] == 0
    assert summary["refused"] == 1
    assert record_path(os.getpid(), record_dir).exists()
    assert any("WORKER-BODY-ORPHAN-UNKNOWN-ORIGIN" in m for m in caplog.messages)
    assert any("WORKER-BODY-REAPER-INERT" in m for m in caplog.messages), (
        "an inert sweep on such a platform must say so, or an empty result reads "
        "as a clean one"
    )


# ---------------------------------------------------------------------------
# Part 3: the read-only view a later CheckSystem surface can use
# ---------------------------------------------------------------------------


def test_list_body_records_reports_identity_without_touching_anything(record_dir, fake_proc):
    fake_proc.add(PID)
    write_body_record(_stale_record(), directory=record_dir)

    entries = list_body_records(
        directory=record_dir, workspace_id=WORKSPACE, proc=fake_proc
    )

    assert len(entries) == 1
    entry = entries[0]
    assert entry["pid"] == PID
    assert entry["worker"] == "w"
    assert entry["boot_id"] == STALE_BOOT
    assert entry["started_at"] == 1000.0
    assert entry["alive"] is True
    assert entry["identity_ok"] is True
    assert entry["ours"] is False
    assert record_path(PID, record_dir).exists(), "a read must not reap"


def test_body_record_dir_honours_the_env_override(record_dir):
    assert body_record_dir() == record_dir
