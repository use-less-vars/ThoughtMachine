# tests/test_signals_pollable_declaration_guard.py
"""Static guard: a tool that DECLARES itself pollable must be WIRED to the pause event.

The invariant, stated plainly: a tool carrying ``signal_class = "pollable"``
promises that a pause request can reach it.  A class-level declaration is cheap
to write and easy to leave dangling -- adding the ClassVar without handing the
ONE pause event (``tools.cancellation.active_pause_event``) to the wait is a
silent lie: the agent claims survivable polling and then blocks anyway.  This
file is the guard on that promise.

What is checked, precisely
--------------------------
1. :func:`pause_wiring_evidence` -- the pause-signal names referenced in the
   tool class's OWN body (plus the bodies it inherits from, via the MRO).
   A referent is an ``ast.Name``, an ``ast.Attribute`` or an ``ast.keyword``
   argument, so BOTH ways of wiring count:

   * call the accessor (``pause_event=active_pause_event()``), or
   * take/forward the event by name (``pause_event`` as a parameter or keyword).

   By construction this is an AST scan, never a substring match: a comment or a
   docstring that merely SAYS "pause_event" is a ``Constant``, not a name, and
   is not evidence (pinned by
   :func:`test_prose_alone_does_not_count_as_wiring`).

2. :func:`unwired_pollable_tools` -- the declarers with NO evidence: the
   invariant breakers.  The corpus case
   (:func:`test_every_pollable_tool_in_this_checkout_is_wired_to_the_pause_event`)
   fails loudly, naming each offender, the moment a tool declares the marker
   without wiring.

Fail-closed, and honest about its own reach
-------------------------------------------
* A class whose source cannot be read (built dynamically, so ``inspect``
  raises) is NOT given the benefit of the doubt: it reports no evidence and is
  therefore an offender when it declares ``pollable``.
* This is a STATIC guard: it proves the declaration is not dangling, not that
  the wait loop honours the event.  The behavioural half of the contract --
  a set, bound pause event returning the paused envelope early -- is pinned
  for ``host_bash`` by ``tests/test_host_port_pause_signal.py``, which owns the
  wiring behaviour of this surface; the per-tool declaration pin lives there
  too (``test_host_bash_declares_a_pollable_non_killing_signal``).  This module
  generalises that pin from one tool to every declarer in the registry, which
  is why it is a file of its own rather than another line in that one.
* The direction is ONE-WAY by design: declaring ``pollable`` obliges wiring,
  but wiring does not oblige the declaration.  A tool that polls the pause
  event without declaring a signal class is not an offender here.
* The corpus is ``tools.iter_tool_classes()`` -- the registry's own accessor,
  so an unregistered class is simply outside this census.

Nothing here spawns a process, writes a file, or instantiates a tool.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from functools import lru_cache
from typing import ClassVar

from tools import iter_tool_classes
from tools.base import ToolBase

#: The declaration surface and the one value that obliges pause wiring.
DECLARATION_ATTR = "signal_class"
POLLABLE = "pollable"

#: Names that REFER to the ONE pause primitive.  ``pause_event`` is
#: the event itself (a parameter / a port keyword); the rest are its accessors
#: in ``tools.cancellation``.
PAUSE_SIGNAL_NAMES = frozenset(
    {
        "active_pause_event",
        "_active_pause_event",
        "pause_requested",
        "pause_event",
        "bind_pause_event",
    }
)


# ---------------------------------------------------------------------------
# the guard
# ---------------------------------------------------------------------------


def declares_pollable(cls) -> bool:
    """True when *cls* declares itself pollable (attribute or inherited value)."""
    return getattr(cls, DECLARATION_ATTR, None) == POLLABLE


def pollable_tools(classes):
    """The classes in *classes* that declare themselves pollable."""
    return [cls for cls in classes if declares_pollable(cls)]


@lru_cache(maxsize=None)
def _pause_names_in_class_body(cls) -> frozenset:
    """Pause-signal names used in *cls*'s own class body (empty when unreadable).

    An unreadable source (a dynamically built class) yields the empty set so a
    pollable declarer fails closed rather than passing by default.
    """
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(cls)))
    except (OSError, TypeError, SyntaxError):
        return frozenset()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            names.add(node.arg)
    return frozenset(names) & PAUSE_SIGNAL_NAMES


def pause_wiring_evidence(cls) -> tuple:
    """Sorted pause-signal names *cls* (or a base it inherits from) references."""
    found = set()
    for base in getattr(cls, "__mro__", (cls,)):
        found |= _pause_names_in_class_body(base)
    return tuple(sorted(found))


def unwired_pollable_tools(classes):
    """The invariant breakers: pollable declarers with NO pause wiring."""
    return [
        cls
        for cls in classes
        if declares_pollable(cls) and not pause_wiring_evidence(cls)
    ]


def unwired_pollable_report(classes) -> str:
    """A loud, named report of the breakers in *classes* ('' when there are none)."""
    offenders = unwired_pollable_tools(classes)
    if not offenders:
        return ""
    lines = [
        f"these tools declare {DECLARATION_ATTR}={POLLABLE!r} but their class body "
        "never references the pause event "
        f"({' / '.join(sorted(PAUSE_SIGNAL_NAMES))}), so a pause request could "
        "never reach them:",
    ]
    for cls in offenders:
        lines.append(
            f"  - {cls.__module__}.{cls.__qualname__} "
            f"(declares {DECLARATION_ATTR}={POLLABLE!r}, pause wiring: none)"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# synthetic declarers: the guard's own cases
# ---------------------------------------------------------------------------


def _fake_port_run(command: str, pause_event=None) -> str:
    """Stand-in for a polling port; never called, only referenced by a fake."""
    return command if pause_event is None else ""


class _UnwiredPollableTool(ToolBase):
    """Declares ``pollable`` and never names the pause event: an offender."""

    name: ClassVar[str] = "fake_unwired_pollable"
    signal_class: ClassVar[str] = POLLABLE

    def execute(self) -> str:
        return "blocked for as long as it takes; no pause port here"


class _ProseOnlyPollableTool(ToolBase):
    """Declares ``pollable``; only SAYS "pause_event" in prose and a literal."""

    name: ClassVar[str] = "fake_prose_only_pollable"
    signal_class: ClassVar[str] = POLLABLE

    def execute(self) -> str:
        # active_pause_event() is what a wired tool would call.
        return "pause_event is mentioned here but never used"


class _WiredPollableTool(ToolBase):
    """Declares ``pollable`` and hands the event to its port: accepted."""

    name: ClassVar[str] = "fake_wired_pollable"
    signal_class: ClassVar[str] = POLLABLE

    def execute(self) -> str:
        from tools.cancellation import active_pause_event

        return _fake_port_run("sleep 30", pause_event=active_pause_event())


class _NonPollableTool(ToolBase):
    """No declaration and no wiring: outside the invariant."""

    name: ClassVar[str] = "fake_non_pollable"

    def execute(self) -> str:
        return "nothing to declare"


# Built by ``type()`` on purpose: it has no source file, so ``inspect`` cannot
# read it and the guard must fail closed rather than assume it is wired.
_UNREADABLE_SOURCE_POLLABLE = type(
    "_UnreadableSourcePollable",
    (ToolBase,),
    {
        "__annotations__": {DECLARATION_ATTR: ClassVar[str]},
        DECLARATION_ATTR: POLLABLE,
    },
)


# ---------------------------------------------------------------------------
# the corpus
# ---------------------------------------------------------------------------


def _corpus():
    """Every tool class this checkout registers."""
    return list(iter_tool_classes())


def test_every_pollable_tool_in_this_checkout_is_wired_to_the_pause_event():
    """The invariant, over the real registry.

    Green today (``HostBashTool`` declares ``pollable`` and hands
    ``active_pause_event()`` to the host port) and it BITES the moment a tool
    adds the declaration without the wiring.
    """
    corpus = _corpus()
    assert corpus, "the tool registry is empty -- this guard would police nothing"

    report = unwired_pollable_report(corpus)
    assert report == "", f"pollable declaration without pause wiring:\n{report}"


def test_the_guard_is_not_vacuous_on_this_checkout():
    """Either the corpus carries the declaration, or the guard still bites."""
    declared = pollable_tools(_corpus())
    if declared:
        assert [cls for cls in declared if not pause_wiring_evidence(cls)] == []
        return
    # No tool declares the marker in this checkout: the synthetic case below is
    # what keeps the invariant enforced, so assert it really does report one.
    assert unwired_pollable_tools([_UnwiredPollableTool]) == [_UnwiredPollableTool]


# ---------------------------------------------------------------------------
# the guard's own cases (so the guard cannot rot into a no-op)
# ---------------------------------------------------------------------------


def test_a_pollable_tool_that_ignores_the_pause_event_is_rejected():
    """An unwired declarer is reported, by name, in a loud message."""
    report = unwired_pollable_report([_UnwiredPollableTool])
    assert "_UnwiredPollableTool" in report
    assert DECLARATION_ATTR in report
    assert "pause" in report.lower()


def test_a_wired_pollable_tool_is_accepted_and_its_evidence_names_the_primitive():
    """The wiring the real declarer uses (accessor + port keyword) is accepted."""
    assert pause_wiring_evidence(_WiredPollableTool) == (
        "active_pause_event",
        "pause_event",
    )
    assert unwired_pollable_tools([_WiredPollableTool]) == []
    assert unwired_pollable_report([_WiredPollableTool]) == ""


def test_a_tool_that_does_not_declare_pollable_is_not_policed():
    """The invariant is conditional on the declaration, not on the tool's kind."""
    assert pollable_tools([_NonPollableTool]) == []
    assert pause_wiring_evidence(_NonPollableTool) == ()
    assert unwired_pollable_tools([_NonPollableTool]) == []


def test_prose_alone_does_not_count_as_wiring():
    """A comment or a string naming the event is NOT pause wiring."""
    assert pause_wiring_evidence(_ProseOnlyPollableTool) == ()
    assert unwired_pollable_tools([_ProseOnlyPollableTool]) == [_ProseOnlyPollableTool]


def test_a_pollable_tool_whose_source_cannot_be_read_fails_closed():
    """Unreadable wiring is unproven wiring: the declarer is an offender."""
    assert pause_wiring_evidence(_UNREADABLE_SOURCE_POLLABLE) == ()
    assert unwired_pollable_tools([_UNREADABLE_SOURCE_POLLABLE]) == [
        _UNREADABLE_SOURCE_POLLABLE
    ]
