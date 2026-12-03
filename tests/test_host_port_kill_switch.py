# tests/test_host_port_kill_switch.py
"""CI AST kill-switch: no module in a scanned tree may reach the host directly.

Every host process is supposed to funnel through ``thoughtmachine/host_port.py``
(``host_run()`` / ``host_run_async()``), which is where the grain check, the
audit record and the resource policy live.  A stray ``import subprocess`` or a
bare ``os.system`` is the first half of a chokepoint bypass: the import (or the
call) is a declaration of intent, and it lands long before the call that quietly
stops being gated.

This guard parses source with :mod:`ast` -- never ``grep``, never an import of
the modules it scans -- so it is fast, deterministic and side-effect free, and
so that the word ``subprocess`` inside a docstring or a comment (every migrated
module explains *why* it has none) is not mistaken for the construct itself.

Rules pinned here
-----------------
1. Only :data:`SANCTIONED_MODULES` -- ``tools/host_resource_policy.py``,
   ``tools/host_bash_tool.py`` and ``thoughtmachine/host_port.py`` -- may touch
   the host process surface inside the :data:`SCAN_ROOTS` trees.  They are the
   policy checker, the host-run bridge and the chokepoint itself; everything
   else must call ``host_run()``.
2. Every other offender must appear in :data:`ALLOWED_OFFENDERS` by its exact
   repository-relative path with the reason it still needs the surface.  The
   allowlist is a path -> reason map matched by whole string: no prefixes, no
   globs, no directory entries (a prefix would silently cover files that do not
   exist yet).
3. Fail-closed.  A file that is not sanctioned and not allowlisted fails, and a
   file that cannot be parsed fails too (``ScanError``): an unparseable module is
   an unscanned module, and an unscanned module could hold anything.
4. The guard bites.  Synthetic fixtures prove that ``import subprocess``,
   ``subprocess.Popen(...)`` and ``os.system(...)`` are all flagged, and that the
   same words in a docstring or a comment are not.
5. The allowlist cannot rot: no duplicates, and every entry must exist on disk
   *and* still produce hits.  An entry that no longer bites is itself a failure.
"""

from __future__ import annotations

import ast
import tempfile
import textwrap
from pathlib import Path
from typing import Iterable, NamedTuple

import pytest

#: Repository root, derived from this file (``<root>/tests/<this file>``).
REPO_ROOT = Path(__file__).resolve().parents[1]

#: Directories scanned for a direct host-process surface (recursively), in
#: alphabetical order: the eight source trees that ship Python which can spawn.
#: ``thoughtmachine/host_port.py`` -- the chokepoint itself -- is inside
#: ``thoughtmachine`` and is named in :data:`SANCTIONED_MODULES` rather than
#: excused by a hole in the roots.
#:
#: Two gaps are named rather than papered over.  ``tests/`` is the deliberate
#: exclusion (589 ``*.py`` files): spawning is the thing under test there, so a
#: fixture that runs a subprocess is doing its job.  The five top-level ``*.py``
#: files at the project root (``start_windows.py`` among them, and it imports
#: ``subprocess``) sit outside a directory-only tuple and are not scanned.
SCAN_ROOTS = (
    "agent",
    "infra",
    "mcp_examples",
    "scripts",
    "security",
    "thoughtmachine",
    "tools",
    "web_ui",
)


# ---------------------------------------------------------------------------
# the sanctioned surface: permitted by name, unconditionally
# ---------------------------------------------------------------------------

SANCTIONED_MODULES = (
    "tools/host_resource_policy.py",
    "tools/host_bash_tool.py",
    # The chokepoint: host_run() / host_run_async() live here, so this is the
    # one module that is *supposed* to import subprocess and spawn.
    "thoughtmachine/host_port.py",
)


# ---------------------------------------------------------------------------
# the allowlist: path -> reason, exact string match, one entry per file
# ---------------------------------------------------------------------------

ALLOWED_OFFENDERS: tuple[tuple[str, str], ...] = (
    (
        "infra/containers/executor.py",
        "docker image rebuild reads the committed requirements through a "
        "`subprocess.run([\"git\", \"show\", \"HEAD:requirements.txt\"])` call "
        "(line 1310, `cwd=` the workspace, no timeout) instead of GitReadTool / "
        "SandboxedExecution, and never calls host_run(); that path therefore has "
        "neither the grain check nor the kill switch. Tracked debt, not approved "
        "design.",
    ),
    (
        "infra/workspace_lifecycle_manager.py",
        "`import subprocess` at line 38 with no call site anywhere in the module "
        "(grep for `subprocess` finds the import and the module docstring, and "
        "nothing else). Tracked debt: delete the import, then delete this "
        "entry.",
    ),
    (
        "mcp_examples/test_client.py",
        "hand-run example client: `subprocess.Popen([sys.executable, "
        "\"internet_search_server.py\"], stdin/stdout/stderr=PIPE, text=True)` at "
        "lines 68 and 126 drives the example MCP stdio server through the "
        "handshake. Imported by nothing outside ``mcp_examples/`` and absent from "
        "[project.scripts], so no agent tool call reaches it. Tracked debt, not "
        "approved design.",
    ),
    (
        "scripts/ci_assert_collected.py",
        "CI anti-vacuity step: `subprocess.run([sys.executable, \"-m\", "
        "\"pytest\", \"--collect-only\", \"-q\", <targets>], capture_output=True, "
        "text=True)` at line 143 counts the collected tests. Invoked as `python "
        "scripts/ci_assert_collected.py` from .github/workflows/platform-matrix.yml "
        "and platform-matrix-macos.yml -- a CI path, not a tool path. Tracked debt, "
        "not approved design.",
    ),
    (
        "scripts/ci_doctor_poller.py",
        "CI helper with no caller in the tree today (grep finds the filename only "
        "inside this file): `subprocess.run([\"pkill\", \"-f\", "
        "\"web_ui.backend.server\"])` at line 118 in cleanup(), and "
        "`subprocess.Popen(shlex.split(args.doctor_cmd), stdout=<log file>, "
        "stderr=STDOUT)` at line 157 -- both aimed at the doctor wrapper's own "
        "process tree. Tracked debt, not approved design.",
    ),
    (
        "scripts/doctor_checks.py",
        "host health probes: the `_run()` helper (`subprocess.run` at line 52, "
        "captured text, per-call timeout) runs `id -nG`, `docker info/ps/rm`, `ss "
        "-ltn`, `lsof`, `node --version`, `python3 -c ...` and `pip install -r "
        "requirements`. Reached from .github/workflows/cross-platform-smoke.yml, "
        "install_thoughtmachine.sh:294 and `thoughtmachine/doctor.py:32` (`from "
        "scripts import doctor_checks`) -- and doctor.py is the audited "
        "off-the-tool-path launcher pinned by "
        "test_doctor_exception_stays_off_the_tool_path. Tracked debt, not approved "
        "design.",
    ),
    (
        "scripts/gen_handoff.py",
        "onboarding/knowledge-base generator: `subprocess.check_output(args, "
        "text=True, encoding=\"utf-8\")` at line 86 behind `sh()`, whose only "
        "callers are `git rev-parse --show-toplevel`, `git rev-parse --short dev` "
        "and `git log -1/-5 dev` (lines 302-323). Run by hand and from tests; "
        "nothing in agent/, tools/ or web_ui/ imports it. Tracked debt, not "
        "approved design.",
    ),
    (
        "scripts/kb_audit.py",
        "hand/CI knowledge-base audit (`python scripts/kb_audit.py`): `import "
        "subprocess` at line 56, then `subprocess.run` of `git -C <repo> "
        "rev-parse --is-inside-work-tree` (timeout=30) at line 194 and of `git -C "
        "<repo> -c safe.directory=* log --since=<date> --name-only "
        "--pretty=format: -- <path>` (timeout=120) at line 209.  Nothing in "
        "agent/, tools/ or web_ui/ imports it and it is absent from "
        "[project.scripts].  NOT migrated because no read-only git grain fits: "
        "AUTHORIZED_VALUES['git'] holds only the write tiers (the port is "
        "argv-blind, so a `read` grain is refused by design) and a hand/CI script "
        "has no registered session, so it would have to supply its own "
        "effective_permissions to be let in.  Tracked debt, not approved design; "
        "the exit condition is a read-only git grain in the port.",
    ),
    (
        "scripts/mutation_gate.py",
        "spawns a fresh interpreter to import the mutated module (in-process "
        "pytest would read a cached module and prove nothing); a developer/CI "
        "script with no agent session, so the host-resource kill switch cannot "
        "apply",
    ),
    (
        "scripts/tm_witness.py",
        "the witness is the launch gate itself: after fork() it arms "
        "PR_SET_PDEATHSIG, clears the inherited mask and `os.execv`s the "
        "backend, then must keep a supervised live child (sigwaitinfo + "
        "waitpid) that has to survive as a running process -- host_run() "
        "cannot express that because it returns a finished result.",
    ),
    (
        "scripts/verify_fix.py",
        "red-before gate documented in scripts/verify_fix.md: `_git()` spawns `git "
        "<args>` with a timeout (line 399) plus `git rev-parse --show-toplevel` "
        "(line 409), and `run_pytest()` spawns `[sys.executable, \"-m\", "
        "\"pytest\", <selector>, \"-q\"]` (line 488) in a throwaway worktree. A "
        "human/CI verification path, not a tool path. Tracked debt, not approved "
        "design.",
    ),
    (
        "security/sandboxed_execution.py",
        "SandboxedExecution.run() spawns the command itself via `subprocess.run` "
        "(line 145, with its own permission / metachar / timeout policy), so the "
        "module is a second chokepoint that never calls host_run() and the kill "
        "switch and cwd containment do not apply on that path. Tracked debt, not "
        "approved design.",
    ),
    (
        "thoughtmachine/doctor.py",
        "`thoughtmachine doctor` self-check: its function-local `_run()` helper "
        "shells out to python3/docker (`subprocess.run` at line 47, with "
        "`subprocess.CompletedProcess` annotated at line 45) to report host "
        "health. A dev/ops diagnostic invoked by the human launcher "
        "(`python3 -m thoughtmachine.doctor`), not reachable from an agent tool "
        "call -- and that reachability claim is itself pinned by "
        "test_doctor_exception_stays_off_the_tool_path in "
        "tests/test_tool_import_declaration_match.py. Tracked debt, not approved "
        "design: migrate it onto host_run() the day it becomes reachable.",
    ),
    (
        "tools/ci_read_tool.py",
        "resolves the repository origin with `subprocess.run([\"git\", "
        "\"remote\", \"get-url\", \"origin\"])` (line 260) after the "
        "`allow-host-resources` precheck at lines 250-258; the git lookup itself "
        "is not routed through host_run() yet.",
    ),
    (
        "tools/crash_forensics.py",
        "`subprocess.run(['sysctl', '-n', 'kern.boottime'])` in "
        "`_boot_id_from_sysctl` is a read-only, fixed-argv kernel query: no "
        "shell, no agent-supplied input, no cwd, no inherited credential "
        "env, and it is reached exclusively where procfs is absent "
        "(macOS/BSD), where it is the sole channel that yields a boot "
        "identity -- without it a reboot is indistinguishable from a crash. "
        "Not migrated to host_run() because NO GRAIN FITS: "
        "AUTHORIZED_VALUES offers host_bash:allow (burning the highest "
        "privilege on the lowest-risk call), mcp, network and git:write -- "
        "and git is deliberately argv-blind, so spending it here would be "
        "the exact careless-caller hole step 1 of the port exists to close. "
        "Declared as debt in tests/test_tool_host_execution_gate.py "
        "DECLARATIONS, where the exit condition is named: a read-only "
        "host-fact grain, or a native (non-spawning) boot clock."
    ),
    (
        "tools/git_info_tool.py",
        "exempted for its `import subprocess` and nothing else: the module names "
        "`subprocess.TimeoutExpired` only in `except` clauses (the "
        "`_git_repo_root` availability mapping, and the fail-closed re-raise in "
        "`_run_git`) but spawns nothing -- every git command goes through "
        "SandboxedExecution / `_run_git_raw`. The import is the tripwire: it "
        "stays a counted site, so a real spawn added here is a new site, not a "
        "silent ride on this entry.",
    ),
    (
        "tools/git_write_tool.py",
        "exempted for its `import subprocess` and nothing else: one `except "
        "(subprocess.TimeoutExpired, TimeoutError)` clause in the "
        "`_git_repo_root` availability mapping, so the class name is mentioned "
        "and no process is started -- every git spawn goes through "
        "GitReadTool._run_git / SandboxedExecution. The import stays a counted "
        "site, so a real spawn added here is a new site.",
    ),
    (
        "tools/mcp_client.py",
        "documented async deferral: StdioMCPClient.start() needs a long-lived "
        "child (`subprocess.Popen` at line 239) and host_run_async() is still a "
        "signature-only stub raising NotImplementedError.",
    ),
    (
        "tools/mcp_server_connect.py",
        "exempted for its `import subprocess` and nothing else: it catches the "
        "`subprocess.TimeoutExpired` that SandboxedExecution.run() raises around "
        "the MCP handshake, so the class name is mentioned and no process is "
        "started here -- the executor owns the process. The import stays a "
        "counted site, so a real spawn added here is a new site.",
    ),
    (
        "tools/workspace/worker_execution.py",
        "container teardown fallback: `docker exec <id> kill <pid>` via "
        "`subprocess.run` (line 387) in terminate_all().",
    ),
    (
        "web_ui/backend/server.py",
        "three import-time `subprocess.run` git lookups (`git rev-parse HEAD` "
        "line 456, `git rev-parse --abbrev-ref HEAD` line 478, `git status "
        "--porcelain` line 497, each `timeout=5.0`) feeding the /health payload, "
        "plus the frontend build at line 6837 (`vite build`, else `npm run "
        "build`, `timeout=120`, PATH prefixed with node_modules/.bin, "
        "`subprocess.TimeoutExpired` handled at line 6853). None of them consults "
        "the host permission grains and none calls host_run(). Tracked debt, not "
        "approved design.",
    ),
    (
        "web_ui/backend/tests/test_auth_boundary.py",
        "test-only surface: `test_the_trust_flag_is_false_on_a_fresh_import` runs "
        "`sys.executable -c ...` (line 582, `timeout=180`) because a fresh "
        "import is the only way to read the shipped default; routing it through "
        "host_run() would change what the test measures and it is not a "
        "production surface. Tracked debt, not approved design.",
    ),
)


# ---------------------------------------------------------------------------
# the census: how many sites each exempted file is allowed to carry
# ---------------------------------------------------------------------------

#: ``ALLOWED_OFFENDERS`` path -> the number of :class:`Site` objects
#: :func:`scan_source` records for that file.  The allowlist above excuses a file;
#: this pins how much host-process surface that excusal covers, so a second,
#: third or tenth ``subprocess.run`` added to an already-exempted file is a
#: failure and not a silent ride on the old entry.  It is deliberately exact in
#: BOTH directions: one site more is red, and one site fewer is red too -- the
#: pin may only ever be tightened deliberately, never drift.  Measured by running
#: this module's own scanner -- with :data:`SPAWN_SUBPROCESS_ATTRS` in force --
#: over the real tree on 2026-12-03: 51 sites in 23 files (48 in 22 before
#: ``scripts/kb_audit.py`` was exempted), 49 of them across these 22
#: pins plus 2 in the sanctioned
#: ``thoughtmachine/host_port.py``.  The pre-whitelist census was 77 sites in
#: the then-21 files; the 31 that went away were exception classes, the
#: completed-result record and the stdio constants, none of which can spawn.
PINNED_SITE_COUNTS: dict[str, int] = {
    "infra/containers/executor.py": 2,
    "infra/workspace_lifecycle_manager.py": 1,
    "mcp_examples/test_client.py": 3,
    "scripts/ci_assert_collected.py": 2,
    "scripts/ci_doctor_poller.py": 4,
    "scripts/doctor_checks.py": 2,
    "scripts/gen_handoff.py": 2,
    "scripts/kb_audit.py": 3,
    "scripts/mutation_gate.py": 3,
    "scripts/tm_witness.py": 1,
    "scripts/verify_fix.py": 4,
    "security/sandboxed_execution.py": 2,
    "thoughtmachine/doctor.py": 2,
    "tools/ci_read_tool.py": 2,
    "tools/crash_forensics.py": 2,
    "tools/git_info_tool.py": 1,
    "tools/git_write_tool.py": 1,
    "tools/mcp_client.py": 2,
    "tools/mcp_server_connect.py": 1,
    "tools/workspace/worker_execution.py": 2,
    "web_ui/backend/server.py": 5,
    "web_ui/backend/tests/test_auth_boundary.py": 2,
}


# ---------------------------------------------------------------------------
# the dangerous surface, as AST names
# ---------------------------------------------------------------------------

#: ``os`` entry points that start a process.  ``os`` is imported everywhere for
#: path work, so only these names -- and only these -- count as an offender.
DANGER_OS_NAMES = frozenset(
    {"system", "popen"}
    | {f"exec{v}" for v in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")}
    | {f"spawn{v}" for v in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")}
)

#: ``subprocess`` attributes that can start a process -- the symmetry of
#: :data:`DANGER_OS_NAMES` for the other module that spawns.  ``subprocess`` is
#: imported to *catch* its exceptions at least as often as to spawn with, so only
#: these names count as a site; naming or catching an exception class
#: (``TimeoutExpired``, ``CalledProcessError``, ``SubprocessError``), annotating
#: a finished result (``CompletedProcess``) or passing a stdio constant
#: (``PIPE``, ``STDOUT``, ``DEVNULL``) cannot execute anything.  The
#: ``import subprocess`` / ``from subprocess import ...`` form stays a site
#: (see :func:`_collect_import_bindings`), which is what keeps this narrowing
#: from becoming a hole: a new file that wants to spawn must import
#: ``subprocess`` and is flagged on the import, and a new ``subprocess.run`` in an
#: already-exempted file is flagged as a new site.  Nothing that can spawn stops
#: counting -- only symbols that cannot execute anything do.
SPAWN_SUBPROCESS_ATTRS = frozenset(
    {"Popen", "run", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
)


# ---------------------------------------------------------------------------
# the scanner: a plain function over a list of paths, so CI and tests share it
# ---------------------------------------------------------------------------


class Site(NamedTuple):
    """One offending construct: its line number and a readable description."""

    lineno: int
    construct: str


class ScanError(RuntimeError):
    """Raised when a scanned file cannot be parsed (fail-closed)."""


class _Bindings(NamedTuple):
    subprocess_names: set[str]
    os_module_names: set[str]
    os_function_names: set[str]


def _root(module_name: str) -> str:
    """Return the top-level package of a dotted module path."""
    return module_name.split(".")[0]


def _collect_import_bindings(tree: ast.AST, origin: str) -> tuple[list[Site], _Bindings]:
    """Walk every import in the module -- header, function body, ``try`` block."""
    sites: list[Site] = []
    bindings = _Bindings(set(), set(), set())

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = _root(alias.name)
                if top == "subprocess":
                    sites.append(Site(node.lineno, f"import {alias.name}"))
                    bindings.subprocess_names.add(alias.asname or "subprocess")
                elif top == "os":
                    bindings.os_module_names.add(alias.asname or "os")
        elif isinstance(node, ast.ImportFrom):
            if node.level or not node.module:
                continue
            top = _root(node.module)
            imported = ",".join(alias.name for alias in node.names)
            if top == "subprocess":
                sites.append(Site(node.lineno, f"from {node.module} import {imported}"))
                for alias in node.names:
                    bindings.subprocess_names.add(alias.asname or alias.name)
            elif top == "os":
                for alias in node.names:
                    if alias.name in DANGER_OS_NAMES or alias.name == "*":
                        sites.append(Site(node.lineno, f"from os import {alias.name}"))
                        bindings.os_function_names.add(alias.asname or alias.name)
                    else:
                        bindings.os_module_names.add(alias.asname or alias.name)
    return sites, bindings


def _collect_uses(tree: ast.AST, bindings: _Bindings) -> list[Site]:
    """Walk attribute/name references against the bindings found above."""
    sites: list[Site] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            base = node.value.id
            if base in bindings.subprocess_names and node.attr in SPAWN_SUBPROCESS_ATTRS:
                sites.append(Site(node.lineno, f"subprocess.{node.attr}"))
            elif base in bindings.os_module_names and node.attr in DANGER_OS_NAMES:
                sites.append(Site(node.lineno, f"os.{node.attr}"))
        elif (
            isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and node.id in bindings.os_function_names
        ):
            sites.append(Site(node.lineno, f"os-name `{node.id}`"))
    return sites


def scan_source(source: str, origin: str = "<string>") -> list[Site]:
    """Return every host-process site in ``source`` (empty list == clean).

    Raises :class:`ScanError` when the source does not parse: fail-closed.
    """
    try:
        tree = ast.parse(source, filename=origin)
    except SyntaxError as exc:  # pragma: no cover - message is the assertion
        raise ScanError(f"{origin}: cannot be parsed ({exc})") from exc

    sites, bindings = _collect_import_bindings(tree, origin)
    sites.extend(_collect_uses(tree, bindings))

    unique = sorted({(site.lineno, site.construct) for site in sites})
    return [Site(lineno, construct) for lineno, construct in unique]


def scan_paths(paths: Iterable[Path | str]) -> dict[str, list[Site]]:
    """Scan a list of files; return ``{relative path: sites}`` for the offenders.

    Only offending files appear in the result.  An unreadable or unparseable
    file raises -- a file this guard cannot read is not a clean file.
    """
    offenders: dict[str, list[Site]] = {}
    for raw in paths:
        path = Path(raw)
        sites = scan_source(path.read_text(encoding="utf-8"), origin=str(path))
        if sites:
            offenders[_rel(path)] = sites
    return offenders


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _rel(path: Path) -> str:
    """Repository-relative POSIX path, or the raw path when outside the tree."""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:  # pragma: no cover - only for fixtures outside the tree
        return path.as_posix()


def _scanned_files() -> list[Path]:
    """Every ``*.py`` file under :data:`SCAN_ROOTS` (``__pycache__`` skipped)."""
    files: list[Path] = []
    for root in SCAN_ROOTS:
        for path in sorted((REPO_ROOT / root).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            files.append(path)
    return files


def _allowlisted() -> dict[str, str]:
    return dict(ALLOWED_OFFENDERS)


def _describe(offenders: dict[str, list[Site]]) -> str:
    lines = []
    for rel_path in sorted(offenders):
        sites = ", ".join(f"line {s.lineno}: {s.construct}" for s in offenders[rel_path])
        lines.append(f"  {rel_path} -> {sites}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# the real tree
# ---------------------------------------------------------------------------


def test_tools_tree_has_no_unsanctioned_host_process_surface():
    offenders = scan_paths(_scanned_files())
    sanctioned = set(SANCTIONED_MODULES)
    allowed = _allowlisted()

    unlisted = {
        rel_path: sites
        for rel_path, sites in offenders.items()
        if rel_path not in sanctioned and rel_path not in allowed
    }
    assert not unlisted, (
        "Host-process kill-switch tripped: module(s) in the scanned trees "
        f"{SCAN_ROOTS} reach the host directly instead of going through "
        "thoughtmachine.host_port.host_run().\n"
        f"{_describe(unlisted)}\n"
        "Fix the module by calling host_run()/host_run_async(), or -- if the "
        "surface genuinely has to stay -- add an exact-path entry with its reason "
        "to ALLOWED_OFFENDERS in tests/test_host_port_kill_switch.py. "
        f"Sanctioned modules (no entry needed): {sorted(sanctioned)}"
    )


def test_scan_finds_the_known_offenders():
    """Positive control: the real-tree scan is not silently returning nothing."""
    offenders = scan_paths(_scanned_files())
    assert offenders, (
        f"The host-process scan found nothing anywhere under {SCAN_ROOTS}. "
        "Either the "
        "scan is broken (it must at least see the known offenders) or the "
        "allowlist has gone stale."
    )
    missing = sorted(set(_allowlisted()) - set(offenders))
    assert not missing, (
        "These ALLOWED_OFFENDERS entries no longer produce any hit, so the "
        "allowlist has rotted -- remove them:\n  " + "\n  ".join(missing)
    )


def test_sanctioned_modules_exist_and_are_scanned():
    for rel_path in SANCTIONED_MODULES:
        path = REPO_ROOT / rel_path
        assert path.is_file(), f"sanctioned module {rel_path} does not exist"
        assert path in _scanned_files(), (
            f"{rel_path} is not picked up by the scan roots {SCAN_ROOTS}, so its "
            "sanction is decorative"
        )


# ---------------------------------------------------------------------------
# the allowlist itself
# ---------------------------------------------------------------------------


def test_allowlist_is_exact_paths_with_reasons():
    allowed = _allowlisted()
    assert len(allowed) == len(ALLOWED_OFFENDERS), (
        "ALLOWED_OFFENDERS contains duplicate paths: "
        f"{sorted(p for p in allowed)}"
    )
    for rel_path, reason in ALLOWED_OFFENDERS:
        assert "*" not in rel_path and "?" not in rel_path, (
            f"allowlist entry {rel_path!r} is a glob; entries must be exact paths"
        )
        assert not rel_path.endswith("/"), (
            f"allowlist entry {rel_path!r} is a directory prefix; entries must "
            "name a single file"
        )
        assert rel_path.endswith(".py"), f"allowlist entry {rel_path!r} is not a .py file"
        assert not rel_path.startswith("/"), f"allowlist entry {rel_path!r} must be repo-relative"
        assert (REPO_ROOT / rel_path).is_file(), (
            f"stale allowlist entry {rel_path!r}: the file does not exist"
        )
        assert len(reason.strip()) >= 20, (
            f"allowlist entry {rel_path!r} needs a real reason, got {reason!r}"
        )
        assert rel_path not in SANCTIONED_MODULES, (
            f"{rel_path!r} is already sanctioned and must not also be allowlisted"
        )


def test_allowlist_has_not_grown():
    """New offender FILES fail here, even if the allowlist is quietly appended to;
    new *sites* in an already-exempted file fail in the census test below."""
    discovered = set(scan_paths(_scanned_files())) - set(SANCTIONED_MODULES)
    allowlisted = set(_allowlisted())

    added = sorted(discovered - allowlisted)
    removed = sorted(allowlisted - discovered)
    assert not added, (
        f"New unsanctioned host-process offender(s) appeared under {SCAN_ROOTS}:\n  "
        + "\n  ".join(added)
        + "\nMigrate them to host_run() or add an exact-path reason to ALLOWED_OFFENDERS."
    )
    assert not removed, (
        "ALLOWED_OFFENDERS lists file(s) that produce no hit any more (the "
        "allowlist must shrink when the last offender is migrated):\n  "
        + "\n  ".join(removed)
    )


def test_allowlisted_files_have_no_new_sites():
    """Per-file census: an exempted file may not gain a site -- nor lose one."""
    offenders = scan_paths(_scanned_files())
    allowlisted = _allowlisted()
    pins = dict(PINNED_SITE_COUNTS)

    total = sum(len(sites) for sites in offenders.values())
    census = (
        f"site census: {total} site(s) in {len(offenders)} file(s) under "
        f"{SCAN_ROOTS}, {sum(len(offenders.get(p, [])) for p in pins)} of them in "
        "the exempted files"
    )

    # The census and the allowlist must name the same files: one constant
    # without the other is already a mistake, and it would make the counts
    # below silently vacuous.
    unpinned = sorted(set(allowlisted) - set(pins))
    unallowed = sorted(set(pins) - set(allowlisted))
    assert not unpinned and not unallowed, (
        "PINNED_SITE_COUNTS and ALLOWED_OFFENDERS disagree about which files are "
        "exempt; they must be kept in step.\n"
        f"  allowlisted but not pinned (add its measured count): {unpinned}\n"
        f"  pinned but not allowlisted (drop the pin or admit the file): "
        f"{unallowed}\n{census}"
    )

    grown = []
    shrunk = []
    for rel_path in sorted(pins):
        sites = offenders.get(rel_path, [])
        pinned = pins[rel_path]
        if len(sites) > pinned:
            grown.append(
                f"  {rel_path}: pinned {pinned}, found {len(sites)} "
                f"(+{len(sites) - pinned} new site(s))\n"
                "    sites now: "
                + "; ".join(f"line {s.lineno}: {s.construct}" for s in sites)
            )
        elif len(sites) < pinned:
            shrunk.append(
                f"  {rel_path}: pinned {pinned}, found {len(sites)} "
                f"({len(sites) - pinned})"
            )

    assert not grown, (
        "An already-exempted file grew a new host-process site. The exemption "
        "covers the census pinned below, not the file forever:\n"
        + "\n".join(grown)
        + "\n"
        + census
        + "\nMigrate the new site to host_run()/host_run_async(), or raise that "
        "file's count in PINNED_SITE_COUNTS deliberately -- the old "
        "ALLOWED_OFFENDERS reason does not cover a site it never saw."
    )
    assert not shrunk, (
        "An exempted file now has fewer host-process sites than pinned: tighten "
        "the pin (lower that file's count in PINNED_SITE_COUNTS) so the "
        "exemption cannot quietly widen again later:\n"
        + "\n".join(shrunk)
        + "\n"
        + census
    )


def test_allowed_offender_reasons_bite_on_the_recorded_constructs():
    """Each allowlist reason names the construct that justifies it."""
    offenders = scan_paths(_scanned_files())
    for rel_path, reason in ALLOWED_OFFENDERS:
        constructs = " ".join(site.construct for site in offenders[rel_path])
        assert constructs, f"no hits recorded for allowlisted {rel_path}"
        if "ONLY" in reason:
            assert "TimeoutExpired" in constructs, (
                f"{rel_path} is allowlisted as exception-type-only but now uses: "
                f"{constructs}"
            )


# ---------------------------------------------------------------------------
# the guard bites (synthetic fixtures; nothing under the real tree is touched)
# ---------------------------------------------------------------------------


def test_scanner_flags_import_subprocess():
    sites = scan_source("import subprocess\n")
    assert [(s.lineno, s.construct) for s in sites] == [(1, "import subprocess")], sites


def test_scanner_flags_subprocess_call():
    source = textwrap.dedent(
        """
        import subprocess


        def run_it():
            return subprocess.Popen(["ls"], stdout=subprocess.PIPE)
        """
    )
    sites = scan_source(source)
    constructs = [s.construct for s in sites]
    assert "subprocess.Popen" in constructs, sites
    # ``PIPE`` is a stdio constant, not a spawn: the site is the call, the
    # ``import subprocess`` above, and nothing else.
    assert "subprocess.PIPE" not in constructs, sites


def test_scanner_counts_the_import_but_not_the_exception_clause():
    """``import subprocess`` + ``except subprocess.TimeoutExpired`` == ONE site.

    Catching a timeout cannot start a process.  Before the
    :data:`SPAWN_SUBPROCESS_ATTRS` filter this source produced two sites, which
    is what made a file that spawns nothing (every git call in it goes through
    SandboxedExecution) look like a file that spawns twice.
    """
    source = textwrap.dedent(
        '''\
        import subprocess


        def helper():
            try:
                return 1
            except subprocess.TimeoutExpired:
                return 2
        '''
    )
    assert [(s.lineno, s.construct) for s in scan_source(source)] == [
        (1, "import subprocess")
    ], scan_source(source)


def test_scanner_still_flags_every_spawn_attribute():
    """Every name in :data:`SPAWN_SUBPROCESS_ATTRS` is still a site."""
    for attr in sorted(SPAWN_SUBPROCESS_ATTRS):
        source = f"import subprocess\n\nsubprocess.{attr}(['ls'])\n"
        constructs = [s.construct for s in scan_source(source)]
        assert f"subprocess.{attr}" in constructs, (attr, constructs)


def test_scanner_ignores_every_non_spawn_subprocess_symbol():
    """Naming an exception class, a result record or a stdio constant is not a site."""
    for attr in (
        "CalledProcessError",
        "SubprocessError",
        "CompletedProcess",
        "PIPE",
        "STDOUT",
        "DEVNULL",
    ):
        source = f"import subprocess\n\nsymbol = subprocess.{attr}\n"
        assert [s.construct for s in scan_source(source)] == ["import subprocess"], (
            attr,
            scan_source(source),
        )


def test_from_subprocess_import_counts_whatever_the_symbol_is():
    """The residual asymmetry, documented on purpose.

    ``from subprocess import ...`` is counted in full, symbol and all, because
    that form *is* the import: the file is one edit away from spawning and the
    binding it created is invisible to the attribute walk.
    """
    sites = scan_source("from subprocess import TimeoutExpired\n")
    assert [(s.lineno, s.construct) for s in sites] == [
        (1, "from subprocess import TimeoutExpired")
    ], sites


def test_spawn_attribute_whitelist_is_the_whole_spawn_surface():
    """The whitelist is frozen, and it covers what the codebase actually uses.

    Shrinking :data:`SPAWN_SUBPROCESS_ATTRS` would silently stop counting a real
    spawn, so the seven names are asserted verbatim.  And every
    ``subprocess.<name>`` the scanned tree actually names must be classified --
    spawn-capable in that set, otherwise one of the documented non-spawn
    symbols -- so an unclassified new name is a red instead of a guess.
    """
    assert SPAWN_SUBPROCESS_ATTRS == frozenset(
        {"Popen", "run", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
    ), sorted(SPAWN_SUBPROCESS_ATTRS)

    non_spawn = frozenset(
        {
            "TimeoutExpired",
            "CalledProcessError",
            "SubprocessError",
            "CompletedProcess",
            "PIPE",
            "STDOUT",
            "DEVNULL",
        }
    )
    used: set[str] = set()
    for path in _scanned_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "subprocess"
            ):
                used.add(node.attr)

    unclassified = sorted(used - SPAWN_SUBPROCESS_ATTRS - non_spawn)
    assert not unclassified, (
        "subprocess attribute(s) used under the scanned trees but classified "
        f"neither as a spawn (SPAWN_SUBPROCESS_ATTRS) nor as inert: {unclassified}. "
        "Decide which it is before it decides for you."
    )
    assert used & SPAWN_SUBPROCESS_ATTRS, (
        "no spawn-capable subprocess attribute is used anywhere in the scanned "
        f"trees (used: {sorted(used)}); the classification guard is vacuous"
    )


def test_scanner_flags_os_system():
    sites = scan_source('import os\n\nos.system("ls")\n')
    constructs = [s.construct for s in sites]
    assert "os.system" in constructs, sites


def test_scanner_flags_from_imports():
    assert [s.construct for s in scan_source("from subprocess import Popen\n")] == [
        "from subprocess import Popen"
    ]
    assert "from os import execvp" in [
        s.construct for s in scan_source("from os import execvp\n")
    ]
    sites = scan_source("from os import system as sh\n\n\nsh('ls')\n")
    assert sorted(s.construct for s in sites) == [
        "from os import system",
        "os-name `sh`",
    ], sites


def test_scanner_ignores_docstrings_and_comments():
    source = textwrap.dedent(
        '''
        """This module never imports subprocess and never calls os.system()."""

        # subprocess.Popen would be a bypass; os.system likewise. import subprocess
        HOST = "subprocess.Popen"


        def helper():
            """os.system is deliberately absent here."""
            return 1  # subprocess.run is not used
        '''
    )
    assert scan_source(source) == [], scan_source(source)


def test_scanner_flags_local_import_inside_function():
    source = ("def f():\n    import subprocess\n    return subprocess.run(['ls'])\n")
    lines = sorted({s.lineno for s in scan_source(source)})
    assert lines == [2, 3], scan_source(source)


def test_scan_paths_flags_synthetic_tree():
    """The path-list entry point -- the one CI uses -- bites on real files."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "clean.py").write_text('"""mentions subprocess and os.system"""\n', encoding="utf-8")
        (root / "bad_import.py").write_text("import subprocess\n", encoding="utf-8")
        (root / "bad_call.py").write_text("import os\n\nos.system('ls')\n", encoding="utf-8")

        offenders = scan_paths(sorted(root.glob("*.py")))

        assert sorted(offenders) == [str(root / "bad_call.py"), str(root / "bad_import.py")], (
            offenders
        )
        assert [s.construct for s in offenders[str(root / "bad_import.py")]] == [
            "import subprocess"
        ]
        assert "os.system" in [s.construct for s in offenders[str(root / "bad_call.py")]]


def test_scan_is_fail_closed_on_unparseable_source():
    with pytest.raises(ScanError):
        scan_source("def broken(:\n", origin="broken.py")


def test_scan_paths_is_fail_closed_on_unparseable_file():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "broken.py"
        path.write_text("def broken(:\n", encoding="utf-8")
        with pytest.raises(ScanError):
            scan_paths([path])
