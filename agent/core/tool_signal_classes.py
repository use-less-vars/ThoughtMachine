"""Signal classes for the bounded-sync tool contract (Branch 3 Part B).

Every tool the executor can run belongs to EXACTLY ONE signal class, and the
class is what tells the executor how long it may wait for the call:

``bounded_sync``
    The tool is contractually synchronous: it does its work and returns, so
    the executor may stop WAITING for it at a wall-clock deadline.  Every
    Docker-daemon tool is in here even though the daemon call itself carries
    no deadline of its own -- that is the point of the class, not an exception
    to it: the executor's deadline is the bound.
``cooperative_long``
    The tool owns its cancellation (a stop token, a wait cursor, a cooperative
    pause).  The executor runs it INLINE and never abandons it.
``async_job``
    The tool starts or signals background work and returns a handle.  Run
    inline; the handle, not the call, is the thing with a lifetime.

There is NO DEFAULT.  A tool class that neither declares a contract
``signal_class`` ClassVar (one of the three names below) nor has an entry in
the table below is UNCLASSIFIED:
``signal_class_for`` raises :class:`UnclassifiedToolError`, and
``tests/test_bounded_sync_contract.py`` fails, so a newly registered tool
cannot silently inherit "the executor will wait forever for me".

The deadline is a WAITER-side bound, not a syscall interrupt.  Python cannot
kill a thread, so an expired call is ABANDONED on a daemon thread, not
stopped; the residual is documented in the PR body.
"""
from __future__ import annotations

import os
from typing import Any, Dict, Iterable, List, Optional

BOUNDED_SYNC = "bounded_sync"
COOPERATIVE_LONG = "cooperative_long"
ASYNC_JOB = "async_job"

SIGNAL_CLASSES = (BOUNDED_SYNC, COOPERATIVE_LONG, ASYNC_JOB)

#: Wall-clock ceiling for ONE bounded-sync tool call, in seconds.
DEFAULT_BOUNDED_SYNC_DEADLINE_SECONDS = 120.0
#: Operator override for the ceiling above (a float, in seconds).
DEADLINE_ENV_VAR = "TM_BOUNDED_SYNC_DEADLINE_SECONDS"

#: The canonical wording for a policy-denied container, kept byte-identical to
#: ``infra.resource_container_manager._container_policy_denied`` so the refusal
#: the agent reads cannot drift from the refusal the resource layer raises.
FALLBACK_CONTAINER_DENIED_DETAIL = (
    "session/workspace policy denies container usage (effective container=False)"
)

# Keyed on the registered tool class ``__name__`` -- the same key
# ``tools.get_tool_class`` uses, because that is what the registry enumerates.
_BOUNDED_SYNC_TOOL_CLASS_NAMES = frozenset({
    "FileEditor",
    "ReadFile",
    "ReadFileTool",
    "FilePreviewTool",
    "DirectoryTreeTool",
    "GlobTool",
    "FileSearchTool",
    "ApplyEdits",
    "CodeModifier",
    "RefactorTool",
    "SearchCodebaseTool",
    "DateTimeTool",
    "DirectoryCreator",
    "FieldViewer",
    "FileMover",
    "FileSummaryTool",
    "DockerCodeRunner",
    "VisualTool",
    "ViewImageTool",
    "ContainerStartTool",
    "ContainerExecTool",
    "ContainerStopTool",
    "ContainerRestartTool",
    "ContainerRemoveTool",
    "ContainerStatusTool",
    "ContainerListTool",
    "ContainerBuildTool",
    "ContainerLogsTool",
    "CiReadTool",
    "GitReadTool",
    "GitWriteTool",
    "KnowledgeBaseTool",
    "ProgressReport",
    "Respond",
    "SummarizeTool",
    "Thought",
    "CheckSystem",
    "WorkingDocument",
})

_COOPERATIVE_LONG_TOOL_CLASS_NAMES = frozenset({
    "HostBashTool",
    "ResourceCallTool",
    "Sleep",
    "WaitSignalTool",
    "Worker",
})

_ASYNC_JOB_TOOL_CLASS_NAMES = frozenset({
    "HostSolverTool",
    "SignalPublishTool",
})


def _build_table() -> Dict[str, str]:
    table: Dict[str, str] = {}
    for signal_class, names in (
        (BOUNDED_SYNC, _BOUNDED_SYNC_TOOL_CLASS_NAMES),
        (COOPERATIVE_LONG, _COOPERATIVE_LONG_TOOL_CLASS_NAMES),
        (ASYNC_JOB, _ASYNC_JOB_TOOL_CLASS_NAMES),
    ):
        for name in names:
            if name in table:
                raise RuntimeError(
                    f"tool {name!r} is declared in two signal classes: "
                    f"{table[name]!r} and {signal_class!r}"
                )
            table[name] = signal_class
    return table


#: declared-class-name -> signal class.  Exposed for tests/diagnostics.
SIGNAL_CLASS_TABLE: Dict[str, str] = _build_table()


class UnclassifiedToolError(RuntimeError):
    """Raised when a tool class declares no signal class.  Fail closed."""

    failure_reason = "unclassified_tool"


class ToolDeadlineExceeded(RuntimeError):
    """A bounded-sync tool call outlived its deadline and was abandoned."""

    failure_reason = "tool_timeout"

    def __init__(self, tool_name: str, deadline_seconds: float) -> None:
        self.tool_name = tool_name
        self.deadline_seconds = deadline_seconds
        super().__init__(
            f"{tool_name} exceeded its bounded-sync deadline of "
            f"{deadline_seconds:g}s and was abandoned; container or resource "
            f"state may still be pending"
        )


def bounded_sync_deadline_seconds() -> float:
    """The wall-clock ceiling for one bounded-sync call, in seconds.

    Read on every call so an operator (and a test) can set it with
    ``TM_BOUNDED_SYNC_DEADLINE_SECONDS`` without re-importing.  An unreadable
    or non-positive value falls back to the default: the bound must never
    degrade into "wait zero" or "wait forever".
    """
    raw = os.environ.get(DEADLINE_ENV_VAR)
    if not raw or not raw.strip():
        return DEFAULT_BOUNDED_SYNC_DEADLINE_SECONDS
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_BOUNDED_SYNC_DEADLINE_SECONDS
    if value <= 0:
        return DEFAULT_BOUNDED_SYNC_DEADLINE_SECONDS
    return value


def signal_class_for(tool_class: Any) -> str:
    """The signal class of *tool_class*, or raise :class:`UnclassifiedToolError`.

    A class may declare its own contract class as a ``signal_class`` ClassVar;
    otherwise it must appear in :data:`SIGNAL_CLASS_TABLE`.  A declared value
    that is NOT one of :data:`SIGNAL_CLASSES` is read as a foreign vocabulary
    (see the comment below), never as a contract class.  Nothing is inferred:
    a tool in neither place is a hard error, not a default.
    """
    name = getattr(tool_class, "__name__", None) or getattr(
        tool_class, "name", None
    ) or repr(tool_class)
    declared: Optional[str] = getattr(tool_class, "signal_class", None)
    if declared in SIGNAL_CLASSES:
        return declared
    # A ``signal_class`` ClassVar OUTSIDE SIGNAL_CLASSES belongs to another
    # vocabulary and is left alone rather than coerced.  HostBashTool declares
    # ``signal_class = "pollable"`` for the pause-wiring guard
    # (tests/test_signals_pollable_declaration_guard.py) -- a statement about
    # who may cancel it, not about who owns the wait.  Rewriting it here would
    # break that guard's vocabulary, so the contract table decides instead;
    # a tool in NEITHER is still unclassified and still fails closed.
    registered = SIGNAL_CLASS_TABLE.get(name)
    if registered is None:
        raise UnclassifiedToolError(
            f"{name}: no signal class declared (declare a signal_class "
            f"ClassVar or add it to SIGNAL_CLASS_TABLE in "
            f"agent/core/tool_signal_classes.py)"
        )
    return registered


def is_registered_tool_class(tool_class: Any) -> bool:
    """True when *tool_class* is one of the registry's registered tool classes.

    The runtime guard uses this to tell a SHIPPED tool from an unregistered
    test double: a registered tool with no signal class is refused
    (fail closed), while a test double runs inline exactly as it did before
    this contract existed.  An unreadable registry returns True -- "cannot
    tell" is never a licence to skip the guard.
    """
    try:
        from tools import iter_tool_classes

        return tool_class in iter_tool_classes()
    except Exception:
        return True


def unclassified_tool_names(tool_classes: Iterable[Any]) -> List[str]:
    """Names of the classes in *tool_classes* that declare no signal class."""
    unclassified: List[str] = []
    for cls in tool_classes:
        try:
            signal_class_for(cls)
        except UnclassifiedToolError:
            unclassified.append(getattr(cls, "__name__", repr(cls)))
    return unclassified


def requires_container_category(required_categories: Optional[Iterable[Any]]) -> bool:
    """True when any requirement in *required_categories* is a container one.

    Requirement tokens are spelled ``resource:entry`` (see
    ``tools.base.ToolBase.required_categories``), so the container category is
    matched on the ``resource`` half.
    """
    for requirement in required_categories or ():
        if isinstance(requirement, str) and requirement.split(":", 1)[0] == "container":
            return True
    return False


def container_denial_refusal(
    required_categories: Optional[Iterable[Any]],
    effective: Optional[Dict[str, Any]],
    session_permissions: Any = None,
    workspace_id: Optional[str] = None,
    session_id: Optional[str] = None,
) -> Optional[str]:
    """The canonical refusal for a container-category tool, or ``None``.

    Returns the refusal text when the tool requires a container category AND
    the already-resolved effective grant denies containers; ``None`` when this
    path has no opinion about the call.  The wording is the container
    manager's own -- the refusal the agent reads and the refusal the resource
    layer would raise cannot drift apart.

    Consults no container client: the verdict is taken from the resolved
    ``effective`` grant, so a denied call costs no Docker round trip and
    cannot hang.
    """
    if not requires_container_category(required_categories):
        return None
    if not isinstance(effective, dict) or effective.get("container") is not False:
        return None

    detail = FALLBACK_CONTAINER_DENIED_DETAIL
    resolved: Optional[str] = None
    try:
        from infra.resource_container_manager import (
            CONTAINER_POLICY_DENIED_DETAIL,
            _container_policy_denied,
        )
    except Exception:
        CONTAINER_POLICY_DENIED_DETAIL = None  # type: ignore[assignment]
        _container_policy_denied = None  # type: ignore[assignment]
    if CONTAINER_POLICY_DENIED_DETAIL:
        detail = CONTAINER_POLICY_DENIED_DETAIL
    if _container_policy_denied is not None:
        try:
            resolved = _container_policy_denied(
                session_permissions,
                workspace_id=workspace_id,
                session_id=session_id,
            )
        except Exception:
            resolved = None
    if resolved:
        detail = resolved
    return f"container resources disabled/denied: {detail}"
