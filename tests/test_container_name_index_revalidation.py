"""Hermetic tests for the two record-store defects fixed in this change.

F1 -- ``ContainerManager._record_for_name`` served a MEMOISED index entry
without checking the record still exists.  The index is process-local and built
once, so a record deleted by ANOTHER process (the orphan-record sweeper, an
operator purge) left a key pointing at a dead id; ``start()`` then took the
"record exists but is unbound" branch and refused a name that was in fact free
(``HEAL_OUTCOME_UNBOUND`` / ``container_record_unbound``).  The index now
re-validates the record before returning the id, and drops the key when the
record is gone -- but only when it is ABSENT; a record that exists and cannot be
parsed raises ``RecordCorrupt`` and is never mistaken for absent.

F2 -- the reconcile path cleared ``docker_id`` and left ``state`` advertising
``running`` for a container it had just observed to be gone, and the orphan
sweeper then made such a record wait out the full retention window before it
could be collected.  The reconcile path now stamps the truthful
``STATE_STOPPED``, which also marks the record as a TOMBSTONE: a
``docker_id``-less record in that state, unclaimed by any live container's
``RECORD_LABEL_KEY`` label, has had its absence established by observation and
is reaped without the age gate.  Every other record keeps the age gate.

The Docker client is a fake (never a live daemon); the vault is a tmp dir via
``THOUGHTMACHINE_VAULT_ROOT`` so records are minted into an isolated store.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import infra.container_manager as container_manager
from infra.container_manager import ContainerManager, sweep_orphan_container_records
from thoughtmachine.container_record import (
    LIFECYCLE_PERSISTENT,
    LIFECYCLE_SERVICE,
    OWNER_WORKSPACE,
    RECORD_LABEL_KEY,
    RecordCorrupt,
    create_record,
    load_record,
)
from thoughtmachine.container_record import storage

_WS = "w-name-index"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeContainer:
    def __init__(self, container_id, labels=None):
        self.id = container_id
        self.labels = dict(labels or {})


class _FakeContainers:
    def __init__(self, containers):
        self._containers = list(containers)

    def list(self, all=True):  # noqa: A002 - mirrors the Docker SDK signature
        return list(self._containers)


class _FakeDocker:
    def __init__(self, containers=()):
        self.containers = _FakeContainers(containers)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _tmp_vault(tmp_path, monkeypatch):
    """Isolated default vault + a cleared module-level ``_NAME_INDEX``."""
    vault = tmp_path / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(vault))

    def _reset():
        container_manager._NAME_INDEX.clear()
        container_manager._NAME_INDEX_COLLISIONS.clear()
        container_manager._NAME_INDEX_BUILT.clear()

    _reset()
    yield
    _reset()


def _mint(record_id, *, lifecycle_class=LIFECYCLE_PERSISTENT, docker_id="",
          state=None, age_days=None, name=None):
    """Mint a record, then rewrite its JSON to force the GC-relevant fields."""
    create_record(
        _WS, lifecycle_class, OWNER_WORKSPACE,
        id=record_id, name=name if name is not None else record_id,
    )
    path = storage.record_path(_WS, record_id)
    data = storage.read_record_file(path)
    data["docker_id"] = docker_id
    if state is not None:
        data["state"] = state
    if age_days is not None:
        ts = (datetime.now(timezone.utc) - timedelta(days=age_days)).isoformat()
        data["created_at"] = ts
        data["updated_at"] = ts
    storage.write_record_file(path, data)
    return path


def _manager():
    """A bare manager: enough state for the name index + reconcile path."""
    mgr = ContainerManager.__new__(ContainerManager)
    mgr.workspace_id = _WS
    mgr.session_id = "s-name-index"
    mgr.vault_root = None
    # The drift memo/audit is not what is under test here.
    mgr._emit_stale_docker_id_drift_once = lambda *a, **k: None
    return mgr


def _sweep(containers=()):
    return sweep_orphan_container_records(
        registered_workspace_ids=[_WS],
        docker_client=_FakeDocker(containers),
    )


# ---------------------------------------------------------------------------
# F1: the name index re-validates its record
# ---------------------------------------------------------------------------


def test_dead_index_entry_is_dropped():
    """A key whose record was deleted by another process is not served."""
    mgr = _manager()
    path = _mint("rec-1", name="tm-x")
    mgr._ensure_name_index()
    assert container_manager._NAME_INDEX[(_WS, "tm-x")] == "rec-1"

    # Deleted OUT OF PROCESS: this manager's memoised index cannot know.
    path.unlink()

    assert mgr._record_for_name("tm-x") is None
    assert (_WS, "tm-x") not in container_manager._NAME_INDEX


def test_name_is_reusable_once_the_stale_entry_is_dropped():
    """The freed name can be claimed by a record that really exists."""
    mgr = _manager()
    dead_path = _mint("rec-1", name="tm-x")
    _mint("rec-2", name="tm-y")
    mgr._ensure_name_index()
    dead_path.unlink()

    # RED-FIRST: pre-fix this returned the dead id "rec-1".
    assert mgr._record_for_name("tm-x") is None

    mgr._name_index_register("tm-x", "rec-2")
    assert mgr._record_for_name("tm-x") == "rec-2"
    assert mgr._name_collision("tm-x") is False


def test_malformed_record_is_not_treated_as_absent():
    """Corrupt is not gone: the key survives and ``RecordCorrupt`` escapes."""
    mgr = _manager()
    path = _mint("rec-1", name="tm-x")
    mgr._ensure_name_index()

    path.write_text("{this is not json", encoding="utf-8")

    with pytest.raises(RecordCorrupt):
        mgr._record_for_name("tm-x")
    # The record still exists in the store's eyes; the key must NOT be dropped.
    assert container_manager._NAME_INDEX[(_WS, "tm-x")] == "rec-1"


# ---------------------------------------------------------------------------
# F2a: the reconcile path persists a truthful state
# ---------------------------------------------------------------------------


def test_reconcile_persists_truthful_state_and_clears_docker_id():
    mgr = _manager()
    _mint("rec-1", docker_id="d" * 16, state="running")

    mgr._reconcile_record_unbound("tm-x", "rec-1", "d" * 16,
                                  reason="container_absent")

    record = load_record(_WS, "rec-1")
    assert record is not None
    assert str(getattr(record, "docker_id", "") or "") == ""
    assert str(getattr(record, "state", "") or "") == container_manager.STATE_STOPPED


# ---------------------------------------------------------------------------
# F2b: a tombstone is reapable without the age gate
# ---------------------------------------------------------------------------


def test_young_tombstone_is_reaped_without_the_age_gate():
    path = _mint("rec-1", docker_id="", state=container_manager.STATE_STOPPED,
                 age_days=0)

    result = _sweep()

    assert result["removed"] == 1
    assert result["removed_records"] == ["rec-1"]
    assert not path.is_file()
    assert load_record(_WS, "rec-1") is None


def test_live_label_keeps_its_tombstone_while_a_plain_tombstone_is_reaped():
    """No ``docker_id`` to compare, so the live label is the binding check."""
    live_path = _mint("rec-a", docker_id="", state=container_manager.STATE_STOPPED,
                      age_days=0)
    dead_path = _mint("rec-b", docker_id="", state=container_manager.STATE_STOPPED,
                      age_days=0)
    live = _FakeContainer("c" * 16, {RECORD_LABEL_KEY: "rec-a"})

    result = _sweep([live])

    # RED-FIRST: pre-fix neither tombstone was reaped (both "too young").
    assert result["removed"] == 1
    assert result["removed_records"] == ["rec-b"]
    assert not dead_path.is_file()
    assert live_path.is_file()
    assert load_record(_WS, "rec-a") is not None


def test_service_tombstone_stays_exempt_while_a_persistent_tombstone_is_reaped():
    service_path = _mint("rec-svc", lifecycle_class=LIFECYCLE_SERVICE,
                         state=container_manager.STATE_STOPPED, age_days=0)
    persistent_path = _mint("rec-per", state=container_manager.STATE_STOPPED,
                            age_days=0)

    result = _sweep()

    assert result["removed"] == 1
    assert result["removed_records"] == ["rec-per"]
    assert not persistent_path.is_file()
    assert service_path.is_file()


def test_young_unbound_record_that_is_not_a_tombstone_is_still_retained():
    """The age gate still protects a merely ``docker_id``-less record.

    ``create_record`` writes ``docker_id=""`` with state "" for a record that
    has simply not attached yet; only the reconcile path may turn one into a
    tombstone, so the narrowing is pinned here.
    """
    path = _mint("rec-1", docker_id="", age_days=0)

    result = _sweep()

    assert result["removed"] == 0
    assert result["skipped"] == 1
    assert "too young" in result["detail"]
    assert path.is_file()
