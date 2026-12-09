"""Three-way agreement between what a tool argument DECLARES, what the
implementation ROUTES, and what the tool's own description PROMISES an agent.

The gap class this pins down is silent in every direction:

* a declaration the dispatch never routes -- an agent is told the verb exists and
  gets ``Unknown mode`` back for it (a schema-only phantom);
* a route the declaration never publishes -- a hidden capability;
* a description that advertises a verb which is neither declared nor routed --
  the real one: docs promising ``retract_friction`` when no such mode exists.

Two tools, one argument each:

* ``KnowledgeBaseTool.mode`` -- declared as a ``Literal`` on the field.
* ``Worker.action`` -- declared as a plain ``str``, with the enumeration kept in
  the ``Worker.VALID_ACTIONS`` ClassVar the tool gates on and reports back to the
  caller as ``available_actions``.

NO verb list is copied here. Every set is read out of the live objects.

  A. DECLARED -> ROUTED    every declared value reaches a dispatch target.
  B. ROUTED   -> DECLARED  every routed value is declared.
  C. PROMISED -> DECLARED  every verb the tool's own description advertises
                           exists in the declaration.

Mechanisms (all introspection):

* declared: ``typing.get_args()`` on the pydantic field annotation when it is a
  ``Literal``; otherwise the ``VALID_<FIELD>S`` ClassVar of the same class.
* routed: the tool's own routing table, parsed out of the class source with
  ``ast``. When the class has one, the table is the DICT that is subscripted by
  ``self.<field>`` (``{...}[self.action]``) and its string keys are the routed
  values. When it has none, the table is the if/elif chain of
  ``self.<field> == <literal>`` comparisons (``ast.Eq`` only: membership tests
  such as ``self.mode in write_modes`` are permission subdivisions, not routes).
  The map is preferred over comparisons on purpose -- a comparison can be a
  *refusal* branch rather than a route (``Worker`` compares
  ``self.action == 'kill'`` only to word an operator-only refusal, and ``kill``
  is deliberately not an agent action).
* promised: HEURISTIC, deliberately narrowed so ordinary prose cannot make it
  flaky. Only three shapes in a description count, and nothing else is read:
    1. an inline enumeration after a label -- ``Action: list, spawn, ...`` /
       ``Operation mode: list (...), read (...)``. Parenthesised hints are
       removed BEFORE the split, so a comma inside a hint ("default 30") cannot
       invent an item, and each item must START with an identifier (a leading
       "or" / "and" is dropped);
    2. a bulleted section under a ``Modes:`` / ``Actions:`` / ``Operations:``
       header -- ``- **list**: ...``. Continuation lines of a bullet are
       indented deeper than the bullet itself and do not end the section;
    3. an explicit ``mode='x'`` / ``action='x'`` reference, in quotes or
       backticks.
  Free-floating snake_case words (``worker_query``, ``job_id``,
  ``available_actions``, ``context_ignored``) are not verbs being promised to an
  agent and are ignored; so is prose that NAMES a non-action ("``kill`` is
  operator-only") because it does not use any of the three shapes.
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
import typing

import pytest

from tools.knowledge_base import KnowledgeBaseTool
from tools.workspace.worker_thread import Worker


#: (tool class, argument whose values are declared / routed / promised)
CASES = (
    pytest.param(KnowledgeBaseTool, "mode", id="KnowledgeBaseTool.mode"),
    pytest.param(Worker, "action", id="Worker.action"),
)


# --------------------------------------------------------------------------- #
# declared
# --------------------------------------------------------------------------- #
def _unwrap_optional(annotation: object) -> object:
    """Return ``X`` for ``Optional[X]`` / ``Union[X, None]``, else *annotation*."""
    if typing.get_origin(annotation) is typing.Union:
        members = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(members) == 1:
            return members[0]
    return annotation


def _declared_values(tool_cls: type, field_name: str) -> tuple[frozenset[str], str]:
    """The values the tool DECLARES for *field_name*, plus where they came from."""
    field = tool_cls.model_fields[field_name]
    annotation = _unwrap_optional(field.annotation)
    if typing.get_origin(annotation) is typing.Literal:
        return (
            frozenset(typing.get_args(annotation)),
            f"the Literal on {tool_cls.__name__}.{field_name}",
        )

    classvar_name = f"VALID_{field_name.upper()}S"
    classvar = getattr(tool_cls, classvar_name, None)
    assert classvar is not None, (
        f"{tool_cls.__name__}.{field_name} is declared as {annotation!r}: it is not a "
        f"Literal and there is no {classvar_name} ClassVar to read the enumeration "
        f"from, so there is nowhere for this test to learn the declared surface."
    )
    return frozenset(classvar), f"{tool_cls.__name__}.{classvar_name}"


# --------------------------------------------------------------------------- #
# routed
# --------------------------------------------------------------------------- #
def _is_self_attr(node: ast.AST, field_name: str) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == field_name
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    )


def _routed_from_routing_map(tree: ast.Module, field_name: str) -> set[str]:
    """Keys of every all-string dict that is subscripted by ``self.<field>``."""
    routed: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Subscript):
            continue
        if not _is_self_attr(node.slice, field_name):
            continue
        table = node.value
        if not isinstance(table, ast.Dict):
            continue
        keys = [
            key for key in table.keys
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        ]
        if not (keys and len(keys) == len(table.keys)):
            continue
        routed.update(key.value for key in keys)
    return routed


def _routed_from_comparisons(tree: ast.Module, field_name: str) -> set[str]:
    """Literals of the ``self.<field> == <literal>`` if/elif chain (``Eq`` only)."""
    routed: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        if not _is_self_attr(node.left, field_name):
            continue
        for op, comparator in zip(node.ops, node.comparators):
            if (
                isinstance(op, ast.Eq)
                and isinstance(comparator, ast.Constant)
                and isinstance(comparator.value, str)
            ):
                routed.add(comparator.value)
    return routed


def _routed_values(tool_cls: type, field_name: str) -> tuple[frozenset[str], str]:
    """The values the implementation ROUTES for *field_name*, plus the mechanism."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(tool_cls)))

    from_map = _routed_from_routing_map(tree, field_name)
    if from_map:
        return frozenset(from_map), f"the routing map {{...}}[self.{field_name}]"

    return (
        frozenset(_routed_from_comparisons(tree, field_name)),
        f'the `self.{field_name} == ...` chain',
    )


# --------------------------------------------------------------------------- #
# promised  (heuristic -- see the module docstring)
# --------------------------------------------------------------------------- #
_INLINE_LABEL_RE = re.compile(
    r"(?:^|(?<=[.;]\s))"
    r"(?:Action|Actions|Mode|Modes|Operation|Operations|Verb|Verbs)\s*:\s*"
)
_SENTENCE_END_RE = re.compile(r"\.(?=\s|$)")
_PARENTHESISED_RE = re.compile(r"\([^()]*\)")
_LEADING_CONJUNCTION_RE = re.compile(r"^(?:or|and)\s+")
_ITEM_HEAD_RE = re.compile(r"[a-z][a-z0-9_]*")
_QUOTED_REFERENCE_RE = re.compile(
    r"(?:action|mode)\s*=\s*[`'\"]([a-z][a-z0-9_]*)[`'\"]"
)
_SECTION_HEADER_RE = re.compile(
    r"^[ \t]*(?:Modes|Actions|Operations|Verbs)[ \t]*:[ \t]*$", re.MULTILINE
)
_BULLET_RE = re.compile(r"^([ \t]*)[-*][ \t]+(?:\*\*)?([a-z][a-z0-9_]*)")


def _inline_enumeration_tokens(text: str) -> set[str]:
    """``Action: list, spawn, ...`` / ``Operation mode: list (...), read (...), ...``."""
    tokens: set[str] = set()
    for label in _INLINE_LABEL_RE.finditer(text):
        tail = text[label.end():]
        sentence_end = _SENTENCE_END_RE.search(tail)
        if sentence_end:
            tail = tail[:sentence_end.start()]
        # A comma inside a parenthesised hint is not an item separator.
        tail = _PARENTHESISED_RE.sub("", tail)
        for item in tail.split(","):
            item = _LEADING_CONJUNCTION_RE.sub("", item.strip().strip("`'\""))
            head = _ITEM_HEAD_RE.match(item)
            if head:
                tokens.add(head.group(0))
    return tokens


def _bulleted_section_tokens(docstring: str) -> set[str]:
    """``- **list**: ...`` bullets under a ``Modes:`` / ``Actions:`` header."""
    tokens: set[str] = set()
    for header in _SECTION_HEADER_RE.finditer(docstring):
        body = docstring[header.end():].lstrip("\n")
        bullet_indent: int | None = None
        for line in body.splitlines():
            if not line.strip():
                continue
            bullet = _BULLET_RE.match(line)
            if bullet:
                if bullet_indent is None:
                    bullet_indent = len(bullet.group(1))
                tokens.add(bullet.group(2))
                continue
            indent = len(line) - len(line.lstrip())
            if bullet_indent is None or indent <= bullet_indent:
                break  # the section has ended
            # else: a deeper-indented continuation of the current bullet
    return tokens


def _quoted_reference_tokens(text: str) -> set[str]:
    """Explicit ``action='stop'`` / ``mode="read"`` references."""
    return set(_QUOTED_REFERENCE_RE.findall(text))


def _promised_values(tool_cls: type, field_name: str) -> frozenset[str]:
    """The verbs the tool's own description advertises to an agent."""
    description = tool_cls.model_fields[field_name].description or ""
    docstring = inspect.getdoc(tool_cls) or ""
    tokens: set[str] = set()
    tokens |= _inline_enumeration_tokens(description)
    tokens |= _quoted_reference_tokens(description)
    tokens |= _quoted_reference_tokens(docstring)
    tokens |= _bulleted_section_tokens(docstring)
    return frozenset(tokens)


# --------------------------------------------------------------------------- #
# the three assertions
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("tool_cls, field_name", CASES)
def test_A_every_declared_value_is_routed(tool_cls: type, field_name: str) -> None:
    """A declared value that nothing routes is a schema-only phantom."""
    declared, declared_source = _declared_values(tool_cls, field_name)
    routed, routed_source = _routed_values(tool_cls, field_name)

    assert declared, f"{declared_source} enumerated nothing -- nothing to check."
    assert routed, (
        f"no routing table found for {tool_cls.__name__}.{field_name} "
        f"(read {routed_source}): the dispatch is invisible to this test."
    )

    unrouted = sorted(declared - routed)
    assert not unrouted, (
        f"{tool_cls.__name__}.{field_name} DECLARES {unrouted!r} "
        f"({declared_source}) but {routed_source} never routes it. An agent can "
        f"pass {field_name}={unrouted[0]!r} and fall through to the "
        f"unknown-value branch. Routed values: {sorted(routed)!r}."
    )


@pytest.mark.parametrize("tool_cls, field_name", CASES)
def test_B_every_routed_value_is_declared(tool_cls: type, field_name: str) -> None:
    """A routed value nobody declares is a hidden capability."""
    declared, declared_source = _declared_values(tool_cls, field_name)
    routed, routed_source = _routed_values(tool_cls, field_name)

    assert declared, f"{declared_source} enumerated nothing -- nothing to check."
    assert routed, (
        f"no routing table found for {tool_cls.__name__}.{field_name} "
        f"(read {routed_source}): the dispatch is invisible to this test."
    )

    undeclared = sorted(routed - declared)
    assert not undeclared, (
        f"{routed_source} routes {undeclared!r} for "
        f"{tool_cls.__name__}.{field_name}, but {declared_source} does not "
        f"declare {undeclared[0]!r}. That is a hidden capability. "
        f"Declared values: {sorted(declared)!r}."
    )


@pytest.mark.parametrize("tool_cls, field_name", CASES)
def test_C_every_promised_verb_is_declared(tool_cls: type, field_name: str) -> None:
    """A verb the description advertises but nothing declares is a broken promise."""
    declared, declared_source = _declared_values(tool_cls, field_name)
    promised = _promised_values(tool_cls, field_name)

    assert promised, (
        f"no promised verb extracted from the description of "
        f"{tool_cls.__name__}.{field_name}: the extractor found nothing to check."
    )

    unbacked = sorted(promised - declared)
    assert not unbacked, (
        f"the description of {tool_cls.__name__}.{field_name} promises "
        f"{unbacked!r}, but {declared_source} does not declare "
        f"{unbacked[0]!r} -- an agent will be told to use a verb that does not "
        f"exist. Declared values: {sorted(declared)!r}; "
        f"promised values: {sorted(promised)!r}."
    )
