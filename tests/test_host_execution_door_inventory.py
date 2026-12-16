"""Door inventory: what KIND of host-execution door each spawning module is.

Why this file exists
--------------------
``tests/test_host_port_kill_switch.py`` is the census: per file, how much
host-process surface exists, pinned by count.  ``tests/test_tool_host_execution_gate.py``
asks the second question for ``tools/``: is that surface behind a sanction?
Neither one answers the third question, and it is the one the
``thoughtmachine/host_port.py`` docstring got wrong for a long time:

    ``host_run()`` is *a* door, not the only one -- so which door is which,
    and what does each one actually guarantee?

The claim was false in a specific, checkable way: the docstring said
``host_port.py`` was "the ONLY module in ``thoughtmachine/`` or ``tools/``
permitted to import ``subprocess``", and the tree carried at least seven
spawning modules inside those very trees.  A prose claim with no test of its
own is exactly the species of claim that rots into a lie, so this guard pins
the claim to data and the data to the code:

1. :data:`DOORS` -- the inventory as DATA: module path, door KIND, one-line
   justification.  The three kinds are the three guarantees that actually
   exist in the tree:

   * ``gated chokepoint`` -- the spawn is refused unless identity, grant and
     policy say yes (``host_run()``); or it carries its own equivalent
     permission policy (``SandboxedExecution.run()``).
   * ``fixed argv internal`` -- a literal argv chosen by the code, never by a
     caller: no shell, no caller-supplied command.  Tracked here so that a
     reader can see it, not gate-checked, because there is nothing to gate.
   * ``ungated at spawn`` -- a spawn with no check at the spawn itself.  It is
     a KNOWN GAP, named as such.  It is not "approved design".

2. A predicate scan (:func:`spawn_sites`) over the census's own
   :data:`SCAN_ROOTS`, by AST -- never ``grep``, because every migrated module
   explains in prose *why* it has no door, and prose is not a spawn.  Every
   hit must be attributable to a listed door (:data:`DOORS`) or to a justified
   exception.  The exceptions are NOT restated here: they are the census's
   ``ALLOWED_OFFENDERS``, whose reasons that file already owns (and already
   keeps honest with its "an entry that no longer bites is a failure" rule).
   One accounting, two consumers.

3. Docstring parity, in BOTH directions.  The ``host_port.py`` module
   docstring carries the inventory as a machine-readable block
   (``INVENTORY | <kind> | <module path> | <reason>``).  A door that is in the
   code but not in the docstring fails, and a docstring line that no longer
   describes a door fails too.  Drift on either side is the same bug: a reader
   cannot tell what the host guarantees are.

Nothing here spawns anything, imports any scanned module, or touches the
filesystem outside a read of the tree.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

#: Repository root, derived from this file (``<root>/tests/<this file>``).
REPO_ROOT = Path(__file__).resolve().parents[1]

#: The module whose docstring makes the claim this file pins.
HOST_PORT_PATH = "thoughtmachine/host_port.py"

#: The census this inventory is reconciled against (parsed, never imported:
#: it is a pytest module, and importing it to read four constants would drag
#: its fixtures and its warnings into this guard's collection).
CENSUS_PATH = "tests/test_host_port_kill_switch.py"

# ---------------------------------------------------------------------------
# the door kinds -- the whole vocabulary, so an unknown kind cannot slip in
# ---------------------------------------------------------------------------

KIND_GATED = "gated chokepoint"
KIND_FIXED_ARGV = "fixed argv internal"
KIND_UNGATED = "ungated at spawn"

KINDS = (KIND_GATED, KIND_FIXED_ARGV, KIND_UNGATED)

# ---------------------------------------------------------------------------
# the inventory as DATA
# ---------------------------------------------------------------------------


class Door(NamedTuple):
    """One module that reaches the host process surface, and what guards it."""

    module: str
    kind: str
    why: str


#: Every module inside the census's scanned trees that spawns a host process.
#: Order is the docstring's order (the docstring is the normative copy).
DOORS: tuple[Door, ...] = (
    Door(
        "thoughtmachine/host_port.py",
        KIND_GATED,
        "host_run(): identity, kill switch, effective grant, credential-shaped "
        "env strip, cwd containment, argv typing, fail-closed PRE/POST audit",
    ),
    Door(
        "security/sandboxed_execution.py",
        KIND_GATED,
        "SandboxedExecution.run(): own permission / metacharacter / timeout "
        "policy, but no kill switch, no cwd containment, no host_port audit",
    ),
    Door(
        "tools/ci_read_tool.py",
        KIND_FIXED_ARGV,
        "git remote get-url, fixed argv, behind "
        "workspace_allows_host_resources (fail-closed)",
    ),
    Door(
        "tools/crash_forensics.py",
        KIND_FIXED_ARGV,
        "sysctl -n kern.boottime probe, fixed argv, timed out means unmeasurable",
    ),
    Door(
        "tools/workspace/worker_execution.py",
        KIND_FIXED_ARGV,
        "docker exec <container> kill <pid>, fixed argv, ungated, exceptions "
        "swallowed to a warning",
    ),
    Door(
        "thoughtmachine/doctor.py",
        KIND_FIXED_ARGV,
        "`thoughtmachine doctor` self-check probes (python3 / docker) through a "
        "local _run() helper",
    ),
    Door(
        "infra/containers/executor.py",
        KIND_FIXED_ARGV,
        "git show HEAD:requirements.txt while staging a build context, cwd set, "
        "no timeout",
    ),
)

#: Anti-vacuity floor: the inventory is worthless if the scan or the parser
#: silently sees nothing.  The tree carries seven doors today; MIN_DOORS is
#: seven, so that removing one on purpose is a deliberate edit here too.
MIN_DOORS = 7

#: Anti-vacuity floor for the scan itself: the seven doors spawn at least this
#: many times between them.  A predicate that matches nothing must not pass.
MIN_SPAWN_HITS = 8

# ---------------------------------------------------------------------------
# the predicate
# ---------------------------------------------------------------------------

#: ``subprocess`` constructors/helpers that start a process.  ``TimeoutExpired``
#: and ``PIPE`` are deliberately absent: ``tools/git_info_tool.py`` and
#: ``tools/mcp_server_connect.py`` import ``subprocess`` ONLY to catch
#: ``subprocess.TimeoutExpired`` and never spawn, which is why "imports
#: subprocess" is a census question and not a door question.
SPAWN_SUBPROCESS_ATTRS = frozenset(
    {
        "Popen",
        "run",
        "call",
        "check_call",
        "check_output",
        "getoutput",
        "getstatusoutput",
    }
)

#: ``os`` primitives that start a process.  ``os.system`` and ``os.popen`` are
#: the two the brief cares about; ``exec*`` / ``spawn*`` replace or start one.
SPAWN_OS_ATTRS = frozenset(
    {
        "system",
        "popen",
        "execv",
        "execve",
        "execl",
        "execvp",
        "execvpe",
        "execlp",
        "spawnv",
        "spawnl",
        "spawnvp",
        "spawnlp",
        "posix_spawn",
        "posix_spawnp",
    }
)


class Spawn(NamedTuple):
    """One spawn construct found in a file."""

    path: str
    line: int
    what: str


def _dotted(node: ast.AST) -> str:
    """Best-effort dotted name of an expression node (no evaluation)."""
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return ""


def spawn_sites(source: str, path: str = "<string>") -> list[Spawn]:
    """Every host-process spawn in ``source``, by AST.

    Three shapes count, and nothing else does:

    * ``subprocess.<SPAWN_SUBPROCESS_ATTRS>(...)``
    * ``os.<SPAWN_OS_ATTRS>(...)``
    * any call carrying a literal ``shell=True`` keyword -- a shell is a shell
      whichever helper receives it, and this is the shape that catches a
      ``shell=True`` handed to something other than ``subprocess``.

    Docstrings, comments and string literals are not calls, so the prose that
    every migrated module carries ("never shell=True", "instead of
    subprocess.run") is not a hit.  That is the whole reason this is AST-based
    rather than a regex over source text.
    """
    tree = ast.parse(source, filename=path)
    found: list[Spawn] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _dotted(node.func)
        shell = any(
            kw.arg == "shell"
            and isinstance(kw.value, ast.Constant)
            and kw.value.value is True
            for kw in node.keywords
        )
        head, _sep, attr = name.partition(".")
        hit = ""
        if (head == "subprocess" and attr in SPAWN_SUBPROCESS_ATTRS) or (
            head == "os" and attr in SPAWN_OS_ATTRS
        ):
            hit = name
        if hit or shell:
            found.append(Spawn(path, node.lineno, f"{name}(shell=True)" if shell else name))
    # Source (line) order: a report of spawn sites is read top to bottom, and
    # every assertion in this file states its expectation in that same order.
    found.sort(key=lambda s: (s.line, s.what))
    return found


def _python_files(root: Path, rel_root: str) -> Iterator[tuple[str, Path]]:
    """Yield ``(repo_relative_path, path)`` for every ``*.py`` under a root."""
    base = root / rel_root
    if not base.is_dir():
        return
    for path in sorted(base.rglob("*.py")):
        if any(part in {"__pycache__", "node_modules", ".venv"} for part in path.parts):
            continue
        yield path.relative_to(root).as_posix(), path


def spawn_files(root: Path | None = None) -> dict[str, list[Spawn]]:
    """``{repo-relative path: spawns}`` over the census's scanned trees.

    A file that cannot be parsed is a file that was not scanned, so it raises:
    fail-closed, exactly as the census does it.
    """
    root = root or REPO_ROOT
    result: dict[str, list[Spawn]] = {}
    for rel_root in census_data()["SCAN_ROOTS"]:
        for rel, path in _python_files(root, rel_root):
            source = path.read_text(encoding="utf-8", errors="replace")
            try:
                sites = spawn_sites(source, rel)
            except SyntaxError as exc:  # pragma: no cover - unparseable source
                pytest.fail(f"{rel} cannot be parsed, so it cannot be attributed: {exc}")
            if sites:
                result[rel] = sites
    return result


# ---------------------------------------------------------------------------
# the census, read as data (never imported)
# ---------------------------------------------------------------------------


_CENSUS_CACHE: dict[str, tuple | list | dict] = {}


def census_data(root: Path | None = None) -> dict[str, tuple | list]:
    """Read ``SCAN_ROOTS`` / ``SANCTIONED_MODULES`` / ``ALLOWED_OFFENDERS``.

    The census owns these three accounts (and its own anti-rot rule keeps the
    allowlist honest), so this guard READS them instead of restating them: one
    accounting, two consumers.  Parsed with ``ast.literal_eval`` off the module
    source -- no import, no fixtures, no side effects.
    """
    if _CENSUS_CACHE:
        return _CENSUS_CACHE
    path = REPO_ROOT / CENSUS_PATH
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=CENSUS_PATH)
    wanted = {"SCAN_ROOTS", "SANCTIONED_MODULES", "ALLOWED_OFFENDERS"}
    for node in tree.body:
        target = None
        value = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            if isinstance(node.targets[0], ast.Name):
                target = node.targets[0].id
                value = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target = node.target.id
            value = node.value
        if target in wanted and value is not None:
            _CENSUS_CACHE[target] = ast.literal_eval(value)
    missing = wanted - set(_CENSUS_CACHE)
    assert not missing, f"{CENSUS_PATH} no longer defines {sorted(missing)}"
    return _CENSUS_CACHE


def census_allowlisted() -> dict[str, str]:
    """``{path: reason}`` from the census allowlist (reasons owned there)."""
    return dict(census_data()["ALLOWED_OFFENDERS"])


# ---------------------------------------------------------------------------
# the docstring block
# ---------------------------------------------------------------------------

#: ``    INVENTORY | <kind> | <module path> | <reason>`` -- one line per door.
INVENTORY_LINE = re.compile(
    r"^\s*INVENTORY\s*\|\s*(?P<kind>[a-z][a-z \-]*[a-z])\s*\|\s*"
    r"(?P<module>[A-Za-z0-9_./]+\.py)\s*\|\s*(?P<why>.+?)\s*$",
    re.MULTILINE,
)


def docstring_doors() -> list[tuple[str, str, str]]:
    """Parse the inventory block out of the ``host_port.py`` module docstring."""
    source = (REPO_ROOT / HOST_PORT_PATH).read_text(encoding="utf-8")
    module_doc = ast.get_docstring(ast.parse(source, filename=HOST_PORT_PATH)) or ""
    return [
        (m.group("kind"), m.group("module"), m.group("why"))
        for m in INVENTORY_LINE.finditer(module_doc)
    ]


#: The count words a prose claim may use: ``one`` .. ``ten``.
COUNT_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}

#: A numeric count claim about doors or kinds: ``eight doors``, ``3 kinds``.
DOOR_COUNT_CLAIM = re.compile(
    r"\b(" + "|".join([*COUNT_WORDS, r"\d+"]) + r")\s+(doors?|kinds?)\b"
)


def door_count_claims(text: str) -> list[tuple[int, str]]:
    """Every ``<count> door(s)`` / ``<count> kind(s)`` claim in prose.

    The INVENTORY block is skipped: the table states one door per line and its
    reasons may mention doors, but a table row is not a summary -- the block is
    pinned separately by :func:`docstring_doors`.  What this reads is the prose
    AROUND the table, the sentence a reader takes at face value instead of
    counting the rows.

    Returns ``(count, matched phrase)`` in file order, with the count resolved
    to an int (``"three doors"`` -> ``(3, "three doors")``).
    """
    claims: list[tuple[int, str]] = []
    for line in text.splitlines():
        if line.strip().startswith("INVENTORY |"):
            continue
        for match in DOOR_COUNT_CLAIM.finditer(line):
            word = match.group(1)
            count = int(word) if word.isdigit() else COUNT_WORDS[word]
            claims.append((count, match.group(0)))
    return claims


# ═══════════════════════════════════════════════════════════════════════════
# the predicate itself
# ═══════════════════════════════════════════════════════════════════════════


class TestPredicate:
    """The scanner must see real spawns and must not see prose."""

    def test_finds_each_predicate_shape(self) -> None:
        source = (
            "import os\n"
            "import subprocess\n"
            "subprocess.Popen(['x'])\n"
            "subprocess.run(['x'])\n"
            "subprocess.call(['x'])\n"
            "subprocess.check_output(['x'])\n"
            "os.system('x')\n"
            "os.popen('x')\n"
            "subprocess.Popen('x', shell=True)\n"
        )
        what = [s.what for s in spawn_sites(source)]
        assert what == [
            "subprocess.Popen",
            "subprocess.run",
            "subprocess.call",
            "subprocess.check_output",
            "os.system",
            "os.popen",
            "subprocess.Popen(shell=True)",
        ]

    def test_prose_is_not_a_spawn(self) -> None:
        """The words "subprocess.run" and "shell=True" in prose are not calls."""
        source = (
            '"""Never use subprocess.run(..., shell=True) here."""\n'
            "# subprocess.Popen(['x']) is what this module used to do\n"
            "MESSAGE = 'shell=True requires a command string'\n"
            "def f():\n"
            "    '''os.system('x') would be the old way.'''\n"
            "    return MESSAGE\n"
        )
        assert spawn_sites(source) == []

    def test_shell_true_is_caught_outside_subprocess(self) -> None:
        """A ``shell=True`` handed to anything is a hit, not only to subprocess."""
        source = "import host_port\nhost_port.host_run('ls', shell=True)\n"
        assert [s.what for s in spawn_sites(source)] == ["host_port.host_run(shell=True)"]

    def test_unparseable_source_raises(self) -> None:
        with pytest.raises(SyntaxError):
            spawn_sites("def broken(:\n")

    def test_scan_is_not_vacuous(self) -> None:
        found = spawn_files()
        hits = sum(len(v) for v in found.values())
        assert hits >= MIN_SPAWN_HITS, (
            f"the predicate found only {hits} spawn sites in the scanned trees; "
            "either the predicate broke or the tree did"
        )
        assert len(found) >= 5, f"only {len(found)} files with spawns: {sorted(found)}"


# ═══════════════════════════════════════════════════════════════════════════
# every hit is attributable
# ═══════════════════════════════════════════════════════════════════════════


class TestAttribution:
    """Each spawn is either a listed door or a justified exception."""

    def test_every_spawning_module_is_a_door_or_a_census_exception(self) -> None:
        doors = {d.module for d in DOORS}
        # Justified exceptions, read from the census and never restated here:
        # ALLOWED_OFFENDERS carries a reason per path, and SANCTIONED_MODULES is
        # the census's by-name sanction list (``tools/host_bash_tool.py`` is on
        # it because its only hit is ``shell=True`` handed to ``host_run()``,
        # which is a call INTO the chokepoint, not a spawn).
        justified = set(census_allowlisted()) | set(census_data()["SANCTIONED_MODULES"])
        unattributed = sorted(set(spawn_files()) - doors - set(justified))
        assert not unattributed, (
            "these modules spawn a host process and are not in the door "
            f"inventory nor justified in {CENSUS_PATH} ALLOWED_OFFENDERS: "
            f"{unattributed}"
        )

    def test_os_system_in_a_new_file_is_caught(self, monkeypatch, tmp_path) -> None:
        """A brand-new module calling ``os.system`` cannot ride on an old entry."""
        (tmp_path / "thoughtmachine").mkdir()
        (tmp_path / "brand_new_door.py").write_text(
            "import os\n\nos.system('id')\n", encoding="utf-8"
        )
        monkeypatch.setattr(
            # root only: the census roots are directories, so add the root itself
            # by pointing the scan at a tree that contains the new file.
            "tests.test_host_execution_door_inventory.census_data",
            lambda root=None: {"SCAN_ROOTS": ("",), "SANCTIONED_MODULES": (),
                               "ALLOWED_OFFENDERS": ()},
        )
        found = spawn_files(tmp_path)
        assert "brand_new_door.py" in found
        assert [s.what for s in found["brand_new_door.py"]] == ["os.system"]

    def test_shell_true_in_an_already_listed_module_is_caught(self) -> None:
        """A second spawn in a listed module is visible, not absorbed.

        Attribution is per FILE, so a new call site inside a module that is
        already in the inventory would otherwise hide behind the existing
        entry.  The census pins the per-file totals that close that hole; this
        guard closes it from the other side by proving the predicate reports
        every site it finds, so a changed count is always accompanied by a
        visible new line number rather than a silent migration.
        """
        source = (
            "import subprocess\n"
            "subprocess.run(['git', 'status'])\n"
            "subprocess.Popen('ls', shell=True)\n"
        )
        sites = spawn_sites(source)
        assert len(sites) == 2, sites
        assert sites[1].what == "subprocess.Popen(shell=True)"


# ═══════════════════════════════════════════════════════════════════════════
# the data is honest
# ═══════════════════════════════════════════════════════════════════════════


class TestData:
    """The inventory as DATA must describe the code that exists."""

    def test_kinds_are_from_the_vocabulary(self) -> None:
        for door in DOORS:
            assert door.kind in KINDS, f"{door.module}: unknown kind {door.kind!r}"

    def test_every_door_has_a_justification(self) -> None:
        for door in DOORS:
            assert door.why.strip(), f"{door.module}: no justification"
            assert len(door.why) > 20, f"{door.module}: justification is a stub"

    def test_no_duplicate_entries(self) -> None:
        modules = [d.module for d in DOORS]
        assert len(modules) == len(set(modules)), f"duplicates: {modules}"

    def test_inventory_is_not_vacuous(self) -> None:
        assert len(DOORS) >= MIN_DOORS

    def test_every_door_exists_on_disk(self) -> None:
        missing = [d.module for d in DOORS if not (REPO_ROOT / d.module).is_file()]
        assert not missing, f"inventory names modules that do not exist: {missing}"

    def test_every_door_still_spawns(self) -> None:
        """An entry that no longer bites is a lie, not a door."""
        found = spawn_files()
        silent = sorted({d.module for d in DOORS} - set(found))
        assert not silent, (
            f"these modules are inventoried as doors but no longer spawn "
            f"anything: {silent} -- delete the entry and the docstring line"
        )

    def test_every_door_is_known_to_the_census(self) -> None:
        """No third accounting: the census must already know the module."""
        sanctioned = set(census_data()["SANCTIONED_MODULES"])
        allowlisted = set(census_allowlisted())
        unknown = sorted({d.module for d in DOORS} - sanctioned - allowlisted)
        assert not unknown, (
            f"these doors are unknown to {CENSUS_PATH} (SANCTIONED_MODULES / "
            f"ALLOWED_OFFENDERS): {unknown}"
        )


# ═══════════════════════════════════════════════════════════════════════════
# docstring parity, BOTH directions
# ═══════════════════════════════════════════════════════════════════════════


class TestDocstringParity:
    """``host_port.py``'s claim and this file's data are the same claim."""

    def test_docstring_publishes_an_inventory(self) -> None:
        lines = docstring_doors()
        assert len(lines) >= MIN_DOORS, (
            f"{HOST_PORT_PATH} docstring carries {len(lines)} INVENTORY lines; "
            "the block is the normative copy and must not be dropped"
        )
        for kind, module, why in lines:
            assert kind in KINDS, f"{module}: unknown kind {kind!r} in the docstring"
            assert why.strip(), f"{module}: empty justification in the docstring"

    def test_docstring_does_not_promise_a_single_door(self) -> None:
        """The exact false claim this guard was written for."""
        source = (REPO_ROOT / HOST_PORT_PATH).read_text(encoding="utf-8")
        doc = ast.get_docstring(ast.parse(source, filename=HOST_PORT_PATH)) or ""
        for claim in (
            "the single host-execution port",
            "the ONLY module in",
            "exactly ONE door",
        ):
            assert claim not in doc, (
                f"{HOST_PORT_PATH} docstring re-states the refuted claim "
                f"{claim!r}: the tree has {len(DOORS)} inventoried doors"
            )

    def test_prose_door_and_kind_counts_match_the_inventory(self) -> None:
        """The sentence that SUMMARISES the table must count the table.

        The INVENTORY block is pinned line by line, but nothing pinned the
        prose above it -- which is how ``The tree has three doors`` outlived
        an eight-door inventory: a reader who trusts the summary never counts
        the rows.  A summary count is a claim like any other, so it is checked
        against the same data (:data:`DOORS`, :data:`KINDS`).
        """
        source = (REPO_ROOT / HOST_PORT_PATH).read_text(encoding="utf-8")
        doc = ast.get_docstring(ast.parse(source, filename=HOST_PORT_PATH)) or ""
        claims = door_count_claims(doc)
        door_claims = [c for c in claims if c[1].split()[-1].startswith("door")]
        kind_claims = [c for c in claims if c[1].split()[-1].startswith("kind")]
        assert door_claims, (
            f"{HOST_PORT_PATH} docstring makes no door-count claim at all, so "
            "this guard is blind; the summary must state how many doors there "
            f"are (the inventory lists {len(DOORS)})"
        )
        for claimed, phrase in door_claims:
            assert claimed == len(DOORS), (
                f"{HOST_PORT_PATH} docstring says {phrase!r}, claiming {claimed} "
                f"doors, but the inventory lists {len(DOORS)}"
            )
        for claimed, phrase in kind_claims:
            assert claimed == len(KINDS), (
                f"{HOST_PORT_PATH} docstring says {phrase!r}, claiming {claimed} "
                f"kinds, but KINDS carries {len(KINDS)}"
            )

    def test_door_count_guard_bites_on_the_defect_it_was_written_for(self) -> None:
        """A guard that cannot fail on its own defect is not a guard.

        The pre-fix docstring read ``The tree has three doors and they do not
        carry the same guarantees.`` over an eight-door inventory.  The helper
        must see exactly one claim of ``3`` in that sentence, and ``3`` must
        differ from ``len(DOORS)`` -- that difference is what makes the
        assertion above able to fail, so it is asserted, not assumed.
        """
        claims = door_count_claims(
            "The tree has three doors and they do not carry the same guarantees."
        )
        assert claims == [(3, "three doors")], claims
        assert 3 != len(DOORS), (
            f"the pre-fix claim of three doors equals len(DOORS)={len(DOORS)}; "
            "this control no longer proves the guard bites"
        )

    def test_docstring_matches_the_data_module_for_module(self) -> None:
        documented = {module for _kind, module, _why in docstring_doors()}
        listed = {d.module for d in DOORS}
        assert documented == listed, (
            "the docstring inventory and this file's DOORS disagree; "
            f"documented but not listed: {sorted(documented - listed)}; "
            f"listed but not documented: {sorted(listed - documented)}"
        )

    def test_docstring_kinds_match_the_data(self) -> None:
        by_module = {d.module: d.kind for d in DOORS}
        for kind, module, _why in docstring_doors():
            if module in by_module:
                assert kind == by_module[module], (
                    f"{module}: docstring says {kind!r}, data says "
                    f"{by_module[module]!r}"
                )


# ═══════════════════════════════════════════════════════════════════════════
# the known, non-inventoried gap
# ═══════════════════════════════════════════════════════════════════════════


class TestKnownGapsAreNamed:
    """The gaps outside the scanned trees are stated, not silently absent."""

    def test_the_docstring_names_what_is_outside_the_inventory(self) -> None:
        source = (REPO_ROOT / HOST_PORT_PATH).read_text(encoding="utf-8")
        doc = ast.get_docstring(ast.parse(source, filename=HOST_PORT_PATH)) or ""
        assert "OUTSIDE that inventory" in doc
        # The four named-outside surfaces the census also cannot see.
        for name in ("start_windows.py", "web_ui/backend/server.py", "test_client.py"):
            assert name in doc, f"{name} is not named in the host_port docstring"

    def test_the_two_caller_modules_are_not_inventoried_as_doors(self) -> None:
        """A caller of the port is not a door, and must not be inventoried as one.

        ``tools/mcp_client.py`` joined this list when its stdio child moved onto
        ``host_run_async(grain='mcp', client_type='mcp')``: the spawn happens in
        ``thoughtmachine/host_port.py``, which is already door number one.
        """
        modules = {d.module for d in DOORS}
        for caller in (
            "tools/host_bash_tool.py",
            "tools/workspace/worktree_defaults.py",
            "tools/mcp_client.py",
        ):
            assert caller not in modules, (
                f"{caller} calls host_run()/host_run_async(); it is not a door and "
                "must not be inventoried as one"
            )
