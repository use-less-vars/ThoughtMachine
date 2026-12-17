"""Item 15 pins: a verification must never silently run against NOTHING, nor
against the WRONG directory.

Measured facts this file pins (no Docker daemon needed -- the container layer is
faked exactly the way ``tests/test_worktree_root_binding.py`` fakes it):

A. ``working_dir`` is NOT ignored.  ``DockerCodeRunner.execute()`` builds the
   absolute container path (``tools/docker_code_runner.py:320-345``), passes it
   as ``workdir=workdir`` to ``manager.exec`` (``:453-458``) and
   ``ContainerManager.exec`` forwards it into the docker SDK call as
   ``exec_kwargs["workdir"]`` -> ``container.exec_run(..., workdir=workdir)``
   (``infra/container_manager.py:2686-2691`` -> ``:2812``).
   What WAS a lie: the tool has no ``workdir`` field (it is ``working_dir``), and
   the pydantic model is ``extra="forbid"`` (``tools/base.py:46``), so a caller
   writing ``DockerCodeRunner(workdir="sub", ...)`` gets a loud ValidationError
   rather than a silently dropped kwarg.  Pinned below so it stays loud.

B. ``script`` DID shadow ``command`` when it was EMPTY.  The old dispatch was
   ``if self.script is not None:`` (now ``_script_is_present()``): a
   ``script=''``/``'   '`` was "not None", so ``_prepare_script_command`` wrote
   an EMPTY script file and ran it -- exit code 0, no output, a silent no-op
   that read as a passing verification, with the real ``command`` never run.
   Fixed: a blank script is ABSENT (``_script_is_present``), and with neither
   field carrying a non-blank value the model validator REFUSES at construction
   time instead of accepting a no-op.
"""

import inspect
import json

import pytest
from pydantic import ValidationError


# ---------------------------------------------------------------------------
# Reused fake harness (same shape as tests/test_worktree_root_binding.py:322)
# ---------------------------------------------------------------------------


class _FakeContainerManager:
    """Records what DockerCodeRunner asks the manager to do."""

    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.exec_calls = []
        _FakeContainerManager.instances.append(self)

    def start(self, **kwargs):
        return {"id": "fake-container"}

    def exec(self, container_id, **kwargs):
        self.exec_calls.append(kwargs)
        return {"stdout": "hi\n", "stderr": "", "exit_code": 0}

    def stop(self, container_id):
        return None

    def build_image(self, tag=None):
        return None


@pytest.fixture()
def fake_manager(monkeypatch, tmp_path):
    from tools import docker_code_runner as module

    _FakeContainerManager.instances = []
    monkeypatch.setattr(module, "ContainerManager", _FakeContainerManager)
    monkeypatch.setattr(module, "DOCKER_AVAILABLE", True)
    monkeypatch.setattr(module, "audit_event", lambda *a, **k: None, raising=False)
    monkeypatch.setattr(
        module.DockerCodeRunner,
        "_resolve_registry_workspace",
        lambda self: str(tmp_path),
    )
    return _FakeContainerManager


def _dcr():
    from tools.docker_code_runner import DockerCodeRunner

    return DockerCodeRunner


# ---------------------------------------------------------------------------
# B. a blank script must NOT shadow `command`
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("blank_script", ["", "   ", "\n\t "])
def test_blank_script_does_not_shadow_command(fake_manager, blank_script):
    """script='' / '   ' + command='echo hi' -> the COMMAND runs, and succeeds.

    Before the fix this produced a heredoc that wrote an empty script file and
    ran it: exit 0 with no output -- a silent no-op that never ran 'echo hi'.
    """
    runner = _dcr()(command="echo hi", script=blank_script)
    payload = json.loads(runner.execute())

    assert payload["success"] is True, payload
    manager = fake_manager.instances[-1]
    actual_command = manager.exec_calls[-1]["command"]
    # The command handed to exec is the command, substituted -- not a heredoc.
    assert actual_command == "echo hi", actual_command
    assert "script_" not in actual_command, actual_command
    # And the reported command is the same one that ran.
    assert payload["command"] == "echo hi"


def test_non_blank_script_still_takes_precedence(fake_manager):
    """The documented precedence is preserved for a REAL script."""
    runner = _dcr()(command="echo ignored", script="echo from-script")
    payload = json.loads(runner.execute())

    assert payload["success"] is True, payload
    manager = fake_manager.instances[-1]
    actual_command = manager.exec_calls[-1]["command"]
    assert "echo from-script" in actual_command
    assert "echo ignored" not in actual_command


@pytest.mark.parametrize(
    "kwargs",
    [
        {},                          # both missing
        {"command": "", "script": ""},          # both empty
        {"command": "   ", "script": " \n\t "},  # both whitespace
        {"command": ""},
        {"script": "   "},
        {"command": None, "script": None},
    ],
)
def test_no_runnable_command_or_script_is_refused(kwargs):
    """Nothing to run is a LOUD ValidationError naming BOTH fields.

    It used to be accepted: ``DockerCodeRunner(script='')`` validated fine and
    then silently executed an empty script.
    """
    with pytest.raises(ValidationError) as excinfo:
        _dcr()(**kwargs)

    text = str(excinfo.value)
    assert "command" in text, text
    assert "script" in text, text
    assert "nothing to run" in text or "non-blank" in text, text


def test_blank_command_with_real_script_is_accepted(fake_manager):
    """A blank command does not veto a real script."""
    payload = json.loads(
        _dcr()(command="   ", script="echo from-script").execute()
    )
    assert payload["success"] is True, payload


# ---------------------------------------------------------------------------
# A. working_dir -> the workdir that actually reaches manager.exec
# ---------------------------------------------------------------------------


def test_relative_working_dir_becomes_workspace_subdir(fake_manager):
    """working_dir='sub' -> exec receives workdir='/workspace/sub'."""
    payload = json.loads(_dcr()(command="pwd", working_dir="sub").execute())

    assert payload["success"] is True, payload
    assert fake_manager.instances[-1].exec_calls[-1]["workdir"] == "/workspace/sub"


def test_absolute_working_dir_under_workspace_is_accepted(fake_manager):
    """The absolute form under /workspace is accepted verbatim."""
    payload = json.loads(
        _dcr()(command="pwd", working_dir="/workspace/sub").execute()
    )

    assert payload["success"] is True, payload
    assert fake_manager.instances[-1].exec_calls[-1]["workdir"] == "/workspace/sub"


def test_default_working_dir_is_the_workspace_root(fake_manager):
    payload = json.loads(_dcr()(command="pwd").execute())

    assert payload["success"] is True, payload
    assert fake_manager.instances[-1].exec_calls[-1]["workdir"] == "/workspace"


@pytest.mark.parametrize("bad", ["..", "../etc", "sub/../../etc"])
def test_traversal_working_dir_is_refused(fake_manager, bad):
    payload = json.loads(_dcr()(command="pwd", working_dir=bad).execute())

    assert payload["success"] is False, payload
    assert payload["error"] == f"working_dir '{bad}' must not traverse upwards."
    # Refused BEFORE any manager is constructed: nothing was started.
    assert fake_manager.instances == []


def test_absolute_working_dir_outside_workspace_is_refused(fake_manager):
    payload = json.loads(_dcr()(command="pwd", working_dir="/etc").execute())

    assert payload["success"] is False, payload
    assert payload["error"] == (
        "working_dir '/etc' absolute path must be under /workspace."
    )
    assert fake_manager.instances == []


def test_workspace_placeholder_substitution_still_works(fake_manager):
    """The {workspace} substitution must stay intact alongside working_dir."""
    payload = json.loads(
        _dcr()(command="ls {workspace}", working_dir="sub").execute()
    )

    assert payload["success"] is True, payload
    call = fake_manager.instances[-1].exec_calls[-1]
    assert call["command"] == "ls /workspace"
    assert call["workdir"] == "/workspace/sub"


def test_unknown_workdir_kwarg_is_refused_not_silently_dropped():
    """The field is `working_dir`; `workdir=` must FAIL LOUD, never no-op.

    ``ToolBase.model_config`` is ``extra='forbid'`` (``tools/base.py:46``), so
    the misspelling raises instead of being silently dropped -- a dropped kwarg
    would run the verification in the WRONG directory while looking correct.
    """
    with pytest.raises(ValidationError) as excinfo:
        _dcr()(workdir="sub", command="pwd")

    assert "workdir" in str(excinfo.value)
    assert "extra_forbidden" in str(excinfo.value)


# ---------------------------------------------------------------------------
# A (cont.). the workdir reaches the docker exec invocation
# ---------------------------------------------------------------------------


def test_container_manager_exec_forwards_workdir_to_exec_run():
    """Pin the forwarding layer: manager.exec -> container.exec_run(workdir=).

    Nothing was changed here -- measurement showed the chain is already
    intact -- but the pin keeps it that way: if ``exec`` ever stopped passing
    the workdir through, ``DockerCodeRunner(working_dir=...)`` would run in
    /workspace while still reporting success.
    """
    from infra.container_manager import ContainerManager

    source = inspect.getsource(ContainerManager.exec)

    # the exec kwargs dict carries the workdir...
    assert '"workdir": workdir,' in source
    # ...and the SDK call is handed it.
    assert "workdir=workdir," in source
    # The signature still accepts the ``workdir=`` kwarg the tool passes.
    assert (
        inspect.signature(ContainerManager.exec).parameters["workdir"].default
        == "/workspace"
    )
