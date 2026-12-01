"""Tests for infra.container_manager.sweep_exited_workspace_containers.

The idle TTL is now keyed off each container's LIFECYCLE CLASS
(``max_age_s_by_class``); a bare ``max_age_s`` is only a fallback for
classes missing from the map.  These Phase-3 cases all express a SINGLE
uniform TTL, so ``_run`` names every lifecycle class with that value.

Covers the 9 Phase-3 sweep cases:
  1. exited + old           -> removed (TTL branch)
  2. exited + too young     -> kept
  3. running                -> kept
  4. resource-labelled      -> kept (never touched)
  5. registered ws          -> removed by TTL branch, NOT by orphan branch
  6. unregistered + exited + old -> removed (orphan branch)
  7. empty registry         -> nothing wiped (conservative NO-OP)
  8. daemon error           -> soft-fail, nothing raised
  9. dry_run                -> counts would-be removals, leaves in place
"""
import re
import time
from datetime import datetime, timedelta, timezone
from unittest import mock

from infra import container_manager
from thoughtmachine.container_record import (
    LIFECYCLE_CLASSES,
    RECORD_LABEL_KEY,
    RecordNotFound,
)

WORKSPACE_LABEL = "thoughtmachine.workspace_id"
RESOURCE_LABEL = "thoughtmachine.resource"


def _iso(seconds_ago=0):
    dt = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
    return dt.isoformat().replace("+00:00", "Z")


class FakeContainer:
    def __init__(self, name, status="exited", labels=None, finished_at=None,
                 remove_error=None):
        self.name = name
        self.id = name
        self.status = status
        self.labels = dict(labels or {})
        self.attrs = {"State": {"FinishedAt": finished_at or _iso(0)}}
        self.remove_calls = []
        self.remove_error = remove_error

    def remove(self, force=False):
        self.remove_calls.append({"force": force})
        if self.remove_error is not None:
            raise self.remove_error


class FakeContainers:
    def __init__(self, containers=None, list_error=None):
        self.containers = list(containers or [])
        self.list_error = list_error

    def list(self, all=False, filters=None):
        if self.list_error is not None:
            raise self.list_error
        return list(self.containers)


class FakeClient:
    def __init__(self, containers=None, list_error=None):
        self.containers = FakeContainers(containers, list_error=list_error)


def _run(containers, registered_workspace_ids=None, max_age_s=3600,
         dry_run=False, list_error=None, max_age_s_by_class=None):
    # The sweep now keys its idle TTL off each container's LIFECYCLE CLASS; a
    # bare ``max_age_s`` is only a fallback for classes absent from the map.
    # Every case here expresses a SINGLE uniform TTL, so name EVERY class with
    # that value (the original intent) -- otherwise the per-class defaults
    # (persistent/resource/service 86400) would keep the 7200 s 'old' fakes the
    # tests expect to be removed.
    if max_age_s_by_class is None:
        max_age_s_by_class = {cls: max_age_s for cls in LIFECYCLE_CLASSES}
    client = FakeClient(containers, list_error=list_error)
    with mock.patch("docker.from_env", return_value=client) as from_env:
        result = container_manager.sweep_exited_workspace_containers(
            registered_workspace_ids=registered_workspace_ids,
            max_age_s=max_age_s,
            dry_run=dry_run,
            max_age_s_by_class=max_age_s_by_class,
        )
    return result, client, from_env


def _ws_container(name, wid, **kw):
    labels = {WORKSPACE_LABEL: wid}
    labels.update(kw.pop("extra_labels", {}))
    return FakeContainer(name, labels=labels, **kw)


# 1. exited + old -> removed (TTL branch)
def test_exited_old_removed():
    c = _ws_container("c1", "ws1", finished_at=_iso(7200))
    result, client, _ = _run([c], registered_workspace_ids=["ws1"], max_age_s=3600)
    assert result["removed"] == 1
    assert result["removed_registered"] == 1
    assert result["removed_orphan"] == 0
    assert result["removed_containers"] == ["c1"]
    assert c.remove_calls == [{"force": True}]


# 2. exited + too young -> kept
def test_exited_too_young_kept():
    c = _ws_container("c1", "ws1", finished_at=_iso(600))
    result, client, _ = _run([c], registered_workspace_ids=["ws1"], max_age_s=3600)
    assert result["removed"] == 0
    assert result["skipped"] == 1
    assert c.remove_calls == []
    assert "too young" in result["detail"]


# 3. running -> kept
def test_running_kept():
    c = _ws_container("c1", "ws1", status="running", finished_at=_iso(7200))
    result, client, _ = _run([c], registered_workspace_ids=["ws1"], max_age_s=3600)
    assert result["removed"] == 0
    assert result["skipped"] == 1
    assert c.remove_calls == []


# 4. resource-labelled -> kept even when exited + old
def test_resource_labeled_kept():
    c = FakeContainer("res1", status="exited", finished_at=_iso(7200),
                      labels={WORKSPACE_LABEL: "ws1", RESOURCE_LABEL: "git"})
    result, client, _ = _run([c], registered_workspace_ids=["ws1"], max_age_s=3600)
    assert result["removed"] == 0
    assert result["skipped"] == 1
    assert c.remove_calls == []


# 5. registered ws -> TTL branch only, NOT the orphan branch
def test_registered_ws_not_removed_by_orphan_branch():
    c = _ws_container("c1", "ws1", finished_at=_iso(7200))
    result, client, _ = _run([c], registered_workspace_ids=["ws1"], max_age_s=3600)
    assert result["removed"] == 1
    assert result["removed_registered"] == 1
    assert result["removed_orphan"] == 0  # orphan branch must not claim it


# 6. unregistered + exited + old -> removed (orphan branch)
def test_unregistered_exited_old_removed():
    c = _ws_container("orphan1", "ws2", finished_at=_iso(7200))
    result, client, _ = _run([c], registered_workspace_ids=["ws1"], max_age_s=3600)
    assert result["removed"] == 1
    assert result["removed_orphan"] == 1
    assert result["removed_registered"] == 0
    assert result["removed_containers"] == ["orphan1"]
    assert c.remove_calls == [{"force": True}]


# 7. empty registry -> conservative NO-OP (docker never touched)
def test_empty_registry_nothing_wiped():
    c = _ws_container("c1", "ws1", finished_at=_iso(7200))
    result, client, from_env = _run([c], registered_workspace_ids=[], max_age_s=3600)
    assert result["removed"] == 0
    assert result["skipped"] == 0
    assert result["removed_containers"] == []
    assert "registry empty" in result["detail"]
    assert from_env.call_count == 0  # docker daemon never contacted


# 8. daemon error -> soft-fail, never raises
def test_daemon_error_soft_fail():
    result, client, _ = _run([], registered_workspace_ids=["ws1"],
                             max_age_s=3600,
                             list_error=RuntimeError("daemon down"))
    assert result["removed"] == 0
    assert result["skipped"] == 0
    assert "docker unavailable" in result["detail"]


# 9. dry_run -> counts would-be removals, leaves containers in place
def test_dry_run_leaves_in_place():
    c1 = _ws_container("c1", "ws1", finished_at=_iso(7200))
    c2 = _ws_container("orphan1", "ws2", finished_at=_iso(7200))
    result, client, _ = _run([c1, c2], registered_workspace_ids=["ws1"],
                             max_age_s=3600, dry_run=True)
    assert result["removed"] == 2
    assert result["removed_registered"] == 1
    assert result["removed_orphan"] == 1
    assert result["dry_run"] is True
    assert result["removed_containers"] == ["c1", "orphan1"]
    assert c1.remove_calls == [] and c2.remove_calls == []


# extra: registered_workspace_ids=None -> TTL-only sweep (all treated as
# registered; orphan classification disabled)
def test_none_registry_ttl_only_sweep():
    c = _ws_container("c1", "ws1", finished_at=_iso(7200))
    result, client, _ = _run([c], registered_workspace_ids=None, max_age_s=3600)
    assert result["removed"] == 1
    assert result["removed_registered"] == 1
    assert result["removed_orphan"] == 0
    assert c.remove_calls == [{"force": True}]


# extra: remove() failure is swallowed and counted as skipped
def test_remove_failure_soft_fail():
    c = _ws_container("c1", "ws1", finished_at=_iso(7200),
                      remove_error=RuntimeError("boom"))
    result, client, _ = _run([c], registered_workspace_ids=["ws1"], max_age_s=3600)
    assert result["removed"] == 0
    assert result["skipped"] == 1
    assert "remove failed" in result["detail"]


# ── Death receipt (dispatch-022): never remove an unrecorded corpse ──────────
# The sweep used ``FinishedAt`` and DISCARDED ``ExitCode``/``OOMKilled`` just
# before ``remove(force=True)``, so the cause of death vanished with the corpse.
# The receipt is now appended to the container's RECORD *before* the destroy,
# and a receipt that cannot be written REFUSES the destroy.


def _receipt_harness(monkeypatch, *, raise_exc=None):
    """Record every receipt append AND every remove in ONE observed order.

    The receipt sink (``container_manager.append_event``) is faked: these cases
    pin the SWEEP's ordering/refusal contract, not record storage (that is
    covered by ``tests/test_container_record_storage.py``).
    """
    order = []

    def _fake_append(workspace_id, record_id, event_type, actor, **payload):
        if raise_exc is not None:
            raise raise_exc
        order.append(("receipt", workspace_id, record_id, event_type, actor,
                      payload))

    monkeypatch.setattr(container_manager, "append_event", _fake_append)
    # No record exists on disk for these fakes; the class lookup must never
    # reach the real vault.
    monkeypatch.setattr(container_manager, "find_by_docker_label",
                        lambda record_id, vault_root=None: None)
    return order


def _receipt_container(name, wid, record_id, *, exit_code=137,
                       oom_killed=False, finished_at=None, order=None):
    c = _ws_container(name, wid, extra_labels={RECORD_LABEL_KEY: record_id},
                      finished_at=finished_at or _iso(7200))
    c.attrs["State"]["ExitCode"] = exit_code
    c.attrs["State"]["OOMKilled"] = oom_killed
    _remove = c.remove

    def remove(force=False):
        if order is not None:
            order.append(("remove", name))
        return _remove(force=force)

    c.remove = remove
    return c


# a. exit_code=137 / oom_killed=False recorded BEFORE the remove
def test_exit_receipt_recorded_before_removal(monkeypatch):
    order = _receipt_harness(monkeypatch)
    c = _receipt_container("c1", "ws1", "rec-1", exit_code=137,
                           oom_killed=False, order=order)

    result, client, _ = _run([c], registered_workspace_ids=["ws1"],
                             max_age_s=3600)

    assert result["removed"] == 1
    # Ordering IS the invariant: the receipt lands before the destroy.
    assert [step[0] for step in order] == ["receipt", "remove"]
    _, ws, record_id, event_type, actor, payload = order[0]
    assert (ws, record_id) == ("ws1", "rec-1")
    assert event_type == container_manager._EXIT_RECEIPT_EVENT
    assert actor == container_manager._EXIT_RECEIPT_ACTOR
    assert payload["exit_code"] == 137
    assert payload["oom_killed"] is False
    assert payload["finished_at"].endswith("Z")
    assert c.remove_calls == [{"force": True}]


# b. OOM-killed death -> the receipt carries the flag
def test_exit_receipt_carries_oom_killed(monkeypatch):
    order = _receipt_harness(monkeypatch)
    c = _receipt_container("c1", "ws1", "rec-1", exit_code=137,
                           oom_killed=True, order=order)

    result, client, _ = _run([c], registered_workspace_ids=["ws1"],
                             max_age_s=3600)

    assert result["removed"] == 1
    assert [step[0] for step in order] == ["receipt", "remove"]
    payload = order[0][5]
    assert payload["oom_killed"] is True
    assert payload["exit_code"] == 137


# c. receipt write fails -> the destroy is REFUSED (and logged)
def test_exit_receipt_write_failure_refuses_removal(monkeypatch):
    order = _receipt_harness(monkeypatch, raise_exc=RuntimeError("read-only vault"))
    messages = []
    monkeypatch.setattr(container_manager, "log",
                        lambda level, tag, msg: messages.append((level, msg)))
    monkeypatch.setattr(container_manager, "_audit", lambda *a, **k: None)
    c = _receipt_container("c1", "ws1", "rec-1", exit_code=1,
                           oom_killed=False, order=order)

    result, client, _ = _run([c], registered_workspace_ids=["ws1"],
                             max_age_s=3600)

    assert order == []
    assert c.remove_calls == []
    assert result["removed"] == 0
    assert result["removed_containers"] == []
    assert container_manager._EXIT_RECEIPT_SKIP in result["detail"]
    assert any(level == "WARNING" and "rec-1" in msg
               for level, msg in messages)


# ── Death receipt, THREE-valued outcome (dispatch-022 slice A2) ────────
# "The record is GONE" and "the record cannot be WRITTEN" are different facts.
# The first must never pin an exited container forever (the record sweeper may
# legitimately have removed the record first); the second must still refuse.
# Either way the death evidence survives: when no record can carry the receipt
# it rides the ``CONTAINER_DESTROY`` audit, so the cause of death is never lost
# with the corpse.

_FIELD_RE = re.compile(r'(\w+)=("[^"]*"|\S+)')


def _capture_destroy_audit(monkeypatch):
    """Capture the sweep's audit sink; return a parser for the ONE destroy."""
    captured = []
    monkeypatch.setattr(container_manager, "_audit",
                        lambda event, data: captured.append((event, data)))

    def _destroy_fields():
        messages = [data for event, data in captured
                    if event == "CONTAINER_DESTROY"]
        assert len(messages) == 1, (
            f"expected exactly ONE CONTAINER_DESTROY, got {messages}")
        fields = {}
        for key, value in _FIELD_RE.findall(messages[0]):
            if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
                value = value[1:-1]
            fields.setdefault(key, value)
        return fields

    return _destroy_fields


# a. record already GC'd (RecordNotFound) -> reaped, death on the destroy audit
def test_receipt_record_missing_reaps_and_audits_death(monkeypatch):
    order = _receipt_harness(
        monkeypatch,
        raise_exc=RecordNotFound("record not found: ws1/rec-1"))
    destroy = _capture_destroy_audit(monkeypatch)
    messages = []
    monkeypatch.setattr(container_manager, "log",
                        lambda level, tag, msg: messages.append((level, msg)))
    c = _receipt_container("c1", "ws1", "rec-1", exit_code=137,
                           oom_killed=False, order=order)

    result, client, _ = _run([c], registered_workspace_ids=["ws1"],
                             max_age_s=3600)

    assert result["removed"] == 1
    assert c.remove_calls == [{"force": True}]
    assert result["receipts"] == {"recorded": 0, "audit_only": 1,
                                  "refused": 0}
    # Not a refusal: the stale label must not masquerade as a write failure.
    assert container_manager._EXIT_RECEIPT_SKIP not in result["detail"]
    fields = destroy()
    assert fields["exit_code"] == "137"
    assert fields["oom_killed"] == "False"
    assert fields["finished_at"].endswith("Z")
    assert any(level == "WARNING" and "rec-1" in msg
               for level, msg in messages)


# b. any OTHER write failure still REFUSES the destroy
def test_receipt_other_write_error_still_refuses_removal(monkeypatch):
    order = _receipt_harness(monkeypatch, raise_exc=OSError("disk full"))
    messages = []
    monkeypatch.setattr(container_manager, "log",
                        lambda level, tag, msg: messages.append((level, msg)))
    monkeypatch.setattr(container_manager, "_audit", lambda *a, **k: None)
    c = _receipt_container("c1", "ws1", "rec-1", exit_code=1,
                           oom_killed=False, order=order)

    result, client, _ = _run([c], registered_workspace_ids=["ws1"],
                             max_age_s=3600)

    assert order == []
    assert c.remove_calls == []
    assert result["removed"] == 0
    assert result["receipts"] == {"recorded": 0, "audit_only": 0,
                                  "refused": 1}
    assert container_manager._EXIT_RECEIPT_SKIP in result["detail"]
    assert any(level == "WARNING" and "rec-1" in msg
               for level, msg in messages)


# c. record-less container -> reaped, death on the destroy audit
def test_recordless_container_reaps_and_audits_death(monkeypatch):
    order = _receipt_harness(monkeypatch)
    destroy = _capture_destroy_audit(monkeypatch)
    c = _ws_container("c1", "ws1", finished_at=_iso(7200))
    c.attrs["State"]["ExitCode"] = 0
    c.attrs["State"]["OOMKilled"] = False

    result, client, _ = _run([c], registered_workspace_ids=["ws1"],
                             max_age_s=3600)

    assert result["removed"] == 1
    assert c.remove_calls == [{"force": True}]
    assert order == []  # nothing to append a receipt to
    assert result["receipts"] == {"recorded": 0, "audit_only": 1,
                                  "refused": 0}
    fields = destroy()
    assert fields["exit_code"] == "0"
    assert fields["oom_killed"] == "False"
    assert fields["record_id"] == "unknown"


# d. OOM-killed + stale record label -> the flag survives on the destroy audit
def test_oom_killed_death_audited_when_record_is_gone(monkeypatch):
    order = _receipt_harness(
        monkeypatch,
        raise_exc=RecordNotFound("record not found: ws1/rec-1"))
    destroy = _capture_destroy_audit(monkeypatch)
    c = _receipt_container("c1", "ws1", "rec-1", exit_code=137,
                           oom_killed=True, order=order)

    result, client, _ = _run([c], registered_workspace_ids=["ws1"],
                             max_age_s=3600)

    assert result["removed"] == 1
    assert result["receipts"]["audit_only"] == 1
    fields = destroy()
    assert fields["oom_killed"] == "True"
    assert fields["exit_code"] == "137"



# ── Startup corpse sweep (dispatch-022 SLICE D) ──────────────────────────────
# Extends THIS file because it already owns the sweep fakes (``FakeContainer``
# / ``FakeClient``) and the three-valued receipt vocabulary the startup sweep
# must reuse rather than fork.

def _corpse(name, wid, *, record_id=None, status="exited",
            exit_code=137, oom_killed=False, finished_at=None):
    """FakeContainer carrying a full ``State`` death snapshot."""
    labels = {WORKSPACE_LABEL: wid}
    if record_id is not None:
        labels[RECORD_LABEL_KEY] = record_id
    c = FakeContainer(name, status=status, labels=labels,
                      finished_at=finished_at or _iso(60))
    c.attrs["State"].update({"ExitCode": exit_code, "OOMKilled": oom_killed})
    return c


# NOTE: the repo's ``log()`` (``agent/logging/unified.py``) writes to a Rich
# console on STDERR and never reaches stdlib logging, so ANY caplog assertion
# on it is vacuous and green.  Every sweep test below therefore patches the
# module's ``log`` and asserts on its calls instead.
def _run_receipt_sweep(containers, *, list_error=None, append_side_effect=None):
    """Run ``sweep_exited_container_receipts`` against a fake daemon.

    Returns ``(result, ledger_rows, append_mock)``.  ``ledger_rows`` records
    every control-ledger alarm the sweep emitted (``agent.control_ledger`` is
    the channel a manager can call without importing the web layer).
    """
    client = FakeClient(containers, list_error=list_error)
    rows = []

    def _fake_record(kind, **kw):
        rows.append({"kind": kind, **kw})

    with mock.patch("docker.from_env", return_value=client), \
            mock.patch.object(container_manager, "append_event",
                              side_effect=append_side_effect) as append, \
            mock.patch("agent.control_ledger.record", side_effect=_fake_record), \
            mock.patch.object(container_manager, "log") as logmock:
        result = container_manager.sweep_exited_container_receipts()
    return result, rows, append, logmock


def test_startup_corpse_sweep_records_the_attributable_and_alarms_on_the_stale():
    good = _corpse("good", "ws1", record_id="rec-good", exit_code=137,
                   oom_killed=True)
    stale = _corpse("stale", "ws1", record_id="rec-gone", exit_code=1,
                    oom_killed=False)

    def _append(ws, record_id, event_type, actor, **payload):
        if record_id == "rec-gone":
            raise RecordNotFound(f"record not found: {ws}/{record_id}")
        return None

    result, rows, append, _log = _run_receipt_sweep(
        [good, stale], append_side_effect=_append)

    assert result["receipts"] == {"recorded": 1, "audit_only": 1, "refused": 0}
    assert result["receipted"] == 2
    assert append.call_count == 2
    # The startup sweep NEVER removes a corpse: only the TTL sweep destroys.
    assert good.remove_calls == [] and stale.remove_calls == []

    warnings = [c.args[2] for c in _log.call_args_list if c.args[0] == "WARNING"]
    assert len(warnings) == 1, warnings
    text = warnings[0]
    assert "name='stale'" in text
    assert "docker_id='stale'" in text
    assert "exit_code=1" in text
    assert "oom_killed=False" in text
    assert "rec-gone" in text

    alarms = [r for r in rows if r["kind"] == "container.unattributed_death"]
    assert len(alarms) == 1, rows
    extra = alarms[0]["extra"]
    assert extra["name"] == "stale"
    assert extra["docker_id"] == "stale"
    assert extra["record_id"] == "rec-gone"
    assert extra["exit_code"] == 1
    assert extra["oom_killed"] is False
    assert extra["reason"]


def test_startup_corpse_sweep_never_touches_a_running_container():
    running = _corpse("live", "ws1", record_id="rec-live", status="running",
                      exit_code=0, oom_killed=False, finished_at="")

    result, rows, append, _log = _run_receipt_sweep([running])

    assert result["receipts"] == {"recorded": 0, "audit_only": 0, "refused": 0}
    assert result["receipted"] == 0
    assert append.call_count == 0
    assert running.remove_calls == []
    assert rows == []
    assert [c for c in _log.call_args_list if c.args[0] == "WARNING"] == []


def test_startup_corpse_sweep_soft_fails_when_the_daemon_is_gone():
    result, rows, append, _log = _run_receipt_sweep(
        [], list_error=RuntimeError("daemon down"))
    assert result["receipts"] == {"recorded": 0, "audit_only": 0, "refused": 0}
    assert "daemon down" in result["detail"]
    assert append.call_count == 0
    assert rows == []


def test_startup_hook_survives_a_sweep_that_raises(monkeypatch):
    from web_ui.backend import server

    def _boom(*a, **kw):
        raise RuntimeError("sweep exploded")

    logged = []

    def _fake_log(level, component, message, **kw):
        logged.append((level, component, message))

    monkeypatch.setattr(container_manager, "sweep_exited_container_receipts",
                        _boom)
    monkeypatch.setattr(server, "log", _fake_log, raising=False)
    server._sweep_exited_container_receipts()  # must not raise

    warnings = [m for lvl, _c, m in logged if lvl == "WARNING"]
    assert any("exit-receipt sweep skipped" in m for m in warnings), warnings
    assert any("sweep exploded" in m for m in warnings), warnings


def test_startup_sweep_reaches_its_audit_tail_with_a_real_corpse():
    """End-to-end: ONE real corpse must be inspected, receipted and AUDITED.

    Guards the tail of ``sweep_exited_container_receipts`` -- a module-level
    ``_audit`` lookup that a soft-failing early return (docker SDK missing,
    daemon error) would never reach, so a NameError there would otherwise be
    reported by the server wrapper as a harmless "skipped".
    """
    corpse = _corpse("solo", "ws1", record_id="rec-solo", exit_code=0,
                     oom_killed=False)
    audits = []

    with mock.patch.object(container_manager, "_audit",
                           side_effect=lambda *a: audits.append(a)):
        result, rows, append, logmock = _run_receipt_sweep([corpse])

    assert "docker SDK not installed" not in result["detail"]
    assert result["inspected"] == 1
    assert result["receipted"] == 1
    assert result["receipts"] == {"recorded": 1, "audit_only": 0, "refused": 0}
    assert append.call_count == 1
    assert corpse.remove_calls == []
    # A HEALTHY corpse (record present, append succeeds) emits ZERO warnings.
    assert [c for c in logmock.call_args_list if c.args[0] == "WARNING"] == []
    assert audits, "sweep never reached its audit tail"
    assert audits[0][0] == "CONTAINER_EXIT_RECEIPT_SWEEP"


def test_startup_sweep_alarms_on_a_corpse_with_no_record_label():
    """No record LABEL is the classic unattributed death: same evidence."""
    nameless = _corpse("unlabelled", "ws1", record_id=None, exit_code=3,
                       oom_killed=True)

    result, rows, append, logmock = _run_receipt_sweep([nameless])

    assert result["receipts"] == {"recorded": 0, "audit_only": 1, "refused": 0}
    assert result["receipted"] == 1
    assert append.call_count == 0
    assert nameless.remove_calls == []

    warnings = [c.args[2] for c in logmock.call_args_list if c.args[0] == "WARNING"]
    assert len(warnings) == 1, warnings
    assert "name='unlabelled'" in warnings[0]
    assert "record_id=None" in warnings[0]
    assert "no container record label" in warnings[0]

    alarms = [r for r in rows if r["kind"] == "container.unattributed_death"]
    assert len(alarms) == 1, rows
    assert alarms[0]["extra"]["record_id"] == "unknown"
    assert alarms[0]["extra"]["exit_code"] == 3
    assert alarms[0]["extra"]["oom_killed"] is True
