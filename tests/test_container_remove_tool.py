"""Tests for ContainerRemoveTool (the container-removal tool).

No Docker daemon is required: ``_make_manager`` is patched so the tool never
constructs a real ``ContainerManager``. Covers:

- registration in ``tools.TOOL_CLASSES`` and the required ``container:use``
  entry category (inherited from ``_ContainerControlBase``; the legacy
  ``container:true`` requirement literal is refused by the vocab layer)
- the stable tool identifier follows the sibling container-tool convention
  (the class name, since these tools do not override the ``name`` ClassVar)
- ``execute()`` surfaces ``ContainerManager.remove()``'s dict verbatim as JSON
- the lifecycle-class ALLOW-list: ``ephemeral`` and ``persistent`` remove
  freely; ``resource``, ``service`` and unclassifiable classes are refused by
  the tool itself
- the live-occupant guard: a RUNNING container is only removable by the session
  that created it (an absent stamp fails closed); a stopped container is
  removable by any session in the workspace
- the removability PREDICATE is shared: what ``ContainerStatusTool`` publishes
  in ``removal_blocked_by`` / ``removable_by_session`` and what this tool does
  agree row by row, because both ask ``_removal_refusal``
- idempotent NotFound -> "removed"
- error results and RuntimeError failures are returned, never raised
- ``container_id_or_name`` is required
"""

import json
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from agent.config.defaults import WORKSPACE_ID_LABEL
from thoughtmachine.container_record.hook import CREATED_BY_LABEL
from tools import TOOL_CLASSES
from tools.container_control import ContainerRemoveTool, ContainerStatusTool
import tools.container_control as container_control


def _parse(result: str) -> dict:
    return json.loads(result)


def _manager(lifecycle_class="ephemeral", remove_result=None, workspace_id="ws-1",
             status="exited", created_by=None):
    """Build a MagicMock manager whose container classifies as given.

    The container is owned by this manager's workspace (its
    ``thoughtmachine.workspace_id`` label matches ``manager.workspace_id``), so
    the ownership check passes; foreign / unverifiable ownership is covered by
    tests/test_container_remove_scope.py.

    It is STOPPED by default: the live-occupant guard only constrains RUNNING
    containers, so a stopped one keeps these tests about the class allowance and
    the call plumbing. Running-container cases live in
    ``TestContainerRemoveToolLiveOccupant``.
    """
    manager = MagicMock()
    manager.workspace_id = workspace_id
    manager.class_of.return_value = lifecycle_class
    container = MagicMock()
    container.labels = {WORKSPACE_ID_LABEL: workspace_id}
    container.status = status
    if created_by is not None:
        container.labels[CREATED_BY_LABEL] = created_by
    manager.client.containers.get.return_value = container
    if remove_result is not None:
        manager.remove.return_value = remove_result
    return manager


class TestContainerRemoveToolRegistration:
    def test_registered_in_tool_classes(self):
        assert ContainerRemoveTool in TOOL_CLASSES

    def test_requires_container_category(self):
        # SUPERSEDED PIN: the requirement used to be the legacy
        # ``container:true`` spelling, which is now an unknown entry for
        # ``container`` (valid entries: use).  Entry-policy equivalent:
        # ``container:use``.
        assert "container:use" in ContainerRemoveTool.required_categories

    def test_stable_name_matches_sibling_convention(self):
        # Sibling container tools (Start/Stop/Status/...) expose their class
        # name as the tool identifier; ContainerRemoveTool must match.
        assert ContainerRemoveTool.tool_name() == "ContainerRemoveTool"
        assert ContainerRemoveTool.model_fields["tool"].default == "ContainerRemoveTool"
        assert ContainerRemoveTool(container_id_or_name="x").tool == "ContainerRemoveTool"


class TestContainerRemoveToolParameters:
    def test_container_id_or_name_is_required(self):
        with pytest.raises(ValidationError):
            ContainerRemoveTool()

    def test_workspace_id_defaults_to_none(self):
        tool = ContainerRemoveTool(container_id_or_name="abc123")
        assert tool.workspace_id is None

    def test_workspace_id_is_forwarded_to_make_manager(self):
        manager = _manager(
            remove_result={"status": "removed", "name": "tm-x"}, workspace_id="ws-9"
        )
        tool = ContainerRemoveTool(container_id_or_name="abc123", workspace_id="ws-9")
        with patch.object(
            ContainerRemoveTool, "_make_manager", return_value=manager
        ) as make_manager:
            _parse(tool.execute())
        make_manager.assert_called_once_with("ws-9")


class TestContainerRemoveToolExecute:
    def test_success_removed(self):
        manager = _manager(
            remove_result={"status": "removed", "container_id": "abc123"}
        )
        tool = ContainerRemoveTool(container_id_or_name="abc123")
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        manager.remove.assert_called_once_with("abc123", keep_record=False)
        assert result["success"] is True
        assert result["status"] == "removed"
        assert result["container_id"] == "abc123"
        assert "error" not in result

    def test_success_removed_with_name(self):
        manager = _manager(
            remove_result={
                "status": "removed", "container_id": "abc123", "name": "tm-x",
            }
        )
        tool = ContainerRemoveTool(container_id_or_name="abc123")
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        assert result["success"] is True
        assert result["name"] == "tm-x"

    def test_error_dict_surfaced_not_raised(self):
        manager = _manager(
            remove_result={
                "status": "error", "container_id": "abc123", "error": "boom",
            }
        )
        tool = ContainerRemoveTool(container_id_or_name="abc123")
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        assert result["success"] is False
        assert result["status"] == "error"
        assert result["error"] == "boom"
        assert result["container_id"] == "abc123"

    def test_runtime_error_surfaced_not_raised(self):
        tool = ContainerRemoveTool(container_id_or_name="abc123")
        with patch.object(
            ContainerRemoveTool,
            "_make_manager",
            side_effect=RuntimeError("Docker Python SDK not installed."),
        ):
            result = _parse(tool.execute())
        assert result["success"] is False
        assert "Docker Python SDK not installed." in result["error"]

    def test_unexpected_error_surfaced_not_raised(self):
        manager = _manager()
        manager.remove.side_effect = ValueError("kaboom")
        tool = ContainerRemoveTool(container_id_or_name="abc123")
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        assert result["success"] is False
        assert "kaboom" in result["error"]

    def test_missing_container_is_idempotent_removed(self):
        """Docker NotFound -> already removed; the manager is never called."""
        manager = _manager()
        manager.client.containers.get.side_effect = container_control.NotFound(
            "404 Client Error: No such container: abc123"
        )
        tool = ContainerRemoveTool(container_id_or_name="abc123")
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        assert result["success"] is True
        assert result["status"] == "removed"
        assert result["container_id"] == "abc123"
        manager.remove.assert_not_called()

    def test_container_lookup_failure_reports_error(self):
        manager = _manager()
        manager.client.containers.get.side_effect = RuntimeError("daemon down")
        tool = ContainerRemoveTool(container_id_or_name="abc123")
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        assert result["success"] is False
        assert result["status"] == "error"
        assert "daemon down" in result["error"]
        manager.remove.assert_not_called()


class TestContainerRemoveToolLifecycleGrain:
    def test_ephemeral_removes_freely(self):
        manager = _manager(
            lifecycle_class="ephemeral",
            remove_result={"status": "removed", "container_id": "abc123"},
        )
        tool = ContainerRemoveTool(
            container_id_or_name="abc123",
            session_permissions={"container": True},
        )
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        assert result["success"] is True
        assert result["status"] == "removed"

    def test_persistent_is_removed_for_agent_sessions(self):
        """INVERTED, not weakened: persistent removal is the agent's job now.

        The rule this test used to pin refused ``persistent`` to every agent
        session ("Persistent containers can only be removed by the operator."):
        a ``note`` can only be set at creation, so no later session could leave
        or read the signal that made removal safe. The operator ruled that
        stance out: a persistent container IS the workspace's property (it is
        ``ContainerManager.start``'s DEFAULT class), so a session in that
        workspace may remove it. What replaces the class refusal as the safety
        property is the live-occupant guard: ownership proves the workspace, not
        that no other session is using the container right now.
        """
        manager = _manager(
            lifecycle_class="persistent",
            remove_result={"status": "removed", "container_id": "abc123"},
        )
        tool = ContainerRemoveTool(
            container_id_or_name="abc123",
            session_permissions={"container": True},
        )
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        assert result["success"] is True
        assert result["status"] == "removed"
        manager.remove.assert_called_once_with("abc123", keep_record=False)

    def test_class_allowance_does_not_depend_on_session_permissions(self):
        """INVERTED, not weakened: the same fact, opposite polarity.

        The old test proved the refusal was CLASS-based (no session permission
        was consulted). The class decision is still the tool's alone -- an
        ALLOW-list rather than a deny-list -- so supplying no permissions
        changes nothing about it either way; the envelope is what gates a
        session (``test_envelope_is_the_session_gate``).
        """
        manager = _manager(
            lifecycle_class="persistent",
            remove_result={"status": "removed", "container_id": "abc123"},
        )
        tool = ContainerRemoveTool(container_id_or_name="abc123")  # no permissions
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        assert result["success"] is True
        assert result["status"] == "removed"
        manager.remove.assert_called_once_with("abc123", keep_record=False)

    def test_service_is_refused_by_the_allow_list(self):
        """``service`` is not on the allow-list: refused before any Docker verb."""
        manager = _manager(lifecycle_class="service")
        tool = ContainerRemoveTool(
            container_id_or_name="abc123",
            session_permissions={"container": True},
        )
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        assert result["success"] is False
        assert result["status"] == "refused"
        assert "'service'" in result["reason"]
        assert "cannot be removed from an agent session" in result["reason"]
        manager.remove.assert_not_called()

    def test_envelope_is_the_session_gate(self):
        """The hard session gate is the base category, not a per-class grain."""
        # SUPERSEDED PIN: ``container:true`` -> ``container:use``.
        assert ContainerRemoveTool.required_categories == ["container:use"]

    def test_resource_is_refused_by_the_allow_list(self):
        """Resource containers stay out of the agent's reach.

        The refusal now names the LAYER and the CLASS (an allow-list that omits
        ``resource``) instead of claiming an operator-only rule that no longer
        describes this tool.
        """
        from infra.container_manager import ContainerManager

        manager = _manager(lifecycle_class="resource")
        tool = ContainerRemoveTool(
            container_id_or_name="abc123",
            session_permissions={"container": True},
        )
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        assert result["success"] is False
        assert result["status"] == "refused"
        assert "'resource'" in result["reason"]
        assert "cannot be removed from an agent session" in result["reason"]
        assert "operator" not in result["reason"]
        manager.remove.assert_not_called()
        # ... and the funnel refuses it too, independently of the tool.
        assert (
            ContainerManager._agent_access_denial("resource")
            == "Resource container access denied"
        )

    def test_unknown_lifecycle_class_is_refused_by_the_tool(self):
        """INVERTED, not weakened: an allow-list refuses what it cannot name.

        The tool used to hand an unclassifiable container to the manager's
        funnel. Under an ALLOW-list a class the tool cannot read is not a class
        it may delete, so it refuses first (fail-closed by omission).
        """
        manager = _manager(lifecycle_class=None)
        tool = ContainerRemoveTool(container_id_or_name="abc123")
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        assert result["success"] is False
        assert result["status"] == "refused"
        assert "None" in result["reason"]
        manager.remove.assert_not_called()

    def test_unclassifiable_is_refused_by_the_tool_and_by_the_funnel(self):
        """INVERTED, not weakened: two independent refusals, one fact.

        The tool used to pass an unclassifiable container through and surface
        the funnel's refusal. Now the tool refuses it first, and the funnel's
        refusal is still there underneath.
        """
        from infra.container_manager import ContainerManager
        from security.admission_gate import REASON_UNKNOWN_LIFECYCLE_CLASS

        # The layer underneath refuses too (None has no lifecycle policy).
        assert (
            ContainerManager._agent_access_denial(None)
            == REASON_UNKNOWN_LIFECYCLE_CLASS
        )
        manager = _manager(
            lifecycle_class=None,
            remove_result={
                "status": "error",
                "container_id": "abc123",
                "error": REASON_UNKNOWN_LIFECYCLE_CLASS,
            },
        )
        tool = ContainerRemoveTool(container_id_or_name="abc123")
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        # The tool refused before any Docker verb; the funnel never ran.
        manager.remove.assert_not_called()
        assert result["success"] is False
        assert result["status"] == "refused"

    def test_class_of_failure_fails_closed(self):
        """INVERTED, not weakened: a failed classification is not a permission.

        The old rule tolerated an unreadable class and let the funnel decide.
        An allow-list cannot: if the class cannot be read, removal is refused.
        """
        manager = _manager(
            remove_result={"status": "removed", "container_id": "abc123"},
        )
        manager.class_of.side_effect = RuntimeError("classification failed")
        tool = ContainerRemoveTool(container_id_or_name="abc123")
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            result = _parse(tool.execute())
        assert result["success"] is False
        assert result["status"] == "refused"
        manager.remove.assert_not_called()


class TestContainerRemoveToolLiveOccupant:
    """Ownership proves the WORKSPACE; it does not prove nobody is using it.

    Workspace ownership (tests/test_container_remove_scope.py) stopped one
    workspace deleting another's container. It did not stop two sessions in the
    SAME workspace from deleting each other's live container -- and a running
    container can be another agent's in-flight work, where a delete has no undo.
    So a RUNNING container is removable only by the session that created it
    (the ``thoughtmachine.created_by`` stamp); a stopped one stays removable so
    a session can still clean up what another left behind.
    """

    @staticmethod
    def _run(manager, **kwargs):
        tool = ContainerRemoveTool(container_id_or_name="abc123", **kwargs)
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            return _parse(tool.execute())

    def test_running_container_created_by_this_session_is_removed(self):
        manager = _manager(
            lifecycle_class="persistent",
            remove_result={"status": "removed", "container_id": "abc123"},
            status="running",
            created_by="agent:session:sess-a",
        )
        result = self._run(manager, session_id="sess-a")

        assert result["success"] is True
        assert result["status"] == "removed"
        manager.remove.assert_called_once_with("abc123", keep_record=False)

    def test_running_container_of_another_session_is_refused(self):
        manager = _manager(
            lifecycle_class="persistent",
            status="running",
            created_by="agent:session:sess-b",
        )
        result = self._run(manager, session_id="sess-a")

        assert result["success"] is False
        assert result["status"] == "refused"
        assert "created by `agent:session:sess-b`" in result["reason"]
        assert "agent:session:sess-a" in result["reason"]
        manager.remove.assert_not_called()

    def test_refusal_says_refused_occupied_and_cannot_be_removed_now(self):
        """The refusal must describe the BLOCK, not defer to an operator.

        The reported failure was a message that said the container "can only be
        removed by the operator": it named a step that does not exist on this
        path, so the caller could not act on it. This pins the replacement
        wording -- refused / occupied by a live job / WHO owns it / the job
        itself / cannot be removed NOW -- and that "operator" is gone.
        """
        manager = _manager(
            lifecycle_class="persistent",
            status="running",
            created_by="agent:session:sess-b",
        )
        container = manager.client.containers.get.return_value
        container.attrs = {"State": {"Running": True, "Status": "running", "Pid": 4711}}
        container.labels[container_control.OCCUPANT_WORKER_LABEL] = "sess-b:w3"

        result = self._run(manager, session_id="sess-a")

        reason = result["reason"]
        assert result["success"] is False
        assert result["status"] == "refused"
        # (a) refused, (b) occupied by a live job, (e) cannot be removed now.
        assert "refused" in reason
        assert "occupied by a live job" in reason
        assert "cannot be removed now" in reason
        # (c) the owning session, both as the stamp and as the bare session id.
        assert "created by `agent:session:sess-b`" in reason
        assert "not by this session (`agent:session:sess-a`)" in reason
        # (d) the job itself, since it is reachable from the inspect payload.
        assert "4711" in reason
        assert "sess-b:w3" in reason
        # The lie that started this: nothing here waits for an operator.
        assert "operator" not in reason.lower()
        # The envelope carries the same facts machine-readably (additive keys).
        assert result["removal_blocked_by"] == "live_occupant"
        assert result["occupant_session_id"] == "sess-b"
        assert result["occupant_pid"] == 4711
        assert result["occupant_worker"] == "sess-b:w3"
        manager.remove.assert_not_called()

    def test_refusal_omits_occupant_fields_it_cannot_read(self):
        """Unknown occupant detail is OMITTED, never sent as ``null``."""
        # An operator stamp has no ``agent:session:`` suffix, so no session id
        # can be derived, and the mock carries no pid/worker.
        manager = _manager(status="running", created_by="alice")
        result = self._run(manager, session_id="sess-a")

        assert result["status"] == "refused"
        assert result["removal_blocked_by"] == "live_occupant"
        assert "occupant_session_id" not in result
        assert "occupant_pid" not in result
        assert "occupant_worker" not in result

    def test_running_container_stamped_by_an_operator_is_refused(self):
        """An operator stamp is not ``agent:session:<id>``: not this session."""
        manager = _manager(status="running", created_by="alice")
        result = self._run(manager, session_id="sess-a")

        assert result["status"] == "refused"
        assert "created by `alice`" in result["reason"]
        manager.remove.assert_not_called()

    def test_running_container_without_a_stamp_fails_closed(self):
        """No stamp => occupancy unverifiable => refuse (never assume ours)."""
        manager = _manager(status="running")  # no created_by label
        result = self._run(manager, session_id="sess-a")

        assert result["success"] is False
        assert result["status"] == "refused"
        assert "no creator stamp" in result["reason"]
        assert CREATED_BY_LABEL in result["reason"]
        manager.remove.assert_not_called()

    def test_running_container_without_a_session_id_fails_closed(self):
        """With no session id there is nothing to compare the stamp against."""
        manager = _manager(status="running", created_by="agent:session:sess-a")
        result = self._run(manager)  # session_id not injected

        assert result["status"] == "refused"
        assert "session's id is unknown" in result["reason"]
        manager.remove.assert_not_called()

    def test_paused_and_restarting_containers_count_as_live(self):
        """A frozen or restarting process is still somebody's live container."""
        for status in ("paused", "restarting"):
            manager = _manager(status=status, created_by="agent:session:sess-b")
            result = self._run(manager, session_id="sess-a")

            assert result["status"] == "refused", status
            manager.remove.assert_not_called()

    def test_stopped_container_of_another_session_is_removed(self):
        """A stopped container is occupied by nobody: clean-up stays possible."""
        manager = _manager(
            lifecycle_class="persistent",
            remove_result={"status": "removed", "container_id": "abc123"},
            status="exited",
            created_by="agent:session:sess-b",
        )
        result = self._run(manager, session_id="sess-a")

        assert result["success"] is True
        assert result["status"] == "removed"
        manager.remove.assert_called_once_with("abc123", keep_record=False)

    def test_unreadable_container_state_fails_closed(self):
        """Cannot tell live from dead => refuse; a kill has no undo."""
        manager = _manager(status=MagicMock(), created_by="agent:session:sess-a")
        manager.client.containers.get.return_value.attrs = {}
        result = self._run(manager, session_id="sess-a")

        assert result["status"] == "refused"
        assert "cannot verify whether the container is running" in result["reason"]
        manager.remove.assert_not_called()

    def test_state_falls_back_to_the_inspect_payload(self):
        """Objects that only carry ``attrs`` are still classified correctly."""
        manager = _manager(
            remove_result={"status": "removed", "container_id": "abc123"},
            status="",  # no usable ``status``
            created_by="agent:session:sess-a",
        )
        manager.client.containers.get.return_value.attrs = {"State": {"Running": True}}
        result = self._run(manager, session_id="sess-a")

        assert result["status"] == "removed"
        manager.remove.assert_called_once_with("abc123", keep_record=False)


# ---------------------------------------------------------------------------
# One predicate, two callers: the description and the removal must agree
# ---------------------------------------------------------------------------

#: ``(lifecycle_class, live status, creator stamp, session id, block code)``.
#: ``code is None`` means "this session may remove it".
AGREEMENT_CASES = [
    # The ALLOW-list: both classes may be removed freely when not live.
    ("ephemeral", "exited", None, "sess-a", None),
    ("persistent", "exited", None, "sess-a", None),
    # Live, but provably OURS.
    ("ephemeral", "running", "agent:session:sess-a", "sess-a", None),
    # Live and provably SOMEBODY ELSE'S.
    ("ephemeral", "running", "agent:session:sess-b", "sess-a",
     container_control.REMOVAL_BLOCKED_LIVE_OCCUPANT),
    # Live with no stamp: occupancy unverifiable, so not a pass.
    ("persistent", "running", None, "sess-a",
     container_control.REMOVAL_BLOCKED_UNVERIFIABLE_OCCUPANCY),
    # Live and no session id to compare the stamp against.
    ("ephemeral", "running", "agent:session:sess-a", None,
     container_control.REMOVAL_BLOCKED_UNVERIFIABLE_OCCUPANCY),
    # Classes the ALLOW-list omits, and a class that cannot be read at all.
    ("resource", "exited", None, "sess-a", "lifecycle_class:resource"),
    ("service", "exited", None, "sess-a", "lifecycle_class:service"),
    (None, "exited", None, "sess-a", "lifecycle_class:unclassified"),
]


class TestRemovalPredicateAgreement:
    """``removable_by_session`` is a VERDICT, and it must match the act.

    Both tools ask ``_removal_refusal``, so the description cannot advertise a
    removal the remover would refuse -- and a refusal cannot hide behind a
    cheerful description either. These tests pin that agreement row by row:
    the SAME manager mock drives both tools over the same container, and the
    described verdict is checked against the action the remover actually takes.
    """

    @staticmethod
    def _shared_manager(lifecycle_class, container_status, created_by):
        """A manager mock both tools can be driven on, for one container."""
        manager = _manager(
            lifecycle_class=lifecycle_class,
            remove_result={"status": "removed", "container_id": "abc123"},
            status=container_status,
            created_by=created_by,
        )
        # ContainerStatusTool reads these two: a non-"missing" status payload
        # (so the description is produced) and a JSON-serializable (absent)
        # unmet-session reason.
        manager.status.return_value = {
            "container_id": "abc123",
            "name": "tm-x",
            "status": "running",
            "uptime_seconds": 12,
            "memory_usage_bytes": 1024,
        }
        manager.unavailable_reason.return_value = None
        return manager

    @pytest.mark.parametrize(
        "lifecycle_class,container_status,created_by,session_id,code",
        AGREEMENT_CASES,
    )
    def test_describe_and_remove_agree(
        self, lifecycle_class, container_status, created_by, session_id, code
    ):
        manager = self._shared_manager(lifecycle_class, container_status, created_by)
        kwargs = {} if session_id is None else {"session_id": session_id}

        status_tool = ContainerStatusTool(container_id="abc123", **kwargs)
        with patch.object(ContainerStatusTool, "_make_manager", return_value=manager):
            described = _parse(status_tool.execute())
        assert described["success"] is True
        assert described["removal_blocked_by"] == code

        remove_tool = ContainerRemoveTool(container_id_or_name="abc123", **kwargs)
        with patch.object(ContainerRemoveTool, "_make_manager", return_value=manager):
            removed = _parse(remove_tool.execute())

        if code is None:
            assert described["removable_by_session"] is True
            assert described["grain_required_for_remove"] == "container:true"
            assert removed["status"] == "removed"
        else:
            # Never True when a removal is blocked; an UNVERIFIABLE block is
            # ``null`` ("cannot be established from here"), never a pass.
            assert described["removable_by_session"] is not True
            assert described["grain_required_for_remove"] is None
            assert removed["status"] == "refused"
