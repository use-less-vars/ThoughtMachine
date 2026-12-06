"""L4: the durable worker-BODY record is visible from CheckSystem.

L3 made the record the only object that still names a body once the reference
that spawned it is gone. This is its read-only window, so the legs here are
about what the window may and may not say:

(a) the documented fields are actually reported;
(b) another workspace's record is COUNTED and never described -- no pid, no
    worker, no path -- exactly as the reaper refuses to signal it;
(c) a record nobody can read is REPORTED (path + error), not swallowed: it is
    still evidence that a body was spawned;
(d) the answer is the directory AT QUERY TIME -- no import-time snapshot, no
    cached first answer, which is how a leaked body stays invisible;
(e) "bodies_without_instance" names only a body that is ALIVE and still
    identifiable and has no live registry instance, and a registry that cannot
    be consulted answers ``None``, never ``[]``.

No process is created, signalled or waited for. The globals are patched on the
LIVE module object (imported by name at call time), because other suites purge
and replace ``tools.workspace.check_system`` in ``sys.modules`` and a
collection-time import can point at a stale module whose globals a
string-based patch no longer reaches.
"""

from __future__ import annotations

import errno
import importlib
import json
import os
import sys
import threading
from types import ModuleType, SimpleNamespace

import pytest

WS = "ws-l4-test"
OTHER_WS = "ws-other"
#: A legal pid (``pid_max`` is 4194304 on a stock Linux box), which is the whole
#: point: what makes it DEAD in these legs is the kernel answer pinned for it,
#: never the luck of a runner not happening to own that number.
DEAD_PID = 4242
FOREIGN_PID = 5001

DOCUMENTED_FIELDS = (
    "pid",
    "worker",
    "instance",
    "generation",
    "started_at",
    "alive",
    "ours",
    "origin",
    "identity_ok",
    "reason",
    "path",
)


def _cs():
    """The LIVE ``check_system`` module (see the module docstring)."""
    return importlib.import_module("tools.workspace.check_system")


@pytest.fixture
def record_dir(tmp_path, monkeypatch):
    """Point the durable-record directory at ``tmp_path``."""
    bodies = importlib.import_module("tools.workspace.worker_bodies")
    directory = tmp_path / "worker-bodies"
    monkeypatch.setenv(bodies.BODY_RECORD_DIR_ENV, str(directory))
    return directory


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """A workspace root under ``tmp_path``: no real vault, no real workers.json."""
    root = tmp_path / "ws"
    root.mkdir()
    monkeypatch.setattr(_cs(), "_workspace_dir", lambda ws_id: root)
    return root


@pytest.fixture
def registry(monkeypatch):
    """A live, EMPTY worker registry -- "no instance exists" as a measured fact."""
    cs = _cs()
    monkeypatch.setattr(cs, "_worker_registry", {})
    monkeypatch.setattr(cs, "_registry_lock", threading.Lock())
    monkeypatch.setattr(cs, "WORKER_REGISTRY_AVAILABLE", True)
    return cs


def _tool(**kwargs):
    return _cs().CheckSystem(query="worker_bodies", workspace_id=WS, **kwargs)


def _record(**over):
    payload = {
        "pid": DEAD_PID,
        "worker": "w",
        "instance": 1,
        "generation": 3,
        "epoch": 3,
        "boot_id": "b",
        "started_at": 1000.0,
        "starttime": 9911,
        "workspace_id": WS,
        "server_pid": 999,
        "server_starttime": 777,
        "session_id": "s1",
    }
    payload.update(over)
    return payload


def _write(record_dir, payload, name=None):
    record_dir.mkdir(parents=True, exist_ok=True)
    path = record_dir / f"{name or payload['pid']}.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _kernel_raises(monkeypatch, pid, exc):
    """Make the KERNEL's liveness answer for *pid* be *exc* -- and only that pid.

    ``ProcTable.alive`` asks ``os.kill(pid, 0)`` and then decides what the answer
    MEANS (``ProcessLookupError`` -> dead, ``PermissionError`` -> alive, any
    other refusal -> alive). This pins the syscall -- the instrument -- for one
    pid and lets every other pid reach the real kernel, so the branch logic under
    test is still the product's own. Faking ``ProcTable.alive`` itself would
    make these legs assert against their own fake.

    ``worker_bodies`` reaches the syscall as ``os.kill`` through its own
    ``import os``, i.e. this very module object.
    """
    real_kill = os.kill
    target = int(pid)

    def kill(probed_pid, sig):
        if int(probed_pid) == target:
            raise exc
        return real_kill(probed_pid, sig)

    monkeypatch.setattr(os, "kill", kill)


def _kernel_says_dead(monkeypatch, pid):
    """No such process for *pid*: the one answer ``alive`` may read as False."""
    _kernel_raises(monkeypatch, pid, ProcessLookupError(errno.ESRCH, "No such process"))


# ---------------------------------------------------------------------------
# (a) The documented fields
# ---------------------------------------------------------------------------


def test_query_reports_the_documented_fields(
    record_dir, workspace, registry, monkeypatch
):
    # DEAD because the kernel's answer for this pid is pinned below, not because
    # 4242 happens to be unused on the machine running this test.
    _kernel_says_dead(monkeypatch, DEAD_PID)
    path = _write(record_dir, _record())

    result = _tool()._query_worker_bodies(WS)

    assert result["count"] == 1
    body = result["bodies"][0]
    for field in DOCUMENTED_FIELDS:
        assert field in body, f"{field} is advertised and must be reported"
    assert body["pid"] == DEAD_PID
    assert body["worker"] == "w"
    assert body["instance"] == 1
    assert body["generation"] == 3
    assert body["path"] == str(path)
    # The kernel answers "no such process" for this pid and no body was ever
    # spawned, so the report may not claim either.
    assert body["alive"] is False
    assert body["identity_ok"] is False
    assert result["foreign_count"] == 0
    assert result["unreadable_count"] == 0
    assert result["record_dir"] == str(record_dir)


def test_generation_falls_back_to_epoch_for_older_records(record_dir, workspace, registry):
    """``generation`` is the same counter as ``epoch``: an old record answers."""
    payload = _record()
    payload.pop("generation")
    _write(record_dir, payload)

    body = _tool()._query_worker_bodies(WS)["bodies"][0]

    assert body["generation"] == 3


# ---------------------------------------------------------------------------
# (a2) A live pid is not a live body: liveness is a kernel answer, identity is
#      the product's own measurement, and only the two together name a body
# ---------------------------------------------------------------------------


def test_a_reused_pid_is_live_but_refuted_by_identity(record_dir, workspace, registry):
    """A RECYCLED pid reads alive, and the body is still refuted.

    ``os.getpid()`` is this interpreter, so the pid is live by construction and
    nothing here depends on what the machine happens to be running. The record
    claims that pid as a spawned body; the report must say the pid EXISTS
    (``alive``) while identity fails (no spawn marker in the cmdline, starttime
    not the recorded one) -- and the named-leak gate, which conjoins the two,
    must not list it. That is the doctrine in test form: pid reuse is refuted by
    identity, never by liveness.
    """
    live_pid = os.getpid()
    _write(record_dir, _record(pid=live_pid))

    result = _tool()._query_worker_bodies(WS)

    assert result["count"] == 1
    body = result["bodies"][0]
    assert body["pid"] == live_pid
    assert body["alive"] is True, "this process IS that pid: the kernel says alive"
    assert body["identity_ok"] is False, (
        "a recycled pid is not the body the record names: its cmdline carries no "
        "spawn marker and its starttime is not the recorded one"
    )
    if result["identity_supported"]:
        assert result["bodies_without_instance"] == [], (
            "a reused pid is a stale record, not a leak: the gate needs identity_ok "
            "as well as alive, so it may not name this body"
        )
    else:
        # No process table to read: the field is unknowable (None), never [].
        assert result["bodies_without_instance"] is None


@pytest.mark.parametrize(
    "exc, why",
    [
        (PermissionError(errno.EPERM, "Operation not permitted"),
         "exists, just not ours to signal"),
        (OSError(errno.EIO, "Input/output error"), "the probe could not answer"),
    ],
    ids=["permission-denied", "bare-oserror"],
)
def test_an_unanswerable_probe_answers_alive_never_dead(
    record_dir, workspace, registry, monkeypatch, exc, why
):
    """The documented fail-safe: doubt is not death.

    ``alive`` is read by the reaper as "verified gone" when it is False, so a
    probe that cannot answer must answer True and leave the refusal to the
    identity check. Both non-``ProcessLookupError`` refusals are pinned here, so
    True-on-unanswerable is a contract rather than an accident.
    """
    _write(record_dir, _record())
    _kernel_raises(monkeypatch, DEAD_PID, exc)

    result = _tool()._query_worker_bodies(WS)

    body = result["bodies"][0]
    assert body["alive"] is True, (
        f"os.kill raised {type(exc).__name__} ({why}): an answer that is not "
        "'no such process' may never be reported as dead"
    )
    assert result["alive_count"] == 1


# ---------------------------------------------------------------------------
# (b) Another workspace's record: counted, never described
# ---------------------------------------------------------------------------


def test_a_foreign_workspace_record_is_counted_and_never_described(
    record_dir, workspace, registry, monkeypatch
):
    path = _write(record_dir, _record(pid=FOREIGN_PID, worker="w-foreign", workspace_id=OTHER_WS))
    monkeypatch.setattr(_cs().CheckSystem, "_load_allowlist_from_vault", lambda self: None)

    raw = _tool().execute()
    payload = json.loads(raw)

    assert payload["count"] == 0
    assert payload["bodies"] == []
    assert payload["foreign_count"] == 1
    # Not described: neither the pid, nor the worker name, nor the path, nor the
    # workspace it belongs to reaches the caller.
    assert str(FOREIGN_PID) not in raw
    assert "w-foreign" not in raw
    assert str(path) not in raw
    assert OTHER_WS not in raw


# ---------------------------------------------------------------------------
# (c) An unreadable record is evidence, not noise
# ---------------------------------------------------------------------------


def test_an_unreadable_record_is_reported_not_swallowed(record_dir, workspace, registry):
    _write(record_dir, _record())
    bad = record_dir / "bad.json"
    bad.write_text("{not json", encoding="utf-8")

    result = _tool()._query_worker_bodies(WS)

    assert result["count"] == 1
    assert result["unreadable_count"] == 1
    unreadable = result["unreadable"][0]
    assert unreadable["error"]
    assert "bad.json" in unreadable["path"]


# ---------------------------------------------------------------------------
# (d) Read at call time, not at import time
# ---------------------------------------------------------------------------


def test_the_answer_is_the_directory_at_query_time(record_dir, workspace, registry):
    tool = _tool()

    assert tool._query_worker_bodies(WS)["count"] == 0

    path = _write(record_dir, _record())
    assert tool._query_worker_bodies(WS)["count"] == 1

    path.unlink()
    assert tool._query_worker_bodies(WS)["count"] == 0


# ---------------------------------------------------------------------------
# (e) An instance is a LIVE row, and "unknowable" is not "none"
# ---------------------------------------------------------------------------


class _Dead:
    """A registry row that outlived a stop that failed to unregister."""

    def is_alive(self):
        return False


def _crafted(pid, worker, *, alive=True, identity_ok=True):
    return {
        "pid": pid,
        "worker": worker,
        "instance": 1,
        "generation": 1,
        "started_at": 1.0,
        "alive": alive,
        "identity_ok": identity_ok,
        "in_scope": True,
        "error": None,
        "ours": True,
        "origin": "ours",
        "reason": "identified",
        "path": f"/x/{pid}.json",
    }


def _patch_records(monkeypatch, entries):
    """Inject crafted records AND the capability those legs assume.

    A leg that injects records is stating what the machine can see, so it must
    state the identity capability too: ``_query_worker_bodies`` asks the module
    whether starttimes are readable, and leaving that real would make the leg's
    verdict depend on the host platform.
    """
    bodies = importlib.import_module("tools.workspace.worker_bodies")
    monkeypatch.setattr(
        bodies, "list_body_records", lambda *, directory=None, workspace_id=None: entries
    )
    monkeypatch.setattr(bodies, "procfs_available", lambda *args, **kwargs: True)
    return bodies


def test_bodies_without_instance_flags_only_unreferenced_live_bodies(
    record_dir, workspace, registry, monkeypatch
):
    cs = registry
    _patch_records(monkeypatch, [_crafted(11, "alpha"), _crafted(12, "beta")])
    # A duck-typed stand-in with no ``is_alive`` reads LIVE through
    # ``worker_is_live``; no further fake is needed to mean "in the registry".
    monkeypatch.setattr(cs, "_worker_registry", {("s", "alpha", 1): SimpleNamespace()})

    result = _tool()._query_worker_bodies(WS)

    assert [b["worker"] for b in result["bodies_without_instance"]] == ["beta"]
    assert result["bodies_without_instance"][0]["pid"] == 12
    # workers.json does not exist here: no definition is claimed either.
    assert result["definitions_without_instance"] == []

    # A row that lingers with a dead body is NOT an instance, so beta is still
    # named; a live one silences it.
    monkeypatch.setattr(cs, "_worker_registry", {("s", "beta", 1): _Dead()})
    result = _tool()._query_worker_bodies(WS)
    assert [b["worker"] for b in result["bodies_without_instance"]] == ["alpha", "beta"]

    monkeypatch.setattr(
        cs,
        "_worker_registry",
        {("s", "alpha", 1): SimpleNamespace(), ("s", "beta", 1): SimpleNamespace()},
    )
    result = _tool()._query_worker_bodies(WS)
    assert result["bodies_without_instance"] == []


def test_a_dead_or_unidentified_body_is_not_called_an_orphan(
    record_dir, workspace, registry, monkeypatch
):
    """A record lingers after a clean stop: a dead pid must not be named a leak."""
    _patch_records(
        monkeypatch,
        [
            _crafted(11, "alpha", alive=False),
            _crafted(12, "beta", identity_ok=False),
            _crafted(13, "gamma"),
        ],
    )

    result = _tool()._query_worker_bodies(WS)

    assert [b["worker"] for b in result["bodies_without_instance"]] == ["gamma"]
    # All three are still REPORTED: filtering the leak report must not hide them.
    assert result["count"] == 3


def test_missing_registry_reports_none_not_empty(record_dir, workspace, registry, monkeypatch):
    cs = registry
    _write(record_dir, _record())
    monkeypatch.setattr(cs, "WORKER_REGISTRY_AVAILABLE", False)
    monkeypatch.setattr(cs, "_worker_registry", None)

    result = _tool()._query_worker_bodies(WS)

    assert result["count"] == 1
    assert result["registry_available"] is False
    # ``[]`` would read as "no instance exists", which is a claim about the
    # machine; an unknowable registry knows nothing.
    assert result["definitions_without_instance"] is None
    assert result["bodies_without_instance"] is None


def test_an_unusable_liveness_predicate_reports_unknown_not_empty(
    record_dir, workspace, registry, monkeypatch
):
    """A predicate that cannot be resolved makes liveness UNKNOWN, not "all alive".

    Appending every registry row would suppress ``bodies_without_instance`` --
    the exact orphan the field exists to name -- while still claiming the
    registry was available. Unknowable must read as unknowable.
    """
    cs = registry
    _patch_records(monkeypatch, [_crafted(11, "alpha")])
    monkeypatch.setattr(cs, "_worker_registry", {("s", "alpha", 1): SimpleNamespace()})
    # A worker_runtime that does not export the predicate at all.
    monkeypatch.setitem(
        sys.modules,
        "tools.workspace.worker_runtime",
        ModuleType("tools.workspace.worker_runtime"),
    )

    tool = _tool()

    assert tool._live_worker_instance_names() is None
    result = tool._query_worker_bodies(WS)
    assert result["registry_available"] is False
    assert result["bodies_without_instance"] is None
    assert result["definitions_without_instance"] is None
    # The body itself is still reported: only the derived verdict is withheld.
    assert result["count"] == 1


def test_an_unmeasurable_identity_reports_unknown_not_empty(
    record_dir, workspace, registry, monkeypatch
):
    """Where starttimes cannot be read, "no body is unaccounted for" is unmeasurable.

    The no-procfs shape, injected at the seam: the records are still REPORTED,
    the registry is still consultable, and only the identity half is unknown -- so
    ``bodies_without_instance`` is ``None``, never ``[]``.
    """
    bodies = _patch_records(monkeypatch, [_crafted(11, "alpha")])
    monkeypatch.setattr(bodies, "procfs_available", lambda *args, **kwargs: False)

    result = _tool()._query_worker_bodies(WS)

    assert result["identity_supported"] is False
    assert result["identity_unsupported_reason"]
    assert result["bodies_without_instance"] is None, (
        "``[]`` would claim every live body is accounted for, which was not seen"
    )
    assert result["registry_available"] is True, (
        "the registry WAS consultable: only the identity half is unknowable"
    )
    assert result["count"] == 1


def test_the_payload_states_the_matching_rule(record_dir, workspace, registry):
    """A name-level match errs towards FINDING an instance: say so, in the payload."""
    result = _tool()._query_worker_bodies(WS)

    assert "instance_match" in result
    assert "NAME" in result["instance_match"]
