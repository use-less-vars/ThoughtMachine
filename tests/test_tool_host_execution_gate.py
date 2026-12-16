"""C75 guard: every host-process spawn in ``tools/`` is gated or pinned as debt.

Why this file exists
-------------------
``tests/test_host_port_kill_switch.py`` already runs a repo-wide *census*: it
counts host-process constructs per file and pins the per-file totals, so a new
spawn in an already-exempted file cannot ride on an old entry.  A census answers
"how much host-process surface does this file carry?".  It does **not** answer
"is that surface behind a sanction?".  Presence and gate are two different
questions, and every hole this guard exists for is a presence-without-gate:

* ``tools/mcp_client.py`` ``subprocess.Popen`` -- until the asynchronous port
  landed the file only *mentioned* ``host_run_async`` in a comment block, which
  was exactly enough to make a text-based gate detector report "gated" for a
  call that never touched the chokepoint.  It now CALLS
  ``host_run_async(grain='mcp', client_type='mcp')`` for real, so it has left
  :data:`DECLARATIONS`: the comment trap lives on as a synthetic control.
* ``tools/workspace/worker_execution.py`` ``subprocess.run`` -- no grain check,
  no audit record, exception swallowed.
* ``tools/ci_read_tool.py`` ``subprocess.run`` -- gated, but by the *workspace
  policy ceiling* (``workspace_allows_host_resources``), not by the
  host_port chokepoint.

So this module asks the second question, with ASTs rather than text:

* :func:`find_spawns` -- pure, no I/O, no fixtures: given source text it returns
  every spawn construct it sees, each carrying the enclosing function and
  whether the *enclosing module* references a real sanction namespace.
* :func:`scan_tree` -- the same over a directory tree.
* :data:`DECLARATIONS` -- the per-file table this guard owns: an exact spawn
  count plus a verdict (``gated`` / ``policy`` / ``debt``) and the reason.

Gate detection is strictly AST-based.  Comments and docstrings carry no
``ast.Name`` / ``ast.Attribute`` node, so they cannot flip a module to gated --
which is the whole point of the comment-trap controls below.

This guard deliberately does **not** restate the census's own accounting
(exempt lists, inert-symbol totals): those have an owner in
``tests/test_host_port_kill_switch.py``.  What is pinned here is only what this
guard itself asserts.

Spawn-name coverage beyond the census
-------------------------------------
The census's ``DANGER_OS_NAMES`` covers ``os.system``/``os.popen``/``os.exec*``/
``os.spawn*`` but *not* ``os.posix_spawn``/``os.posix_spawnp``, and it has no
notion of ``pty.spawn`` or the ``asyncio`` subprocess helpers.  Those five are
carried here as gap-fillers so the guard sees what the census currently cannot.

Agreement with the census is *either-base*: both census shapes are legitimate
and neither outcome may fail.  When the census module exposes a module-level
``SPAWN_SUBPROCESS_ATTRS`` (i.e. once the narrowing in PR #512 lands) the guard
must scan that same narrowed set and its per-file ``tools/`` spawn counts must
be *equal* to the census's own; when it exposes none (this base) the guard
spends its own literal and claims no equality.  Nothing here asserts that the
census *lacks* the narrowing, so an unrelated census merge cannot red this
guard.  The strict branch is still not allowed to be dead code that wakes up
later and explodes, so it is exercised at this base against a synthetic narrowed
census.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Optional

import pytest

# ---------------------------------------------------------------------------
# paths
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[1]
TOOLS_ROOT = REPO_ROOT / "tools"
CENSUS_PATH = REPO_ROOT / "tests" / "test_host_port_kill_switch.py"

# ---------------------------------------------------------------------------
# the sanction vocabulary -- the real namespaces, with their roots
# ---------------------------------------------------------------------------

#: Names that mark a module as routed through a real host-execution sanction.
#: Roots: ``SandboxedExecution`` security/sandboxed_execution.py,
#: ``host_run``/``host_run_async`` thoughtmachine/host_port.py,
#: ``workspace_allows_host_resources`` tools/host_resource_policy.py.
SANCTION_NAMES = frozenset(
    {
        "SandboxedExecution",
        "host_run",
        "host_run_async",
        "workspace_allows_host_resources",
    }
)

#: The ``subprocess`` entry points that start a process.  Owned here so the guard
#: does not depend on the census exposing anything; when the census does expose
#: ``SPAWN_SUBPROCESS_ATTRS`` (after the #512 narrowing) the owned literal is
#: replaced by the census's set and the sets are required to agree.
OWN_SUBPROCESS_SPAWN_NAMES = frozenset(
    {
        "run",
        "call",
        "check_call",
        "check_output",
        "getoutput",
        "getstatusoutput",
        "Popen",
    }
)

#: Constructs the census cannot see at all (measured: zero sites today, but the
#: hole is real -- ``DANGER_OS_NAMES`` stops at ``os.spawn*``, ``pty`` and
#: ``asyncio`` are not modeled).
GAP_FILLER_SPAWN_ATTRS = frozenset(
    {
        "pty.spawn",
        "asyncio.create_subprocess_exec",
        "asyncio.create_subprocess_shell",
        "os.posix_spawn",
        "os.posix_spawnp",
    }
)


def census_spawn_attrs(source: str) -> Optional[frozenset[str]]:
    """Return the census's module-level ``SPAWN_SUBPROCESS_ATTRS``, or ``None``.

    Pure over ``source``: the census module is *parsed*, never imported, so
    reading it cannot execute its module body.  Only literal assignments are
    recognised (``SPAWN_SUBPROCESS_ATTRS = {"run", ...}`` or
    ``frozenset({...})``); anything else reports ``None``.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:  # pragma: no cover - the census is importable code
        return None

    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets: List[ast.AST] = list(node.targets)
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == "SPAWN_SUBPROCESS_ATTRS"
            for target in targets
        ):
            continue
        names = {
            sub.value
            for sub in ast.walk(node.value)
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str)
        }
        if names:
            return frozenset(names)
    return None


def build_spawn_attrs(subprocess_names: Iterable[str]) -> frozenset[str]:
    """Return the guard's spawn-construct set built from *subprocess_names*.

    ``subprocess`` names are qualified and the gap-fillers are added, so the
    result is always a superset of the census's own view whenever the census
    exposes one.
    """
    return frozenset(f"subprocess.{name}" for name in subprocess_names) | (
        GAP_FILLER_SPAWN_ATTRS
    )


_CENSUS_SOURCE = CENSUS_PATH.read_text(encoding="utf-8")

#: The census's narrowing, when the census exposes one (``None`` at this base).
CENSUS_SPAWN_ATTRS: Optional[frozenset[str]] = census_spawn_attrs(_CENSUS_SOURCE)

#: The set this guard actually scans for: the 7 subprocess spawn names (taken
#: from the census when it exposes them, else owned here) plus the gap-fillers.
SPAWN_SUBPROCESS_NAMES = (
    CENSUS_SPAWN_ATTRS if CENSUS_SPAWN_ATTRS is not None else OWN_SUBPROCESS_SPAWN_NAMES
)
SPAWN_ATTRS_C75 = build_spawn_attrs(SPAWN_SUBPROCESS_NAMES)


# ---------------------------------------------------------------------------
# the scanner: pure functions over source text
# ---------------------------------------------------------------------------


class Finding(NamedTuple):
    """One spawn site: where it is, what it is, inside what, and is it gated."""

    file: str
    lineno: int
    construct: str
    function: str
    gated: bool


def _dotted(node: ast.AST) -> str:
    """Return ``a.b.c`` for a nested attribute expression, else ``""``."""
    parts: List[str] = []
    current: ast.AST = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
        return ".".join(reversed(parts))
    return ""


def module_is_gated(tree: ast.AST) -> bool:
    """Return whether *tree* references a real sanction namespace.

    AST only: a reference must be an ``ast.Name`` or an ``ast.Attribute``.
    Comments and docstrings are not nodes of either kind, so text that merely
    *mentions* ``host_run_async`` cannot gate a module: the name has to be a
    real node in the tree.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in SANCTION_NAMES:
            return True
        if isinstance(node, ast.Attribute) and node.attr in SANCTION_NAMES:
            return True
    return False


def _enclosing_function(tree: ast.AST, node: ast.AST) -> str:
    """Return the innermost function enclosing *node*, or ``"<module>"``."""
    lineno = node.lineno
    best = "<module>"
    best_span: Optional[int] = None
    for candidate in ast.walk(tree):
        if not isinstance(candidate, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        end = getattr(candidate, "end_lineno", None) or candidate.lineno
        if candidate.lineno <= lineno <= end:
            span = end - candidate.lineno
            if best_span is None or span < best_span:
                best, best_span = candidate.name, span
    return best


def find_spawns(source: str, origin: str) -> List[Finding]:
    """Return every spawn site in *source*.

    Pure: no filesystem access, no fixtures, no global mutable state.  ``origin``
    is only stamped onto each :class:`Finding`.
    """
    tree = ast.parse(source, filename=origin)
    gated = module_is_gated(tree)
    findings: List[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        construct = _dotted(node)
        if construct not in SPAWN_ATTRS_C75:
            continue
        findings.append(
            Finding(
                file=origin,
                lineno=node.lineno,
                construct=construct,
                function=_enclosing_function(tree, node),
                gated=gated,
            )
        )
    return sorted(findings, key=lambda finding: (finding.lineno, finding.construct))


def scan_tree(paths: Iterable[Path]) -> Dict[str, List[Finding]]:
    """Return ``{repo-relative path: findings}`` for files/directories in *paths*.

    Keys are POSIX paths relative to the repository root and every scanned file
    appears, including files with no findings (an empty list is a fact, not an
    absence).
    """
    findings: Dict[str, List[Finding]] = {}
    for path in paths:
        path = Path(path)
        files = sorted(path.rglob("*.py")) if path.is_dir() else [path]
        for file_path in files:
            relative = file_path.resolve().relative_to(REPO_ROOT).as_posix()
            findings[relative] = find_spawns(
                file_path.read_text(encoding="utf-8"), relative
            )
    return dict(sorted(findings.items()))


# ---------------------------------------------------------------------------
# the declarations: what this guard pins, per file
# ---------------------------------------------------------------------------


class Declaration(NamedTuple):
    """A pinned spawn count plus the verdict that makes it acceptable."""

    spawns: int
    verdict: str  # "gated" | "policy" | "debt"
    reason: str


DECLARATIONS: Dict[str, Declaration] = {
    "tools/ci_read_tool.py": Declaration(
        1,
        "policy",
        "`subprocess.run` in `_resolve_origin_url` is refused fail-closed unless "
        "the workspace declares allow_host_resources, via "
        "workspace_allows_host_resources (tools/host_resource_policy.py).  That "
        "is the workspace policy ceiling, NOT the host_port chokepoint: the "
        "call still runs on the host with no grain check and no host_port audit "
        "record.  Accepted as a policy gate because the surface is read-only "
        "(`git remote get-url origin`).",
    ),
    "tools/crash_forensics.py": Declaration(
        1,
        "debt",
        "`subprocess.run` in `_boot_id_from_sysctl` has no grain check and "
        "writes no host_port audit record: it runs inside the server process on "
        "a fixed argv (`sysctl -n kern.boottime`), never through a shell and "
        "never with agent input.  It is reached only when procfs is absent "
        "(macOS/BSD), where it is the ONLY channel that yields a boot identity "
        "-- without it a reboot is indistinguishable from a crash, which is the "
        "evidence gap this module exists to close.  Blocked on the same missing "
        "primitive as the other debt entries: there is no read-only host-syscall "
        "port (host_run_async raises NotImplementedError), and the workspace "
        "policy ceiling is not reachable here -- this module runs at server "
        "start, before any workspace is in scope, so gating it there would "
        "silently DELETE the boot identity on unconfigured workspaces. That "
        "would degrade the evidence rather than gate the execution.  Exit "
        "condition: spend it through a read-only host_resource primitive once "
        "one exists.",
    ),
    "tools/mcp_client.py": Declaration(
        0,
        "gated",
        "The stdio child is spawned by host_run_async(grain='mcp', "
        "client_type='mcp') in thoughtmachine/host_port.py; the module spawns "
        "nothing itself.",
    ),
    "tools/workspace/worker_execution.py": Declaration(
        1,
        "debt",
        "`subprocess.run` in `WorkerExecution._docker_exec_kill` has no grain "
        "check, writes no audit record and swallows every exception; the "
        "container is deliberately left running on failure.  Blocked by the "
        "same missing primitive: a kill path needs host_run_async (which raises "
        "NotImplementedError) to stay async and cancellable.",
    ),
    "tools/git_info_tool.py": Declaration(
        0,
        "gated",
        "All git execution goes through SandboxedExecution "
        "(security/sandboxed_execution.py); the module spawns nothing itself.",
    ),
    "tools/git_write_tool.py": Declaration(
        0,
        "gated",
        "Inherits GitReadTool._run_git, which builds a SandboxedExecution; the "
        "module spawns nothing itself.",
    ),
    "tools/mcp_server_connect.py": Declaration(
        0,
        "gated",
        "Server stdio is spent through SandboxedExecution.run(input=...); the "
        "module spawns nothing itself.",
    ),
    "tools/host_bash_tool.py": Declaration(
        0,
        "gated",
        "The sanctioned surface: host_run(grain='host_bash') plus the workspace "
        "policy check; the module spawns nothing itself.",
    ),
    "tools/workspace/worktree_defaults.py": Declaration(
        0,
        "gated",
        "The default git runner calls host_run(grain='git'); the module spawns "
        "nothing itself.",
    ),
}

#: Verdict -> the ``gated`` flag every spawn in that file must carry.
GATED_BY_VERDICT = {"gated": True, "policy": True, "debt": False}


# ---------------------------------------------------------------------------
# fixtures / helpers for the tests
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def tree_findings() -> Dict[str, List[Finding]]:
    """One scan of ``tools/`` for the whole module."""
    return scan_tree([TOOLS_ROOT])


def _declared(tree_findings: Dict[str, List[Finding]], path: str) -> List[Finding]:
    assert path in tree_findings, f"{path} was not scanned"
    return tree_findings[path]


def census_spawn_counts(
    census_scan, census_attrs, sources: Dict[str, str]
) -> Dict[str, int]:
    """Count per file what a census with the *census_attrs* narrowing would report.

    ``census_scan`` is the census scanner (``scan_source(source, origin)``
    yielding objects with a ``construct`` field); a census site counts as a
    spawn only when its construct is ``subprocess.<attr>`` for a narrowed attr.
    """
    wanted = {f"subprocess.{name}" for name in census_attrs}
    counts: Dict[str, int] = {}
    for relative, source in sources.items():
        counts[relative] = sum(
            1 for site in census_scan(source, relative) if site.construct in wanted
        )
    return counts


def guard_spawn_counts(sources: Dict[str, str]) -> Dict[str, int]:
    """Count per file what this guard reports."""
    return {relative: len(find_spawns(source, relative)) for relative, source in sources.items()}


def tools_sources(paths: Iterable[str]) -> Dict[str, str]:
    """Read the given repo-relative ``tools/`` paths into ``{path: source}``."""
    return {(REPO_ROOT / path).relative_to(REPO_ROOT).as_posix(): (REPO_ROOT / path).read_text(encoding="utf-8") for path in paths}  # noqa: E501


class _NarrowedCensus:
    """A stand-in for a future census that HAS the #512 narrowing.

    Same scanner shape as ``tests/test_host_port_kill_switch.py`` (one site per
    ``subprocess.<attr>`` attribute reference, carrying ``lineno`` and
    ``construct``), the narrowing supplied as an explicit attr set.  It exists so
    the strict equality branch is exercised at THIS base instead of lying dead
    until a future census wakes it up.
    """

    def __init__(self, spawn_attrs: frozenset) -> None:
        self.SPAWN_SUBPROCESS_ATTRS = frozenset(spawn_attrs)

    def scan_source(self, source: str, origin: str = "<string>"):
        tree = ast.parse(source, filename=origin)
        sites = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id == "subprocess":
                    sites.append(_CensusSite(node.lineno, f"subprocess.{node.attr}"))
        return sites


class _CensusSite(NamedTuple):
    lineno: int
    construct: str


# ---------------------------------------------------------------------------
# the census relationship
# ---------------------------------------------------------------------------


def guard_census_outcome(
    census_attrs: Optional[frozenset[str]],
    census_scan,
    sources: Dict[str, str],
) -> str:
    """Return the census relationship the guard is in: ``narrowed`` or ``literal``.

    Both are legitimate and neither may fail.

    ``narrowed`` -- the census exposes a ``SPAWN_SUBPROCESS_ATTRS`` narrowing
    (PR #512): the guard's subprocess name set must EQUAL the census's set, and
    the per-file spawn counts must equal what the census scanner reports for the
    same files.  ``literal`` -- the census exposes no narrowing (this base): the
    guard must be spending its own literal and claims no equality at all.

    Argument-driven rather than reading module state, so a *simulated* narrowed
    census (a census copy carrying the literal) can drive the strict branch at a
    base whose real census has none -- the branch is proven, not merely awaited.
    """
    if census_attrs is not None:
        narrowed = frozenset(census_attrs)
        assert SPAWN_SUBPROCESS_NAMES == narrowed, (
            "the census narrows subprocess spawn attrs to "
            f"{sorted(narrowed)} but the guard scans "
            f"{sorted(SPAWN_SUBPROCESS_NAMES)} -- the guard must follow the "
            "census's narrowing"
        )
        census_counts = census_spawn_counts(census_scan, narrowed, sources)
        guard_counts = guard_spawn_counts(sources)
        assert census_counts == guard_counts, (
            "the narrowed census and this guard disagree on per-file spawn "
            f"counts: census {census_counts} != guard {guard_counts}"
        )
        return "narrowed"

    assert SPAWN_SUBPROCESS_NAMES == OWN_SUBPROCESS_SPAWN_NAMES, (
        "the census exposes no SPAWN_SUBPROCESS_ATTRS, so the guard must spend "
        f"its own literal; it scans {sorted(SPAWN_SUBPROCESS_NAMES)}"
    )
    return "literal"


def test_pinned_spawn_attr_names_are_all_present():
    """SPAWN_ATTRS_C75 must still carry all 7 subprocess names and 5 gap-fillers."""
    expected_subprocess = {
        "subprocess.run",
        "subprocess.call",
        "subprocess.check_call",
        "subprocess.check_output",
        "subprocess.getoutput",
        "subprocess.getstatusoutput",
        "subprocess.Popen",
    }
    assert expected_subprocess <= SPAWN_ATTRS_C75, (
        "a subprocess spawn name was dropped from SPAWN_ATTRS_C75: "
        f"missing {sorted(expected_subprocess - SPAWN_ATTRS_C75)}"
    )
    assert GAP_FILLER_SPAWN_ATTRS <= SPAWN_ATTRS_C75, (
        "a gap-filler was dropped from SPAWN_ATTRS_C75: "
        f"missing {sorted(GAP_FILLER_SPAWN_ATTRS - SPAWN_ATTRS_C75)}"
    )


def test_every_pinned_spawn_construct_is_detected_by_find_spawns():
    """Each of the 12 constructs must actually be found in source text."""
    for construct in sorted(SPAWN_ATTRS_C75):
        source = f"def f():\n    return {construct}(['x'])\n"
        findings = find_spawns(source, f"<{construct}>")
        assert [finding.construct for finding in findings] == [construct], (
            f"find_spawns did not detect {construct}: {findings}"
        )
        assert findings[0].lineno == 2, f"{construct} reported line {findings[0].lineno}"
        assert findings[0].function == "f", (
            f"{construct} reported enclosing function {findings[0].function!r}"
        )


def test_guard_agrees_with_the_census_on_either_base():
    """Either census shape is legitimate; neither outcome is allowed to fail.

    Narrowed census (``SPAWN_SUBPROCESS_ATTRS`` is not ``None``, i.e. after
    #512): the guard's subprocess name set equals the census's and the per-file
    ``tools/`` spawn counts equal the census's.  This base's census (``None``):
    the guard spends its own 7-name literal and no equality is claimed.  Exactly
    one branch runs, and neither can red on a legitimate census merge -- the
    guard does not depend on a particular census base to be correct.
    """
    census_scan = _NarrowedCensus(
        CENSUS_SPAWN_ATTRS if CENSUS_SPAWN_ATTRS is not None else OWN_SUBPROCESS_SPAWN_NAMES
    ).scan_source
    outcome = guard_census_outcome(
        CENSUS_SPAWN_ATTRS, census_scan, tools_sources(DECLARATIONS)
    )
    expected = "narrowed" if CENSUS_SPAWN_ATTRS is not None else "literal"
    assert outcome == expected, (
        f"the guard resolved to the {outcome!r} census relationship while the "
        f"census module implies {expected!r} (CENSUS_SPAWN_ATTRS="
        f"{None if CENSUS_SPAWN_ATTRS is None else sorted(CENSUS_SPAWN_ATTRS)})"
    )


def test_spawn_attrs_superset_of_census_when_census_has_one():
    """The guard's set is a superset of the census's whenever the census has one."""
    census_attrs = _NarrowedCensus(OWN_SUBPROCESS_SPAWN_NAMES).SPAWN_SUBPROCESS_ATTRS
    guard_set = build_spawn_attrs(census_attrs)
    assert {f"subprocess.{name}" for name in census_attrs} <= guard_set
    assert guard_set == SPAWN_ATTRS_C75


def test_strict_per_file_equality_agrees_with_a_narrowed_census():
    """With the #512 narrowing the per-file tools/ spawn counts must be EQUAL."""
    census = _NarrowedCensus(OWN_SUBPROCESS_SPAWN_NAMES)
    paths = [relative for relative in DECLARATIONS]
    sources = tools_sources(paths)
    assert census_spawn_counts(census.scan_source, census.SPAWN_SUBPROCESS_ATTRS, sources) == (
        guard_spawn_counts(sources)
    ), "the guard and a narrowed census disagree on per-file spawn counts"


def test_narrowed_census_stand_in_is_actually_exercised():
    """The stand-in's equality must compare real, non-empty, non-zero counts.

    Guards the strict path against silently becoming vacuous: an empty (or
    all-zero) count dict would make ``==`` true for any guard behaviour.
    """
    census = _NarrowedCensus(OWN_SUBPROCESS_SPAWN_NAMES)
    sources = tools_sources(DECLARATIONS)
    census_counts = census_spawn_counts(
        census.scan_source, census.SPAWN_SUBPROCESS_ATTRS, sources
    )
    assert census_counts, "the stand-in compared an EMPTY per-file count dict"
    assert sum(census_counts.values()) > 0, (
        "every stand-in count is zero -- the equality comparison is vacuous: "
        f"{census_counts}"
    )
    assert census_counts == guard_spawn_counts(sources)


def test_strict_comparison_goes_red_when_a_narrowing_is_dropped():
    """The strict comparison is not vacuous: a narrowed census must disagree."""
    census = _NarrowedCensus(OWN_SUBPROCESS_SPAWN_NAMES - {"run", "Popen"})
    sources = tools_sources(DECLARATIONS)
    census_counts = census_spawn_counts(
        census.scan_source, census.SPAWN_SUBPROCESS_ATTRS, sources
    )
    guard_counts = guard_spawn_counts(sources)
    assert census_counts != guard_counts, (
        "a census missing 'run'/'Popen' still agreed with the guard -- the "
        "strict comparison cannot detect a narrowing"
    )


# ---------------------------------------------------------------------------
# gate detection is AST-based (a comment is not a gate)
# ---------------------------------------------------------------------------


def test_comment_and_docstring_mentions_do_not_gate_a_module():
    """A comment/docstring naming host_run_async must NOT mark a module gated."""
    source = (
        '"""A module that mentions host_run_async in its docstring."""\n'
        "# this comment mentions host_run_async and SandboxedExecution\n"
        "import subprocess\n"
        "\n"
        "\n"
        "def spawn():\n"
        "    return subprocess.Popen(['x'])\n"
    )
    findings = find_spawns(source, "<comment-only>")
    assert len(findings) == 1
    assert findings[0].construct == "subprocess.Popen"
    assert findings[0].gated is False, (
        "a comment/docstring mention of a sanction namespace gated the module"
    )


def test_real_sanction_reference_gates_a_module():
    """A genuine AST reference to a sanction name marks the module gated."""
    source = (
        "from security.sandboxed_execution import SandboxedExecution\n"
        "import subprocess\n"
        "\n"
        "\n"
        "def spawn():\n"
        "    executor = SandboxedExecution()\n"
        "    return subprocess.run(['x'])\n"
    )
    findings = find_spawns(source, "<gated>")
    assert [finding.gated for finding in findings] == [True]


def test_mcp_client_spawns_nothing_and_calls_the_async_port(tree_findings):
    """tools/mcp_client.py: the stdio child is the port's, not the module's."""
    findings = _declared(tree_findings, "tools/mcp_client.py")
    assert findings == [], (
        "tools/mcp_client.py carries spawn(s) again: "
        f"{[finding.construct for finding in findings]} -- the stdio child must go "
        "through host_run_async(), not through a private subprocess import"
    )
    declaration = DECLARATIONS["tools/mcp_client.py"]
    assert declaration.spawns == 0, (
        "tools/mcp_client.py is declared with "
        f"{declaration.spawns} spawn(s); the migration ended and the pin must "
        "say zero"
    )
    assert declaration.verdict == "gated", (
        f"tools/mcp_client.py is declared {declaration.verdict!r}: its spawn is "
        "gated by host_run_async(grain='mcp', client_type='mcp') in "
        "thoughtmachine/host_port.py"
    )
    source = (REPO_ROOT / "tools/mcp_client.py").read_text(encoding="utf-8")
    tree = ast.parse(source, filename="tools/mcp_client.py")
    calls = [
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    assert "host_run_async" in calls, (
        "tools/mcp_client.py no longer CALLS host_run_async -- the migration this "
        "declaration records has been undone"
    )
    assert module_is_gated(tree) is True, (
        "tools/mcp_client.py is not gated by a real AST reference to a sanction "
        "namespace any more"
    )


# ---------------------------------------------------------------------------
# the declarations are exact in both directions
# ---------------------------------------------------------------------------


def test_declared_spawn_counts_match_the_tree_exactly(tree_findings):
    """Every declared count is exact, and no undeclared file carries a spawn."""
    undeclared = {
        path: findings
        for path, findings in tree_findings.items()
        if findings and path not in DECLARATIONS
    }
    assert not undeclared, (
        "spawn site(s) in files with no DECLARATIONS entry: "
        f"{ {path: [f.construct for f in findings] for path, findings in undeclared.items()} }"
    )
    mismatched = {
        path: (len(_declared(tree_findings, path)), declaration.spawns)
        for path, declaration in DECLARATIONS.items()
        if len(_declared(tree_findings, path)) != declaration.spawns
    }
    assert not mismatched, (
        "declared spawn count drifted (actual, pinned): "
        f"{mismatched}"
    )


def test_total_tools_spawn_surface_is_three(tree_findings):
    """3 real spawns in tools/** today -- the census-visible population.

    One is the macOS boot-identity read (`subprocess.run(['sysctl', '-n',
    'kern.boottime'])` in `tools/crash_forensics.py`), declared as debt because
    there is no read-only host-syscall port to spend it through; the other two
    are `tools/ci_read_tool.py` (policy-gated) and
    `tools/workspace/worker_execution.py` (debt).
    """
    total = sum(len(findings) for findings in tree_findings.values())
    assert total == 3, (
        f"tools/** now carries {total} spawn sites, pinned 3: "
        f"{ {path: [f.construct for f in findings] for path, findings in tree_findings.items() if findings} }"
    )


def test_no_gap_filler_spawns_in_the_tree(tree_findings):
    """The census-blind constructs are still absent from tools/** today."""
    gap_sites = {
        path: [finding.construct for finding in findings if finding.construct in GAP_FILLER_SPAWN_ATTRS]
        for path, findings in tree_findings.items()
    }
    assert not any(gap_sites.values()), (
        f"a census-blind spawn construct appeared in tools/**: { {p: c for p, c in gap_sites.items() if c} }"
    )


def test_every_spawn_matches_its_declared_verdict(tree_findings):
    """A gated/policy file's spawns are gated; a debt file's spawns are not."""
    wrong: Dict[str, str] = {}
    for path, declaration in DECLARATIONS.items():
        expected = GATED_BY_VERDICT[declaration.verdict]
        for finding in _declared(tree_findings, path):
            if finding.gated is not expected:
                wrong[path] = (
                    f"{finding.construct}@{finding.lineno} gated={finding.gated}, "
                    f"verdict {declaration.verdict!r} expects gated={expected}"
                )
    assert not wrong, f"spawn gate state contradicts the declaration: {wrong}"


def test_debt_entries_name_the_host_run_async_blocker():
    """DEBT is named debt, with the real blocker, not smoothed into 'gated'."""
    debt = {
        path: declaration
        for path, declaration in DECLARATIONS.items()
        if declaration.verdict == "debt"
    }
    assert set(debt) == {
        "tools/crash_forensics.py",
        "tools/workspace/worker_execution.py",
    }, f"the debt set changed: {sorted(debt)}"
    for path, declaration in debt.items():
        assert "host_run_async" in declaration.reason, (
            f"{path} debt reason does not name host_run_async"
        )
        assert "NotImplementedError" in declaration.reason, (
            f"{path} debt reason does not name the NotImplementedError blocker"
        )


def test_policy_gate_is_not_reported_as_the_chokepoint():
    """tools/ci_read_tool.py is gated by workspace policy, and says so."""
    declaration = DECLARATIONS["tools/ci_read_tool.py"]
    assert declaration.verdict == "policy"
    assert "workspace_allows_host_resources" in declaration.reason
    assert "chokepoint" in declaration.reason
