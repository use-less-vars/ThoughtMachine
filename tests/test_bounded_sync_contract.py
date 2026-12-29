"""Contract tests for the bounded-sync tool contract (Branch 3 Part B).

The contract: a tool the executor is allowed to WAIT for must be bounded, and
a call it is not allowed to wait for must be declared as such.  Concretely:

* every registered tool declares exactly one signal class
  (``bounded_sync`` / ``cooperative_long`` / ``async_job``) and an undeclared
  tool is a hard error, never a default;
* a bounded-sync call is abandoned at a wall-clock deadline and reports it by
  name (``failure_reason='tool_timeout'``);
* a container-category call that the session/workspace policy denies is
  refused FAST -- from the resolved grant, with the container manager's own
  wording, touching no container client;
* every error result the executor returns carries ``failure_reason``;
* the resource provisioning state machine is itself bounded.

RED on dev caccf9d9: none of the five mechanisms exists there.
"""
from __future__ import annotations

import ast
import importlib
import pathlib
import subprocess
import sys
import time

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SIGNAL_MODULE = "agent.core.tool_signal_classes"
EXECUTOR_MODULE = "agent.core.tool_executor"


def _signal_module():
    return importlib.import_module(SIGNAL_MODULE)


def _executor_module():
    return importlib.import_module(EXECUTOR_MODULE)


# ---------------------------------------------------------------------------
# 1. Denied container call: fast refusal, real wording, zero container client
# ---------------------------------------------------------------------------

def test_container_denied_refusal_is_fast_and_uses_the_real_wording(monkeypatch):
    """A denied container call is refused from the resolved grant alone."""
    denied_calls = []

    def _tripwire(*args, **kwargs):
        denied_calls.append((args, kwargs))
        raise AssertionError(
            "a container client was touched on a DENIED call -- the refusal "
            "must come from the resolved grant, not from a daemon round trip"
        )

    # Tripwires on every path a container call could take.  Missing optional
    # dependencies are skipped, not tolerated silently on the paths present.
    for module_name, attribute in (
        ("docker", "from_env"),
        ("docker", "DockerClient"),
    ):
        try:
            module = importlib.import_module(module_name)
        except Exception:
            continue
        if hasattr(module, attribute):
            monkeypatch.setattr(module, attribute, _tripwire, raising=True)
    monkeypatch.setattr(subprocess, "Popen", _tripwire, raising=True)
    monkeypatch.setattr(subprocess, "run", _tripwire, raising=True)

    refusal = _signal_module().container_denial_refusal(
        required_categories=["container:use"],
        effective={"container": False},
        session_permissions=None,
        workspace_id="ws-bounded-sync",
        session_id="sess-bounded-sync",
    )

    assert refusal is not None, "a denied container call was not refused"
    assert (
        "session/workspace policy denies container usage "
        "(effective container=False)" in refusal
    ), f"refusal does not carry the container manager's wording: {refusal!r}"
    assert denied_calls == [], f"container client touched: {denied_calls!r}"


# ---------------------------------------------------------------------------
# 2. A bounded-sync call is bounded, and names the timeout
# ---------------------------------------------------------------------------

def test_bounded_sync_tool_call_is_bounded_and_names_the_timeout(monkeypatch):
    """A slow bounded-sync tool is abandoned at the deadline, by name."""
    monkeypatch.setenv("TM_BOUNDED_SYNC_DEADLINE_SECONDS", "0.1")

    executor_module = _executor_module()
    signal_module = _signal_module()

    class _SlowDaemonTool:
        name = "container_status"
        signal_class = signal_module.BOUNDED_SYNC

        def execute(self):  # noqa: D102 - test double
            time.sleep(30)
            return "never"

    executor = object.__new__(executor_module.ToolExecutor)
    started = time.monotonic()
    with pytest.raises(executor_module.ToolDeadlineExceeded) as excinfo:
        executor._run_under_signal_class(
            _SlowDaemonTool(), _SlowDaemonTool, "container_status"
        )
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, f"the deadline did not bound the call: {elapsed:.1f}s"
    assert excinfo.value.failure_reason == "tool_timeout"
    assert "container_status" in str(excinfo.value)


# ---------------------------------------------------------------------------
# 3. Static parity: every registered tool declares a signal class
# ---------------------------------------------------------------------------

def test_every_registered_tool_declares_a_signal_class():
    """The table covers the LIVE registry, and the check is not vacuous."""
    from tools import iter_tool_classes

    signal_module = _signal_module()
    classes = iter_tool_classes()

    # Guard against a vacuous pass: an unpopulated registry would make the
    # parity loop below trivially true.  MCP tools register lazily, so the
    # count is asserted as a floor, never as an exact number.
    assert len(classes) >= 40, (
        f"the tool registry looks unpopulated ({len(classes)} classes): the "
        "parity check below would be vacuous"
    )
    registered_names = {cls.__name__ for cls in classes}
    for required in ("FileEditor", "DockerCodeRunner", "GitReadTool", "HostBashTool"):
        assert required in registered_names, (
            f"{required} is missing from the registry: the parity check would "
            "be vacuous"
        )

    unclassified = signal_module.unclassified_tool_names(classes)
    assert not unclassified, (
        "tools with no declared signal class: " + ", ".join(sorted(unclassified))
    )

    # Parity is TWO-WAY.  The check above is registry -> table only, so a
    # table key naming a tool the registry no longer registers would pass it:
    # a renamed or deleted tool leaves its signal class behind, and the table
    # silently classifies something that does not exist.  Assert the reverse
    # direction here, guarded so an empty table cannot make it vacuous.
    assert signal_module.SIGNAL_CLASS_TABLE, (
        "SIGNAL_CLASS_TABLE is empty: the stale-key check below would be vacuous"
    )
    stale_keys = set(signal_module.SIGNAL_CLASS_TABLE) - registered_names
    assert not stale_keys, (
        "SIGNAL_CLASS_TABLE keys that name no registered tool: "
        + ", ".join(sorted(stale_keys))
    )

    # The classes that motivate the contract are classified the way the
    # contract requires -- the Docker-daemon tools are BOUNDED, and the
    # tools that own their own cancellation are not.
    for name in ("DockerCodeRunner", "ContainerStartTool", "ContainerLogsTool"):
        assert signal_module.SIGNAL_CLASS_TABLE[name] == signal_module.BOUNDED_SYNC
    for name in ("GitReadTool", "GitWriteTool", "FileEditor"):
        assert signal_module.SIGNAL_CLASS_TABLE[name] == signal_module.BOUNDED_SYNC
    for name in ("HostBashTool", "Sleep", "WaitSignalTool", "Worker"):
        assert (
            signal_module.SIGNAL_CLASS_TABLE[name]
            == signal_module.COOPERATIVE_LONG
        )
    for name in ("HostSolverTool", "SignalPublishTool"):
        assert signal_module.SIGNAL_CLASS_TABLE[name] == signal_module.ASYNC_JOB


# ---------------------------------------------------------------------------
# 4. Guard of the guard: an unclassified tool really does fail parity
# ---------------------------------------------------------------------------

def test_parity_check_rejects_an_unclassified_tool():
    """A new tool that declares nothing must be rejected, not defaulted."""
    signal_module = _signal_module()

    class _PretendNewTool:
        name = "pretend_new_tool"

    with pytest.raises(signal_module.UnclassifiedToolError):
        signal_module.signal_class_for(_PretendNewTool)

    unclassified = signal_module.unclassified_tool_names([_PretendNewTool])
    assert unclassified == ["_PretendNewTool"], (
        f"the parity check let an unclassified tool through: {unclassified!r}"
    )


# ---------------------------------------------------------------------------
# 5. Every error result carries failure_reason
# ---------------------------------------------------------------------------

def _documented_reason(node, known_exceptions, handler=None):
    """True when *node* is a ``failure_reason`` guaranteed to be non-empty.

    Two shapes are accepted, and ONLY two:

    1. a non-empty string literal -- the common case;
    2. ``<x>.failure_reason`` where ``<x>`` is EITHER an exception class of
       ``agent.core.tool_signal_classes`` OR the variable bound by the
       ``except <Exc> as <x>`` clause the ``return`` sits in, and that class's
       own ``failure_reason`` is a non-empty string.  ``tool_executor.py``
       returns the reason CARRIED BY the exception it just caught, which is a
       stronger statement than a copied literal (a subclass may override it);
       a static walk cannot see an attribute's value, so it is asserted on the
       class instead.

    WHY THIS CHECK WAS NARROWED (host run, 2 failed / 4 passed): the first
    version demanded a string LITERAL, which flagged the ``ToolDeadlineExceeded``
    and ``UnclassifiedToolError`` returns even though both DO carry a reason.
    The contract is "every error result carries a failure_reason", not "every
    reason is spelled inline".  Nothing else was relaxed: a missing
    ``failure_reason``, an empty string, and any other expression still fail.
    """
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and bool(node.value)
    if (
        isinstance(node, ast.Attribute)
        and node.attr == "failure_reason"
        and isinstance(node.value, ast.Name)
    ):
        declared = known_exceptions.get(node.value.id)
        if isinstance(declared, str) and declared:
            return True
        # A caught exception variable, e.g. ``except ToolDeadlineExceeded as e:``
        if handler is not None and handler.name == node.value.id:
            caught = handler.type
            if isinstance(caught, ast.Name):
                declared = known_exceptions.get(caught.id)
                return isinstance(declared, str) and bool(declared)
        return False
    return False


def test_every_error_return_carries_a_failure_reason():
    """Static: no ``success: False`` result may be returned without a reason."""
    source = (REPO_ROOT / "agent" / "core" / "tool_executor.py").read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)

    signal_module = _signal_module()
    known_exceptions = {}
    for attr in dir(signal_module):
        candidate = getattr(signal_module, attr)
        if isinstance(candidate, type) and issubclass(candidate, BaseException):
            known_exceptions[attr] = getattr(candidate, "failure_reason", None)

    # Which ``except`` clause does a given ``return`` sit in?  Needed to
    # resolve the caught exception variable in ``e.failure_reason``.
    handler_for = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            for inner in ast.walk(node):
                handler_for[id(inner)] = node

    error_returns = 0
    offenders = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Return) and isinstance(node.value, ast.Dict)):
            continue
        pairs = {}
        for key, value in zip(node.value.keys, node.value.values):
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                pairs[key.value] = value
        success = pairs.get("success")
        if not (isinstance(success, ast.Constant) and success.value is False):
            continue
        error_returns += 1
        failure_reason = pairs.get("failure_reason")
        if not _documented_reason(
            failure_reason, known_exceptions, handler_for.get(id(node))
        ):
            offenders.append(f"tool_executor.py:{node.lineno}")

    assert error_returns > 0, "no error return found: the check would be vacuous"
    assert not offenders, (
        "error results returned WITHOUT a failure_reason: " + ", ".join(offenders)
    )


# ---------------------------------------------------------------------------
# 6. Resource provisioning is itself bounded
# ---------------------------------------------------------------------------

def test_ensure_resource_is_bounded(monkeypatch):
    """An unbounded provisioning state machine must not hold the executor."""
    rcm = importlib.import_module("infra.resource_container_manager")

    def _slow_unbounded(self, name):
        time.sleep(30)
        return {"mode": "containerized"}

    monkeypatch.setattr(
        rcm.ResourceContainerManager,
        "_ensure_resource_unbounded",
        _slow_unbounded,
        raising=True,
    )

    manager = object.__new__(rcm.ResourceContainerManager)
    started = time.monotonic()
    result = manager.ensure_resource("git", timeout_seconds=0.1)
    elapsed = time.monotonic() - started

    assert elapsed < 5.0, f"ensure_resource blocked for {elapsed:.1f}s -- not bounded"
    assert result["mode"] == "unavailable", (
        f"a provisioning timeout must be fail-closed, got {result!r}"
    )
    assert result["failure_reason"] == "provisioning_timeout"
