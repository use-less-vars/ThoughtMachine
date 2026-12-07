"""The interrupted-exec payload must survive the TOOL boundary intact.

``ContainerManager.exec`` already answers a cancelled/paused turn with an honest
payload: ``reason``, the manager's own verdict in ``note`` and -- when a kill was
issued -- the ``kill`` receipt that backs it up (``killed``, ``method``, ``pid``,
``survivors``...).  Both exec-facing tools used to THROW THAT AWAY: they rebuilt
the result from a fixed template and substituted a constant sentence ("the
process inside the container was NOT killed and may still be running"), so the
receipt and the verdict never reached the caller.  The constant then contradicted
the very payload it was printed beside.

What these tests pin, on BOTH surfaces (``ContainerExecTool`` and
``DockerCodeRunner``), with fakes only -- no Docker, no real manager:

  * a kill receipt with ``killed: True`` travels UNCHANGED and the text says the
    command WAS killed;
  * a DEADLINE receipt keeps its ABSENCE of ``survivors`` -- the tool must not
    invent ``[]`` (which would assert nothing survived) or ``None``, and its text
    keeps the "death was NOT confirmed" wording;
  * the old constant sentence still exists, but ONLY as the fallback for a
    payload that carries no verdict at all;
  * ``ContainerExecTool``'s documented keys are all still present.
"""

from __future__ import annotations

import json

import pytest

import tools.container_control as container_control


#: The retired constant.  It is now a FALLBACK only: reached when the manager
#: hands back no verdict of its own, never in place of one.
_FALLBACK_SENTENCE = (
    "Turn was cancelled while waiting for the command. The process inside the "
    "container was NOT killed and may still be running."
)

#: A real kill: evidence that the payload died.
_KILL_RECEIPT = {
    "killed": True,
    "method": "pidfile+tree",
    "pid": 4242,
    "signalled": [4242],
    "final_state": "Z",
    "survivors": [],
    "reaped": False,
    "token": "tok-abc123",
}

#: A DEADLINE: the killer gave up waiting, so there is NO survivor evidence at
#: all -- the key is absent, deliberately.
_DEADLINE_RECEIPT = {
    "killed": False,
    "method": "pidfile+tree",
    "token": "tok-abc123",
    "reason": "deadline exceeded after 5s",
}

_NO_NOTE = object()
_NO_KILL = object()


def _manager_payload(note=_NO_NOTE, kill=_NO_KILL, reason="stopped_by_operator"):
    """The shape ``ContainerManager.exec`` returns for an interrupted wait."""
    payload = {
        "status": "interrupted",
        "interrupted": True,
        "reason": reason,
        "exec": "container_exec",
        "container_id": "c1",
        "command": "sleep 30",
        "elapsed": 0.4,
        "exit_code": None,
        "stdout": "",
        "stderr": "",
    }
    if note is not _NO_NOTE:
        payload["note"] = note
    if kill is not _NO_KILL:
        payload["kill"] = kill
    return payload


def _run_container_exec_tool(monkeypatch, payload):
    """Drive ``ContainerExecTool.execute`` against a fixed manager payload."""

    class _Manager:
        def exec(self, container_id, **kwargs):
            return payload

    monkeypatch.setattr(
        container_control.ContainerExecTool,
        "_make_manager",
        lambda self: _Manager(),
    )
    tool = container_control.ContainerExecTool(container_id="c1", command="sleep 30")
    return json.loads(tool.execute())


def _run_docker_code_runner(monkeypatch, tmp_path, payload):
    """Drive ``DockerCodeRunner.execute`` against a fixed manager payload."""
    import tools.docker_code_runner as dcr

    class _Manager:
        def __init__(self, **kwargs):
            pass

        def start(self, **kwargs):
            return {"id": "c1", "status": "created"}

        def exec(self, container_id, **kwargs):
            return payload

        def stop(self, container_id):
            return None

        def remove(self, container_id):
            return None

    monkeypatch.setattr(dcr, "DOCKER_AVAILABLE", True)
    monkeypatch.setattr(dcr, "ContainerManager", lambda **kwargs: _Manager())
    monkeypatch.setattr(dcr, "audit_event", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(
        dcr.DockerCodeRunner, "_resolve_registry_workspace", lambda self: str(tmp_path)
    )
    return json.loads(dcr.DockerCodeRunner(command="echo hi").execute())


def _run_surface(surface, monkeypatch, tmp_path, payload):
    if surface == "container_exec_tool":
        return _run_container_exec_tool(monkeypatch, payload)
    return _run_docker_code_runner(monkeypatch, tmp_path, payload)


_SURFACES = ["container_exec_tool", "docker_code_runner"]


# ---------------------------------------------------------------------------
# A real kill must reach the caller, with text that agrees with it
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("surface", _SURFACES)
def test_kill_receipt_is_surfaced_unchanged_and_text_agrees(
    surface, monkeypatch, tmp_path
):
    note = (
        "The command WAS killed inside the container (method=pidfile+tree, "
        "pid=4242); the 'kill' receipt on this result carries the evidence."
    )
    payload = _run_surface(
        surface, monkeypatch, tmp_path,
        _manager_payload(note=note, kill=dict(_KILL_RECEIPT)),
    )

    # The receipt travels verbatim -- every field, under the same key name.
    assert payload["kill"] == _KILL_RECEIPT
    # And the text beside it cannot contradict it.
    assert "NOT killed" not in payload["error"]
    assert "WAS killed" in payload["error"]
    assert payload["error"] != _FALLBACK_SENTENCE


# ---------------------------------------------------------------------------
# A deadline must keep its ABSENCE of evidence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("surface", _SURFACES)
def test_deadline_receipt_does_not_invent_survivors(
    surface, monkeypatch, tmp_path
):
    note = (
        "The kill was ATTEMPTED and death was NOT confirmed (deadline exceeded "
        "after 5s): the process may still be running."
    )
    payload = _run_surface(
        surface, monkeypatch, tmp_path,
        _manager_payload(note=note, kill=dict(_DEADLINE_RECEIPT)),
    )

    # Unchanged, which includes the deliberately missing ``survivors`` key: an
    # empty list would assert that nothing survived, and a deadline is exactly
    # the case where there is no such evidence.
    assert payload["kill"] == _DEADLINE_RECEIPT
    assert "survivors" not in payload["kill"]
    assert payload["kill"]["reason"].startswith("deadline exceeded")
    # The verdict is still the manager's, not the retired constant.
    assert "death was NOT confirmed" in payload["error"]
    assert payload["error"] != _FALLBACK_SENTENCE


# ---------------------------------------------------------------------------
# The constant survives -- as a FALLBACK, for a payload with no verdict
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("surface", _SURFACES)
def test_verdictless_payload_still_gets_the_fallback_sentence(
    surface, monkeypatch, tmp_path
):
    payload = _run_surface(surface, monkeypatch, tmp_path, _manager_payload())

    assert payload["error"] == _FALLBACK_SENTENCE
    # No kill was attempted, so no receipt is claimed.
    assert "kill" not in payload


# ---------------------------------------------------------------------------
# The fix must not drop ContainerExecTool's documented keys
# ---------------------------------------------------------------------------


def test_container_exec_tool_keeps_its_documented_keys(monkeypatch):
    note = "The command WAS killed inside the container (method=pidfile+tree)."
    payload = _run_container_exec_tool(
        monkeypatch, _manager_payload(note=note, kill=dict(_KILL_RECEIPT))
    )

    for key in (
        "success", "status", "interrupted", "exit_code", "reason", "stdout",
        "stderr", "command", "duration", "timed_out", "error",
    ):
        assert key in payload, key
    assert payload["success"] is False
    assert payload["status"] == "interrupted"
    assert payload["interrupted"] is True
    assert payload["exit_code"] is None
    assert payload["timed_out"] is False
    assert payload["reason"] == "stopped_by_operator"
    assert payload["command"] == "sleep 30"
