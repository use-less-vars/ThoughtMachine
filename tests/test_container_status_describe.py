"""Tests for ContainerStatusTool lifecycle/ownership description fields.

Wave 9b PHASE 2 adds five declarative keys to the ``ContainerStatusTool``
response so callers can tell who owns a container, what lifecycle class it
belongs to, how it was created, how long it will live, and which grain is
needed to remove it:

    owner, lifecycle_class, created_by, ttl_remaining_s, grain_required_for_remove

Removability is reported as a VERDICT, not a guessed grain:
``removable_by_session`` (``true`` yes / ``false`` no / ``null`` not
verifiable from here, which the remove tool refuses) plus
``removal_blocked_by``, naming the layer that would refuse. Both come from
``_removal_refusal`` -- the same predicate ``ContainerRemoveTool`` refuses
with -- so the description cannot claim a removal the tool would reject.

These tests pin the *shape* and the *rules* of that description without
touching Docker: ``_make_manager`` is patched and the manager is a MagicMock.
"""

import json
from unittest.mock import MagicMock, patch

from tools.container_control import ContainerStatusTool

# Canonical happy-path payload returned by ``manager.status()``.
RUNNING = {
    "container_id": "abc123",
    "name": "tm-x",
    "status": "running",
    "uptime_seconds": 12,
    "memory_usage_bytes": 1024,
    "note": "",
    "oom_killed": False,
}

# The description keys every non-missing status response carries
# (the five PHASE-2 keys, Wave 10a's ``unavailable_reason``, and the two
# removability-verdict keys).
DESCRIPTION_KEYS = {
    "owner",
    "lifecycle_class",
    "created_by",
    "ttl_remaining_s",
    "grain_required_for_remove",
    "removable_by_session",
    "removal_blocked_by",
    "unavailable_reason",
}


def _manager(status_result=None, lifecycle_class="ephemeral", labels=None,
             container_status="exited"):
    """Build a MagicMock container manager.

    ``labels`` defaults to ``{}`` — an empty label map guarantees the tool
    short-circuits before any vault / container-record lookup, so the tests
    stay hermetic.

    ``container_status`` is the LIVE container object's state, which is what
    the removability verdict reads; it is only coincidentally related to the
    payload's ``status`` above (that one is the manager's report).  It is
    STOPPED by default so a test only has to think about the live-occupant
    guard when it says ``container_status="running"``.
    """
    manager = MagicMock()
    manager.status.return_value = dict(status_result or RUNNING)
    manager.class_of.return_value = lifecycle_class
    # The persistent path now consults manager.unavailable_reason(); pin it to
    # a JSON-serializable value (the real manager returns str | None).
    manager.unavailable_reason.return_value = None
    container = MagicMock()
    container.name = "tm-x"
    container.labels = dict(labels or {})
    container.status = container_status
    manager.client.containers.get.return_value = container
    return manager


def _run(manager, **kwargs):
    """Execute ContainerStatusTool with ``_make_manager`` patched to manager."""
    tool = ContainerStatusTool(container_id="abc123", **kwargs)
    with patch.object(ContainerStatusTool, "_make_manager", return_value=manager):
        return json.loads(tool.execute())


# ---------------------------------------------------------------------------
# Description rules
# ---------------------------------------------------------------------------


def test_ephemeral_container_description():
    manager = _manager(lifecycle_class="ephemeral")
    result = _run(manager, session_id="sess-1")

    assert result["success"] is True
    # The underlying status payload is preserved verbatim.
    assert result["status"] == "running"
    assert result["uptime_seconds"] == 12
    # An ephemeral container is owned by the session that spawned it.
    assert result["owner"] == "sess-1"
    assert result["lifecycle_class"] == "ephemeral"
    assert result["created_by"] == "unknown"
    assert result["ttl_remaining_s"] is None
    # A STOPPED container is occupied by nobody, so this session may remove it.
    assert result["removable_by_session"] is True
    assert result["removal_blocked_by"] is None
    assert result["grain_required_for_remove"] == "container:true"


def test_ephemeral_without_session_owned_by_workspace():
    manager = _manager(lifecycle_class="ephemeral")
    result = _run(manager)

    assert result["success"] is True
    assert result["owner"] == "workspace"
    # No session id is no obstacle for a stopped container: nobody occupies it.
    assert result["removable_by_session"] is True
    assert result["removal_blocked_by"] is None
    assert result["grain_required_for_remove"] == "container:true"


def test_running_container_created_by_this_session_is_removable():
    manager = _manager(
        lifecycle_class="ephemeral",
        container_status="running",
        labels={"thoughtmachine.created_by": "agent:session:sess-1"},
    )
    result = _run(manager, session_id="sess-1")

    assert result["removable_by_session"] is True
    assert result["removal_blocked_by"] is None
    assert result["grain_required_for_remove"] == "container:true"


def test_running_container_of_another_session_is_not_removable():
    manager = _manager(
        lifecycle_class="ephemeral",
        container_status="running",
        labels={"thoughtmachine.created_by": "agent:session:sess-2"},
    )
    result = _run(manager, session_id="sess-1")

    # A PROVEN foreign occupant: the verdict is a definite "no", not "unknown".
    assert result["removable_by_session"] is False
    assert result["removal_blocked_by"] == "live_occupant"
    assert result["grain_required_for_remove"] is None


def test_live_container_without_a_stamp_is_unverifiable():
    """No stamp on a LIVE container => occupancy unknown => not a pass."""
    manager = _manager(lifecycle_class="ephemeral", container_status="running")
    result = _run(manager, session_id="sess-1")

    assert result["removable_by_session"] is None
    assert result["removal_blocked_by"] == "unverifiable_occupancy"
    assert result["grain_required_for_remove"] is None


def test_live_container_without_a_session_id_is_unverifiable():
    manager = _manager(
        lifecycle_class="ephemeral",
        container_status="running",
        labels={"thoughtmachine.created_by": "agent:session:sess-1"},
    )
    result = _run(manager)  # no session id injected

    assert result["removable_by_session"] is None
    assert result["removal_blocked_by"] == "unverifiable_occupancy"
    assert result["grain_required_for_remove"] is None


def test_unreadable_container_state_is_unverifiable():
    manager = _manager(lifecycle_class="ephemeral", container_status=MagicMock())
    manager.client.containers.get.return_value.attrs = {}
    result = _run(manager, session_id="sess-1")

    assert result["removable_by_session"] is None
    assert result["removal_blocked_by"] == "unverifiable_occupancy"
    assert result["grain_required_for_remove"] is None


def test_persistent_container_description():
    manager = _manager(lifecycle_class="persistent")
    result = _run(manager, session_id="sess-1")

    assert result["success"] is True
    # A persistent container belongs to the workspace, not a session.
    assert result["owner"] == "workspace"
    assert result["lifecycle_class"] == "persistent"
    # ... and it IS the workspace's property: this session may remove it (the
    # old "operator" grain was the lie this test now pins shut).
    assert result["removable_by_session"] is True
    assert result["removal_blocked_by"] is None
    assert result["grain_required_for_remove"] == "container:true"


def test_resource_container_description():
    manager = _manager(lifecycle_class="resource")
    result = _run(manager, session_id="sess-1")

    assert result["success"] is True
    assert result["owner"] == "operator"
    assert result["lifecycle_class"] == "resource"
    # Refused by the class ALLOW-list: no grain lifts it, and the block says so.
    assert result["removable_by_session"] is False
    assert result["removal_blocked_by"] == "lifecycle_class:resource"
    assert result["grain_required_for_remove"] is None


def test_service_container_description():
    manager = _manager(lifecycle_class="service")
    result = _run(manager, session_id="sess-1")

    assert result["lifecycle_class"] == "service"
    assert result["removable_by_session"] is False
    assert result["removal_blocked_by"] == "lifecycle_class:service"
    assert result["grain_required_for_remove"] is None


def test_unclassifiable_container_fails_closed():
    # No lifecycle class -> the tool refuses it; the block says "unclassified".
    manager = _manager(lifecycle_class=None)
    result = _run(manager)

    assert result["success"] is True
    assert result["lifecycle_class"] is None
    assert result["removable_by_session"] is False
    assert result["removal_blocked_by"] == "lifecycle_class:unclassified"
    assert result["grain_required_for_remove"] is None


def test_missing_container_reports_null_description():
    manager = _manager(status_result={"container_id": "abc123", "status": "missing"})
    result = _run(manager)

    assert result["success"] is True
    assert result["status"] == "missing"
    for key in DESCRIPTION_KEYS:
        assert key in result, key
        assert result[key] is None, key


def test_description_survives_lookup_and_classification_failure():
    # The container cannot be re-resolved by the manager; the tool must still
    # return a well-formed description rather than raising.
    manager = _manager(lifecycle_class=None)
    manager.client.containers.get.side_effect = RuntimeError("daemon down")
    result = _run(manager)

    assert result["success"] is True
    assert result["status"] == "running"
    assert result["lifecycle_class"] is None
    # Nothing to judge: the verdict is UNKNOWN, never "removable".
    assert result["removable_by_session"] is None
    assert result["removal_blocked_by"] is None
    assert result["grain_required_for_remove"] is None


def test_status_response_always_carries_description_keys():
    manager = _manager(lifecycle_class="ephemeral")
    result = _run(manager)

    for key in DESCRIPTION_KEYS:
        assert key in result, key


# ---------------------------------------------------------------------------
# Failure paths
# ---------------------------------------------------------------------------


def test_manager_construction_failure_reports_error():
    tool = ContainerStatusTool(container_id="abc123")
    with patch.object(
        ContainerStatusTool, "_make_manager", side_effect=RuntimeError("no docker")
    ):
        result = json.loads(tool.execute())

    assert result["success"] is False
    assert result["status"] == "error"
    assert "no docker" in result["error"]


def test_status_lookup_failure_reports_error():
    manager = _manager()
    manager.status.side_effect = RuntimeError("boom")
    result = _run(manager)

    assert result["success"] is False
    assert "boom" in result["error"]


def test_created_by_reads_live_container_label():
    # The creation path stamps ``thoughtmachine.created_by`` on the container;
    # the description must report that label verbatim.
    manager = _manager(
        lifecycle_class="persistent",
        labels={"thoughtmachine.created_by": "agent:session:sess-9"},
    )
    result = _run(manager, session_id="sess-1")

    assert result["success"] is True
    assert result["created_by"] == "agent:session:sess-9"


def test_created_by_reports_operator_actor_label():
    manager = _manager(
        lifecycle_class="resource",
        labels={"thoughtmachine.created_by": "alice@example.com"},
    )
    result = _run(manager)

    assert result["created_by"] == "alice@example.com"
