"""Slot-usage visibility for ``ContainerStatusTool``.

The status response publishes ONE per-container verdict
(``counts_toward_slot_limit``) plus workspace aggregates (``slots_consumed``,
``slot_limit``, ``slots_available``, ``containers_not_consuming_slots``,
``slot_usage``, ``slot_usage_unavailable_reason``).

The unit is the ceiling's, not the SSOT predicate's: a container holds a
workspace slot only when it is ``persistent``-class AND non-terminal. This is
the unit ``ContainerManager.start()`` refuses on
(``_active_containers`` -> ``_counts_toward_limit`` -> ``consumes_workspace_slot``),
so the tests drive a REAL ``ContainerManager`` (via ``object.__new__`` to skip
``docker.from_env()``) and only stub the daemon-touching seams
(``status``/``class_of``/``unavailable_reason``/``list_containers``' rows and
the fake client). ``_get_max_containers``, ``_active_containers``,
``_counts_toward_limit`` and ``consumes_workspace_slot`` all run for real.

Cases:

(a) arithmetic: 2 persistent running + 1 exited persistent -> 2 / limit / "2/6";
(b) an exited container does not count, and is in the non-consumer count;
(c) an UNREADABLE status still counts (fail-closed, never under-count);
(d) an unreadable limit publishes ``null``s + a reason, never a default;
(e) the divergence: a ``resource`` container does NOT count toward the limit
    although bare-SSOT ``consumes_workspace_slot`` says it WOULD.
"""

import json
from unittest.mock import patch

from infra.container_manager import ContainerManager
from thoughtmachine.container_record import (
    LIFECYCLE_PERSISTENT,
    LIFECYCLE_RESOURCE,
    lifecycle_class_from_labels,
)
from thoughtmachine.container_record.lifecycle_policy import consumes_workspace_slot
from tools.container_control import ContainerStatusTool

WORKSPACE_ID = "ws-1"

# Canonical happy-path payload returned by ``manager.status()``.
RUNNING = {
    "container_id": "abc123",
    "name": "agent-exec-1",
    "status": "running",
    "uptime_seconds": 12,
    "memory_usage_bytes": 1024,
    "note": "",
    "oom_killed": False,
}

SLOT_KEYS = {
    "counts_toward_slot_limit",
    "slots_consumed",
    "slot_limit",
    "slots_available",
    "containers_not_consuming_slots",
    "slot_usage",
    "slot_usage_unavailable_reason",
}


# ------------------------------------------------------------------ fakes


class _FakeImageRef:
    """``container.image`` fake exposing the ``.tags`` list the ceiling probes."""

    def __init__(self, tags=None):
        self.tags = list(tags or [])


class _FakeContainer:
    """Minimal container fake (the attributes the status path reads)."""

    def __init__(self, container_id, name=None, labels=None, image_tags=None,
                 status="running", attrs=None):
        self.id = container_id
        self.name = name or container_id
        self.labels = dict(labels or {})
        self.image = _FakeImageRef(image_tags)
        self.status = status
        self.attrs = dict(attrs or {})


class _FakeContainers:
    def __init__(self, containers=None):
        self._containers = list(containers or [])

    def list(self, all=True, filters=None):
        return list(self._containers)

    def get(self, container_id):
        for c in self._containers:
            if c.id == container_id or c.name == container_id:
                return c
        raise KeyError(container_id)


class _FakeClient:
    def __init__(self, containers=None):
        self.containers = _FakeContainers(containers)


# ------------------------------------------------------------------ builders


def _entry(container_id, *, name=None, status="running", labels=None, image=None):
    """One ``list_containers``-shaped row (exactly the keys the ceiling reads)."""
    return {
        "container_id": container_id,
        "name": name or container_id,
        "image": image,
        "status": status,
        "labels": dict(labels or {}),
    }


def _make_manager(entries, *, inspected, limit=6, status_result=None,
                  lifecycle_class=LIFECYCLE_PERSISTENT, session_id="sess-1"):
    """A REAL ``ContainerManager`` with only the daemon seams stubbed."""
    manager = ContainerManager.__new__(ContainerManager)  # skips docker.from_env()
    manager.max_containers = limit
    manager._session_config = {}
    manager.workspace_id = WORKSPACE_ID
    manager.workspace_path = "/tmp/tm-status-slot-ws"
    manager.session_id = session_id
    manager.session_permissions = {"container": True}
    manager.container_notes = {}
    manager.client = _FakeClient([inspected])
    manager.list_containers = lambda: [dict(e) for e in entries]
    manager.status = lambda container_id, deep=False: dict(status_result or RUNNING)
    manager.class_of = lambda container: lifecycle_class
    manager.unavailable_reason = lambda container: None
    return manager


def _run(manager, **kwargs):
    """Execute ContainerStatusTool with ``_make_manager`` patched to manager."""
    tool = ContainerStatusTool(container_id="abc123", **kwargs)
    with patch.object(ContainerStatusTool, "_make_manager", return_value=manager):
        return json.loads(tool.execute())


# ------------------------------------------------------------------ (a) arithmetic


def test_usage_arithmetic_counts_only_live_persistent_containers():
    entries = [
        _entry("c1", name="agent-exec-1", status="running"),
        _entry("c2", name="agent-exec-2", status="running"),
        _entry("c3", name="agent-exec-3", status="exited"),
    ]
    manager = _make_manager(
        entries,
        inspected=_FakeContainer("abc123", name="agent-exec-1", status="running"),
    )

    result = _run(manager)

    assert result["success"] is True
    assert result["status"] == "running"
    # The pre-existing description contract is untouched.
    assert result["lifecycle_class"] == LIFECYCLE_PERSISTENT
    for key in SLOT_KEYS:
        assert key in result, key
    assert result["slots_consumed"] == 2
    assert result["slot_limit"] == 6
    assert result["slots_available"] == 4
    assert result["containers_not_consuming_slots"] == 1
    assert result["slot_usage"] == "2/6"
    assert result["slot_usage_unavailable_reason"] is None
    # The inspected container is one of the two live ones.
    assert result["counts_toward_slot_limit"] is True


# ------------------------------------------------------------------ (b) exited


def test_exited_container_frees_its_slot_and_is_not_counted():
    entries = [
        _entry("c1", name="agent-exec-1", status="running"),
        _entry("abc123", name="agent-exec-2", status="exited"),
    ]
    manager = _make_manager(
        entries,
        inspected=_FakeContainer("abc123", name="agent-exec-2", status="exited"),
        status_result={"container_id": "abc123", "status": "exited"},
    )

    result = _run(manager)

    assert result["counts_toward_slot_limit"] is False
    assert result["slots_consumed"] == 1
    assert result["containers_not_consuming_slots"] == 1
    assert result["slot_usage"] == "1/6"
    assert result["slots_available"] == 5


# ------------------------------------------------------------------ (c) fail-closed


def test_unreadable_status_still_counts_toward_the_limit():
    # An unknown status/class must never UNDER-count the workspace: the ceiling
    # is what a fresh start() is refused on, so the fail-closed answer counts.
    entries = [
        _entry("abc123", name="agent-exec-1", status=None),
        _entry("c2", name="agent-exec-2", status="running"),
    ]
    manager = _make_manager(
        entries,
        inspected=_FakeContainer("abc123", name="agent-exec-1", status=None),
        status_result={"container_id": "abc123", "status": "unknown"},
    )

    result = _run(manager)

    assert result["counts_toward_slot_limit"] is True
    assert result["slots_consumed"] == 2
    assert result["containers_not_consuming_slots"] == 0
    assert result["slot_usage"] == "2/6"


# ------------------------------------------------------------------ (d) nulls, never defaults


def test_unreadable_limit_publishes_nulls_and_a_reason():
    entries = [_entry("c1", name="agent-exec-1", status="running")]
    manager = _make_manager(
        entries,
        inspected=_FakeContainer("abc123", name="agent-exec-1", status="running"),
    )
    manager._get_max_containers = lambda: "six"

    result = _run(manager)

    assert result["success"] is True
    assert result["slot_limit"] is None
    assert result["slot_usage"] is None
    assert result["slots_available"] is None
    # What WAS measured is still published -- no blanket nulling.
    assert result["slots_consumed"] == 1
    assert result["containers_not_consuming_slots"] == 0
    assert result["slot_usage_unavailable_reason"]
    assert "container limit unreadable" in result["slot_usage_unavailable_reason"]


def test_raising_limit_reader_publishes_nulls_and_a_reason():
    entries = [_entry("c1", name="agent-exec-1", status="running")]
    manager = _make_manager(
        entries,
        inspected=_FakeContainer("abc123", name="agent-exec-1", status="running"),
    )

    def _boom():
        raise RuntimeError("config unreadable")

    manager._get_max_containers = _boom

    result = _run(manager)

    assert result["success"] is True
    assert result["slot_limit"] is None
    assert result["slot_usage"] is None
    assert result["slots_consumed"] == 1
    assert "config unreadable" in result["slot_usage_unavailable_reason"]


# ------------------------------------------------------------------ (e) divergence


def test_resource_container_holds_no_slot_although_ssot_would_consume_it():
    # (e) The ceiling's unit is NARROWER than bare SSOT: a live `resource`
    # container consumes a slot per `consumes_workspace_slot`, but it never
    # occupies a workspace ceiling slot (documented as the deliberate local
    # filter in ContainerManager._counts_toward_limit).
    resource = _entry("res1", name="tm-res-abc-git", status="running")
    assert (
        lifecycle_class_from_labels(resource["labels"], name=resource["name"])
        == LIFECYCLE_RESOURCE
    )
    assert (
        consumes_workspace_slot(
            lifecycle_class=LIFECYCLE_RESOURCE, status=resource["status"]
        )
        is True
    )

    entries = [_entry("c1", name="agent-exec-1", status="running"), resource]
    manager = _make_manager(
        entries,
        inspected=_FakeContainer("abc123", name="agent-exec-1", status="running"),
    )

    result = _run(manager)

    # Bare SSOT would say 2; the ceiling -- what start() refuses on -- says 1.
    assert result["slots_consumed"] == 1
    assert result["containers_not_consuming_slots"] == 1
    assert result["slot_usage"] == "1/6"
    assert result["slots_available"] == 5
