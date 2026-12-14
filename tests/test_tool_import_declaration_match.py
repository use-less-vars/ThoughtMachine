# tests/test_tool_import_declaration_match.py
"""CI AST guard: ``subprocess`` may only be imported where the single-chokepoint
rule for host execution permits it.

``thoughtmachine/host_port.py`` is the ONE place allowed to launch a host
process.  Every caller is supposed to route through ``host_run()`` /
``host_run_async()`` so that the grain check, the audit record and the sandbox
all happen in a single funnel.  A stray ``import subprocess`` anywhere else is
the first half of a chokepoint bypass: the import is the declaration of intent,
and it lands long before the call that quietly stops being gated.

This is a static guard only -- it parses source with :mod:`ast` and never
imports the modules it scans, so it is fast, deterministic and free of side
effects (no process is spawned, no socket is opened, nothing heavy is imported
at module scope).

Rules pinned here
-----------------
1. :data:`CHOKEPOINT_MODULE` may import ``subprocess`` unconditionally.
2. Every other importer must be listed in :data:`ALLOWED_EXCEPTIONS` with its
   reason, and that list is pinned by exact membership so it cannot grow
   silently: a new importer fails with its own path in the message.
3. ``tools/mcp_client.py`` is allowed *only* as the documented deferral.  It
   must still carry its deferral markers (``host_run_async``,
   ``HostRunHandle``, ``NotImplementedError``).  If the markers disappear while
   the import stays, the exception is no longer self-documenting and this guard
   fails.
4. The modules migrated in this wave -- ``tools/host_bash_tool.py`` and
   ``tools/workspace/check_system.py`` -- must import no ``subprocess`` at all,
   while ``thoughtmachine/host_port.py`` stays the positive control proving the
   scan actually finds imports.
5. The exception list may contain neither duplicates nor entries that no longer
   exist on disk (a stale allowlist is how these guards rot).
6. :data:`SCAN_ROOTS` equals the declaration parsed out of
   :data:`PARALLEL_SCAN_ROOTS_OWNER`, compared against this module's own
   live tuple (parsing our own copy would be circular), because two
   copies of one truth drift silently.

All four import forms are detected -- ``import subprocess``,
``import subprocess as X``, ``from subprocess import ...`` and a
function-local import inside a function body -- because the scan walks the
whole AST instead of the module header.
"""

from __future__ import annotations

import ast
from pathlib import Path

#: Repository root, derived from this file (``<root>/tests/<this file>``) so the
#: guard does not depend on the working directory pytest happens to run from.
REPO_ROOT = Path(__file__).resolve().parents[1]

#: Directories scanned for ``subprocess`` imports (recursively; ``__pycache__``
#: is skipped), in alphabetical order: the eight source trees that ship Python
#: which can spawn.  Widened (F2) past the tool path -- an import is a
#: declaration of intent wherever it lives.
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

#: The OTHER guard that declares its own copy of :data:`SCAN_ROOTS`.  One truth
#: with two copies drifts silently, and the drift only ever damages in one
#: direction: the NARROWER copy decides which files are never opened, so a root
#: added here and forgotten there leaves a spawning module unscanned while both
#: guards still pass.  ``test_scan_roots_matches_the_other_guard_that_declares_it``
#: parses that declaration and compares it against this module's own live
#: ``SCAN_ROOTS`` (parsing our own copy would be circular), never by
#: importing the other guard.
PARALLEL_SCAN_ROOTS_OWNER = "tests/test_host_port_kill_switch.py"


# ---------------------------------------------------------------------------
# the chokepoint: permitted, always, with no condition attached
# ---------------------------------------------------------------------------

CHOKEPOINT_MODULE = "thoughtmachine/host_port.py"


# ---------------------------------------------------------------------------
# the allowlist: every module OTHER than the chokepoint that may still import
# subprocess.  One entry per file, each with the reason it is allowed to keep
# the import.  Order is irrelevant; membership is pinned in
# ``test_allowlist_has_not_grown``.
# ---------------------------------------------------------------------------

ALLOWED_EXCEPTIONS = (
    # -- DOCUMENTED DEFERRAL (conditional: see DEFERRAL_MARKERS) ------------
    # StdioMCPClient.start() still spawns the MCP server with
    # ``subprocess.Popen`` because the async port entry point does not exist
    # yet: host_run_async() and every HostRunHandle method are signature-only
    # stubs that raise NotImplementedError.  An MCP stdio child is long-lived
    # (stdin/stdout stay open for the whole session), so it needs the async
    # primitive, not host_run().  The deferral is recorded in a comment at the
    # Popen site (pinned by tests/test_mcp_client_uses_host_port.py).  When the
    # async primitive lands this file migrates to host_run_async(...) and this
    # entry must be pruned together with the comment.
    "tools/mcp_client.py",
    # -- PRE-EXISTING IMPORTERS, OUT OF SCOPE FOR THIS WAVE -----------------
    # `thoughtmachine doctor` self-check: its local _run() helper shells out to
    # python3/docker to report host health.  A dev/ops diagnostic, never
    # reachable from an agent tool call, so the tool-execution chokepoint does
    # not govern it.
    #   Reachability audited (C46): imported by NOTHING outside tests/ (only
    #   tests/test_install_self_heal.py, which is not a tool path), no entry
    #   point in [project.scripts], and the single invocation in the tree is
    #   `python3 -m thoughtmachine.doctor` in start_thoughtmachine.sh:218 -- the
    #   human launcher path.  Pinned by
    #   test_doctor_exception_stays_off_the_tool_path below: if doctor.py ever
    #   becomes reachable, migrate it onto host_run() and prune this entry.
    "thoughtmachine/doctor.py",
    # CI monitoring: shells out to the `gh` CLI (subprocess.run) to read
    # workflow runs.  Own grain (ci:read) and own gate; unrelated to host
    # execution tooling.
    "tools/ci_read_tool.py",
    # `subprocess.run(['sysctl', '-n', 'kern.boottime'])` in
    # `_boot_id_from_sysctl` is a read-only, fixed-argv kernel query: no
    # shell, no agent-supplied input, no cwd, no inherited credential env,
    # and it is reached exclusively where procfs is absent (macOS/BSD),
    # where it is the sole channel that yields a boot identity -- without
    # it a reboot is indistinguishable from a crash. Not migrated to
    # host_run() because NO GRAIN FITS: AUTHORIZED_VALUES offers
    # host_bash:allow (burning the highest privilege on the lowest-risk
    # call), mcp, network and git:write -- and git is deliberately
    # argv-blind, so spending it here would be the exact careless-caller
    # hole step 1 of the port exists to close. Declared as debt in
    # tests/test_tool_host_execution_gate.py DECLARATIONS, where the exit
    # condition is named: a read-only host-fact grain, or a native
    # (non-spawning) boot clock.
    # git read surface: drives the `git` CLI for status/diff/log/show/blame.
    # Out of scope for the host-execution wave.
    "tools/crash_forensics.py",
    "tools/git_info_tool.py",
    # git write surface: drives the `git` CLI for commit/stage/checkout.  Out of
    # scope for the host-execution wave.
    "tools/git_write_tool.py",
    # Imports subprocess ONLY to catch the ``subprocess.TimeoutExpired``
    # exception type raised by SandboxedExecution.run(); it launches nothing
    # itself, so there is no spawn here to migrate.
    "tools/mcp_server_connect.py",
    # Worker/container lifecycle teardown: `docker exec <id> kill <pid>`
    # fallback used by terminate_all() when no container exec callable is
    # available.  Container plumbing, not host-execution tooling.
    "tools/workspace/worker_execution.py",
    # -- WIDENED ROOTS (F2): trees outside the tool path that still spawn -----
    # Imported function-locally inside the docker image rebuild, which reads the
    # committed requirements with `git show HEAD:requirements.txt` (infra/
    # containers/executor.py:1302) instead of GitReadTool/SandboxedExecution.
    # Build plumbing that predates the chokepoint -- tracked debt, not design.
    "infra/containers/executor.py",
    # `import subprocess` at infra/workspace_lifecycle_manager.py:38 with no
    # call site anywhere in the module: a dead import the reader has to check.
    # Delete the import and this entry together.
    "infra/workspace_lifecycle_manager.py",
    # Second chokepoint: SandboxedExecution.run() spawns the command itself to
    # enforce its own permission / metachar / timeout policy, so it has the
    # import without ever calling host_run().  Tracked debt, not design.
    "security/sandboxed_execution.py",
    # Web backend: import-time `git rev-parse/status` probes for the /health
    # payload (web_ui/backend/server.py:456/478/497) and the vite/npm frontend
    # build (line 6730).  Neither consults the host grains.  Tracked debt.
    "web_ui/backend/server.py",
    # Test-only: `test_the_trust_flag_is_false_on_a_fresh_import` spawns
    # `sys.executable -c ...` (web_ui/backend/tests/test_auth_boundary.py:582)
    # to read a fresh import's default.  Not a production surface.
    "web_ui/backend/tests/test_auth_boundary.py",
    # -- WIDENED ROOTS (F2): scripts/ and mcp_examples/ ----------------------
    # Hand-run example client: `subprocess.Popen([sys.executable,
    # 'internet_search_server.py'], stdin/stdout/stderr=PIPE, text=True)` at
    # mcp_examples/test_client.py:68 and :126 speaks the MCP stdio handshake to
    # the example server.  Imported by nothing outside mcp_examples/, absent
    # from [project.scripts]: not a tool path.
    "mcp_examples/test_client.py",
    # CI anti-vacuity step: `subprocess.run([sys.executable, "-m", "pytest",
    # "--collect-only", "-q", <targets>])` at scripts/ci_assert_collected.py:143.
    # Invoked as `python scripts/ci_assert_collected.py` from the platform-matrix
    # workflows -- a CI path, not a tool path.
    "scripts/ci_assert_collected.py",
    # CI helper with no caller in the tree today: `subprocess.run(["pkill", "-f",
    # "web_ui.backend.server"])` (line 118) and
    # `Popen(shlex.split(args.doctor_cmd), stdout=<log>, stderr=STDOUT)`
    # (line 157), both aimed at the doctor wrapper's own process tree.  Tracked
    # debt, not design.
    "scripts/ci_doctor_poller.py",
    # Host health probes (`id -nG`, `docker info/ps/rm`, `ss -ltn`, `lsof`,
    # `node --version`, `pip install -r requirements`) through `_run()` ->
    # `subprocess.run` at line 52.  Reached from cross-platform-smoke.yml,
    # install_thoughtmachine.sh:294 and `from scripts import doctor_checks` in
    # thoughtmachine/doctor.py:32 -- i.e. only through the doctor module, whose
    # off-the-tool-path status is pinned by
    # test_doctor_exception_stays_off_the_tool_path below.
    "scripts/doctor_checks.py",
    # THE single audited read-only git spawner for the hand-run/CI scripts.  Its
    # `import subprocess` and its one `subprocess.run` (line 203) are the ONLY
    # way scripts/ may reach git read-only: the argv is validated before the
    # spawn (READ_SUBCOMMANDS allowlist, DENIED_FLAGS refused, worktree/remote
    # verbs narrowed), a `cwd` is required rather than a raw `-C`, and git is
    # never invoked through a shell.  `scripts/kb_audit.py` and
    # `scripts/gen_handoff.py` were DELETED from this allowlist rather than
    # relocated because both now delegate here and import no subprocess at all:
    # the hole was closed, so the exemption is retired with it.
    # Exit condition, identical to the other git callers: migrate to
    # `host_git_read()` in thoughtmachine/host_port.py once a read-only git
    # grain (AUTHORIZED_VALUES['git'] is write-tier only and the port is
    # argv-blind) plus a session-less CLI actor path exist -- only then can a
    # hand-run script validate an argv against a policy instead of its own
    # allowlist.  Until then this module must stay the single spawner.
    "scripts/git_read.py",
    # Mutation gate: `subprocess.run([sys.executable, "-m", "pytest", ...])`
    # (lines 500 and 539) in a disposable copy: spawns a fresh interpreter to
    # import the mutated module (in-process pytest would read a cached module
    # and prove nothing); a developer/CI script with no agent session, so the
    # host-resource kill switch cannot apply.
    "scripts/mutation_gate.py",
    # Red-before gate: `subprocess.run(["git", ...])` in `_git()` (line 416)
    # for the `git worktree add|remove|unlock|prune` WRITE verbs, which
    # scripts/git_read.py refuses by design, and `[sys.executable, "-m",
    # "pytest", <selector>, "-q"]` (line 509) in a throwaway worktree.  Its
    # read-only git calls go through scripts.git_read.py.  Human/CI
    # verification path, not a tool path.
    "scripts/verify_fix.py",
)


# ---------------------------------------------------------------------------
# conditions and controls
# ---------------------------------------------------------------------------

#: Exceptions whose permission is CONDITIONAL, not blanket: the module may keep
#: the import only while it still carries its deferral markers.
DEFERRED_EXCEPTIONS = ("tools/mcp_client.py",)

#: Tokens that make the tools/mcp_client.py deferral self-documenting.
DEFERRAL_MARKERS = ("host_run_async", "HostRunHandle", "NotImplementedError")

#: Modules migrated onto the chokepoint in this wave: they must import no
#: subprocess at all.  Registering one of these in ALLOWED_EXCEPTIONS instead of
#: fixing the code is a regression, not a fix.
MIGRATED_MODULES = (
    "tools/host_bash_tool.py",
    "tools/workspace/check_system.py",
)

#: Directories that make up the TOOL EXECUTION PATH: the code an agent tool
#: call can actually reach (tool implementations, the agent runtime, the web
#: backend that dispatches for them, and the thoughtmachine support package the
#: tools import).  ``scripts/``, ``infra/``, ``docs/`` and ``tests/`` are NOT
#: here: a launcher or a test invoking a module is a human/CI path, not a tool
#: path.
TOOL_PATH_ROOTS = ("agent", "thoughtmachine", "tools", "web_ui")

#: The allowlisted module whose reason is "not on a tool path", plus the two
#: spellings a reach would use: the dotted module name (imports and
#: ``python3 -m ...`` command lines) and the file path.
DOCTOR_MODULE = "thoughtmachine/doctor.py"
DOCTOR_DOTTED = "thoughtmachine.doctor"

#: Words that make a string literal COMMAND-SHAPED rather than prose: a command
#: has a launcher where a sentence has a subject.  A string is inspected for an
#: argv-shaped doctor token only when it STARTS with one of these (or when the
#: whole literal is itself a doctor token, i.e. one argv element) -- which is
#: what separates ``"python3 thoughtmachine/doctor.py"`` from the prose
#: ``"the doctor module lives at thoughtmachine/doctor.py"``.  ``python`` and
#: ``python3.12`` are matched by prefix in :func:`_is_launcher`.
DOCTOR_LAUNCHERS = ("py", "env", "sh", "bash", "dash", "zsh")

#: The exact set of modules in SCAN_ROOTS that import subprocess, sorted.  This
#: is the anti-growth pin: it is written out literally (never derived from
#: ALLOWED_EXCEPTIONS) so that adding a file to the allowlist AND to the tree
#: still fails until a human updates this tuple deliberately.
PINNED_IMPORTERS = (
    "infra/containers/executor.py",
    "infra/workspace_lifecycle_manager.py",
    "mcp_examples/test_client.py",
    "scripts/ci_assert_collected.py",
    "scripts/ci_doctor_poller.py",
    "scripts/doctor_checks.py",
    "scripts/git_read.py",
    "scripts/mutation_gate.py",
    "scripts/verify_fix.py",
    "security/sandboxed_execution.py",
    "thoughtmachine/doctor.py",
    "thoughtmachine/host_port.py",
    "tools/ci_read_tool.py",
    "tools/crash_forensics.py",
    "tools/git_info_tool.py",
    "tools/git_write_tool.py",
    "tools/mcp_client.py",
    "tools/mcp_server_connect.py",
    "tools/workspace/worker_execution.py",
    "web_ui/backend/server.py",
    "web_ui/backend/tests/test_auth_boundary.py",
)


# ---------------------------------------------------------------------------
# helpers: pure AST, no imports of the scanned modules
# ---------------------------------------------------------------------------


def _scanned_files() -> list[Path]:
    """Every ``*.py`` file under :data:`SCAN_ROOTS`, sorted and de-duplicated."""
    paths: list[Path] = []
    for root in SCAN_ROOTS:
        for path in sorted((REPO_ROOT / root).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            paths.append(path)
    return paths


def _rel(path: Path) -> str:
    """POSIX path relative to the repository root (the allowlist key form)."""
    return path.relative_to(REPO_ROOT).as_posix()


def _import_sites(source: str) -> list[tuple[int, str, str]]:
    """Every ``subprocess`` import in *source* as ``(lineno, form, scope)``.

    ``form`` is the normalised import statement; ``scope`` names the enclosing
    function when the import is function-local (``""`` means module level).
    Comments and strings are ignored because this walks the AST, so prose about
    ``subprocess`` (such as the deferral note) is never mistaken for an import.
    """
    tree = ast.parse(source)
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    def _scope(node: ast.AST) -> str:
        names: list[str] = []
        current = parents.get(node)
        while current is not None:
            if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names.append(current.name)
            current = parents.get(current)
        if not names:
            return ""
        return "inside " + " -> ".join(reversed(names)) + "()"

    sites: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "subprocess":
                    form = f"import {alias.name}"
                    if alias.asname:
                        form += f" as {alias.asname}"
                    sites.append((node.lineno, form, _scope(node)))
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] == "subprocess":
                imported = ", ".join(
                    alias.name + (f" as {alias.asname}" if alias.asname else "")
                    for alias in node.names
                )
                form = f"from {node.module} import {imported}"
                sites.append((node.lineno, form, _scope(node)))
    return sites


def _discover_importers() -> dict[str, list[tuple[int, str, str]]]:
    """Map ``relative/path.py -> import sites`` for every discovered importer."""
    found: dict[str, list[tuple[int, str, str]]] = {}
    for path in _scanned_files():
        sites = _import_sites(path.read_text(encoding="utf-8"))
        if sites:
            found[_rel(path)] = sites
    return found


def _import_sites_for(rel_path: str) -> list[tuple[int, str, str]]:
    """Import sites of one module, addressed by its allowlist key."""
    path = REPO_ROOT / rel_path
    if not path.is_file():
        return []
    return _import_sites(path.read_text(encoding="utf-8"))


def _describe(sites: list[tuple[int, str, str]]) -> str:
    """Readable one-per-line rendering of import sites for failure messages."""
    return "\n".join(
        f"  {lineno}: {form}" + (f"  [{scope}]" if scope else "")
        for lineno, form, scope in sites
    )


def _source_for(rel_path: str) -> str:
    return (REPO_ROOT / rel_path).read_text(encoding="utf-8")


def _is_doctor_module(word: str) -> bool:
    """True when *word* spells the module the way ``import`` / ``-m`` would."""
    word = word.strip("'\"")
    return word == DOCTOR_DOTTED or word.startswith(DOCTOR_DOTTED + ".")


def _is_doctor_path(word: str) -> bool:
    """True when *word* spells the module's file path (``./`` prefix allowed)."""
    word = word.strip("'\"")
    if word.startswith("./"):
        word = word[2:]
    return word == DOCTOR_MODULE or word.endswith("/" + DOCTOR_MODULE)


def _is_launcher(word: str) -> bool:
    """True when *word* is an interpreter/launcher name (any directory prefix).

    The launcher is the discriminator: a command starts with one, a sentence
    does not.  ``python``/``python3``/``python3.12`` match by prefix so a
    version pin does not silently blind the recogniser.
    """
    base = word.replace("\\", "/").rsplit("/", 1)[-1].strip("'\"")
    if base in DOCTOR_LAUNCHERS:
        return True
    if not base.startswith("python"):
        return False
    return all(char.isdigit() or char == "." for char in base[len("python") :])


def _docstring_constants(tree: ast.AST) -> set[int]:
    """``id()`` of every string constant that is a module/class/function docstring.

    A docstring is documentation by definition: it is never passed to a spawn,
    so it is excluded even when it quotes a command line.
    """
    found: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            continue
        body = getattr(node, "body", [])
        if not body:
            continue
        first = body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            found.add(id(first.value))
    return found


def _reach_in_string(text: str) -> str | None:
    """The reach form of a string literal, or ``None`` when it is only prose.

    Two command shapes are reaches: the bare argv element (the whole literal is
    a doctor token -- how an argv list spells ``-m <module>``) and a command
    line whose LAUNCHER is a visible word (``python3 -m
    thoughtmachine.doctor``, ``python3 thoughtmachine/doctor.py``).
    """
    stripped = text.strip().strip("'\"")
    if not stripped:
        return None
    if _is_doctor_module(stripped) or _is_doctor_path(stripped):
        return f"argv element {stripped!r}"

    words = text.replace("'", " ").replace('"', " ").split()
    if not words:
        return None
    if not (_is_launcher(words[0]) or _is_doctor_path(words[0])):
        return None
    for index, word in enumerate(words):
        if word == "-m" and index + 1 < len(words) and _is_doctor_module(words[index + 1]):
            return f"command {' '.join(words)[:70]!r}"
        if _is_doctor_path(word):
            return f"command {' '.join(words)[:70]!r}"
    return None


def _doctor_references(source: str) -> list[tuple[int, str]]:
    """Every reach to :data:`DOCTOR_MODULE` in *source* as ``(lineno, form)``.

    A reach is CODE that names the module -- never prose that documents it:

    * ``import thoughtmachine.doctor`` (and dotted sub-module forms);
    * ``from thoughtmachine.doctor import ...`` and ``from thoughtmachine
      import doctor``;
    * a COMMAND-SHAPED string literal (:func:`_reach_in_string`): an argv
      element that is exactly a doctor token, or a command line whose launcher
      is a visible word -- which is how a ``subprocess``/``host_run``
      invocation spells it.

    Documentation is excluded by construction rather than by wording, because
    the intent is "nothing on the tool path REACHES the module", not "no file
    on the tool path may NAME it": ``thoughtmachine/host_port.py`` lists
    ``thoughtmachine/doctor.py`` in its normative host-execution door inventory
    and that line must keep existing.  Concretely: comments are not in the AST
    at all; a docstring is documentation by definition and is skipped even when
    it quotes a command line; any other string is inspected only when it is
    argv- or command-shaped, so prose such as ``"the doctor module lives at
    thoughtmachine/doctor.py"`` is never a reach.

    Stated limit: a command assembled around an interpreter EXPRESSION
    (``f"{sys.executable} -m thoughtmachine.doctor"``) leaves a fragment that no
    launcher starts and is not recognised here; and a non-docstring string that
    IS a bare command line does fire, because documentation quoting that exact
    line cannot be told apart from the line itself.
    """
    tree = ast.parse(source)
    docstrings = _docstring_constants(tree)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == DOCTOR_DOTTED or alias.name.startswith(
                    DOCTOR_DOTTED + "."
                ):
                    found.append((node.lineno, f"import {alias.name}"))
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = ", ".join(
                alias.name + (f" as {alias.asname}" if alias.asname else "")
                for alias in node.names
            )
            if module == DOCTOR_DOTTED or module.startswith(DOCTOR_DOTTED + "."):
                found.append((node.lineno, f"from {module} import {names}"))
            elif module == "thoughtmachine" and any(
                alias.name == "doctor" for alias in node.names
            ):
                found.append((node.lineno, f"from {module} import {names}"))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) in docstrings:
                continue
            form = _reach_in_string(node.value)
            if form is not None:
                found.append((node.lineno, form))
    return found


def _missing_entries(discovered: list[str], expected: tuple[str, ...]) -> str:
    """Failure text naming what is new, what is stale, and what to do about it."""
    new = [item for item in discovered if item not in expected]
    gone = [item for item in expected if item not in discovered]
    lines: list[str] = []
    if new:
        lines.append(
            "NEW subprocess importer(s) not permitted by the single-chokepoint "
            "rule:\n"
            + "\n".join(f"  {item}" for item in new)
            + "\n  Fix: do not import subprocess here -- call host_run() / "
            "host_run_async() from thoughtmachine/host_port.py instead.\n"
            "  If it genuinely cannot be migrated in this wave, add it to "
            "ALLOWED_EXCEPTIONS in tests/test_tool_import_declaration_match.py "
            "with a one-line reason."
        )
    if gone:
        lines.append(
            "STALE allowlist/pin entry (the module no longer imports "
            "subprocess, or no longer exists):\n"
            + "\n".join(f"  {item}" for item in gone)
            + "\n  Fix: prune the entry from ALLOWED_EXCEPTIONS and/or "
            "PINNED_IMPORTERS in tests/test_tool_import_declaration_match.py "
            "-- a stale allowlist re-permits a bypass that has already been "
            "cleaned up."
        )
    return "\n\n".join(lines)


def _scan_roots_declared_in(path: Path) -> tuple[str, ...]:
    """The ``SCAN_ROOTS`` tuple *path* declares, read by parsing the file.

    Only top-level statements are inspected: a same-named local inside a helper
    is not the declaration under comparison.  The declaration read here is
    compared against this module's own live ``SCAN_ROOTS`` (parsing our own
    copy would be circular), and importing the other guard instead would
    drag its collection-time behaviour in here and hide the drift behind a
    shared object instead of exposing it.

    A missing or non-literal declaration raises instead of returning ``()``: a
    pin that quietly degraded to comparing two empty tuples would read green
    forever, so a rename has to fail loudly.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            targets: list[ast.expr] = list(statement.targets)
        elif isinstance(statement, ast.AnnAssign):
            targets = [statement.target]
        else:
            continue
        declares = any(
            isinstance(target, ast.Name) and target.id == "SCAN_ROOTS"
            for target in targets
        )
        if not declares:
            continue
        try:
            value = ast.literal_eval(statement.value)
        except (ValueError, TypeError) as exc:
            raise AssertionError(
                f"{path} declares SCAN_ROOTS as something that is not a "
                f"literal ({exc}).  The declaration is compared with ours "
                "as a parsed value, so it has to stay a plain literal."
            ) from exc
        if not isinstance(value, tuple):
            raise AssertionError(
                f"{path} declares SCAN_ROOTS as a {type(value).__name__}, "
                "not a tuple.  A list of the same roots compares equal to "
                "our tuple, so the pin would read green while the "
                "declaration had changed shape -- keep it a tuple literal."
            )
        return value

    raise AssertionError(
        f"{path} declares no top-level SCAN_ROOTS assignment.  The SCAN_ROOTS "
        "pin in tests/test_tool_import_declaration_match.py is anchored to "
        "that declaration, so a rename must fail here rather than silently "
        "stop comparing anything -- put the name back, or update "
        "PARALLEL_SCAN_ROOTS_OWNER and this helper together."
    )


# ---------------------------------------------------------------------------
# 1. only the chokepoint may import subprocess unconditionally
# ---------------------------------------------------------------------------


def test_only_the_chokepoint_imports_subprocess_unconditionally():
    """Every importer must be the chokepoint or a documented exception."""
    discovered = _discover_importers()

    # Scanner sanity: an empty scan would make every assertion below vacuous.
    assert CHOKEPOINT_MODULE in discovered, (
        f"the scanner did not find the known chokepoint {CHOKEPOINT_MODULE} at "
        f"all -- the AST scan in tests/test_tool_import_declaration_match.py is "
        f"broken (scanned roots: {', '.join(SCAN_ROOTS)}), so this guard would "
        f"pass vacuously. Fix the scan, not the allowlist."
    )

    allowed = set(ALLOWED_EXCEPTIONS) | {CHOKEPOINT_MODULE}
    offenders = sorted(item for item in discovered if item not in allowed)
    assert not offenders, (
        "these modules import subprocess but are neither the chokepoint "
        f"({CHOKEPOINT_MODULE}) nor a documented exception:\n"
        + "\n".join(
            f"  {item}\n" + _describe(discovered[item]) for item in offenders
        )
        + "\n  Fix: route the launch through host_run()/host_run_async() in "
        "thoughtmachine/host_port.py, or (only if it truly cannot be migrated "
        "now) register the file in ALLOWED_EXCEPTIONS with a one-line reason."
    )

    # The allowlist minus the chokepoint must be exactly the documented
    # exceptions: no importer may be permitted without being written down, and
    # no permission may exist for a file that does not import subprocess.
    exceptions_found = sorted(item for item in discovered if item != CHOKEPOINT_MODULE)
    assert exceptions_found == sorted(ALLOWED_EXCEPTIONS), _missing_entries(
        exceptions_found, ALLOWED_EXCEPTIONS
    )


# ---------------------------------------------------------------------------
# 2. the allowlist has not grown
# ---------------------------------------------------------------------------


def test_allowlist_has_not_grown():
    """Exact membership pin: neither the allowlist nor the tree may drift."""
    discovered = tuple(sorted(_discover_importers()))

    assert discovered == PINNED_IMPORTERS, _missing_entries(
        list(discovered), PINNED_IMPORTERS
    )

    # The allowlist itself is pinned too, so a file cannot be permissioned
    # "for later" before it has an import to justify it.
    expected_allowlist = tuple(
        item for item in PINNED_IMPORTERS if item != CHOKEPOINT_MODULE
    )
    assert tuple(sorted(ALLOWED_EXCEPTIONS)) == expected_allowlist, (
        "ALLOWED_EXCEPTIONS in tests/test_tool_import_declaration_match.py no "
        "longer matches the pinned set of permitted importers.\n"
        f"  allowlist: {list(sorted(ALLOWED_EXCEPTIONS))}\n"
        f"  expected : {list(expected_allowlist)}\n"
        "  Fix: the allowlist may only contain modules that (a) really do "
        "import subprocess today and (b) are recorded here with a reason. "
        "Remove the extra entry, or -- if the import is new -- migrate it onto "
        "host_run()/host_run_async() instead."
    )


# ---------------------------------------------------------------------------
# 3. the mcp_client exception stays self-documenting
# ---------------------------------------------------------------------------


def test_mcp_client_deferral_is_self_documenting():
    """The subprocess import in tools/mcp_client.py needs its deferral markers."""
    deferral_module = "tools/mcp_client.py"

    assert deferral_module in ALLOWED_EXCEPTIONS, (
        f"{deferral_module} lost its documented-deferral exception while the "
        "file still needs it -- restore the entry in ALLOWED_EXCEPTIONS of "
        "tests/test_tool_import_declaration_match.py."
    )

    sites = _import_sites_for(deferral_module)
    assert sites, (
        f"{deferral_module} no longer imports subprocess.\n"
        "  Fix: this is the happy ending of the deferral -- delete the DEFERRED "
        "HOST EXECUTION comment at the old Popen site, drop the entry from "
        "ALLOWED_EXCEPTIONS and DEFERRED_EXCEPTIONS, and update "
        "tests/test_mcp_client_uses_host_port.py."
    )

    source = _source_for(deferral_module)
    missing = [marker for marker in DEFERRAL_MARKERS if marker not in source]
    assert not missing, (
        f"{deferral_module} still imports subprocess ("
        + ", ".join(f"line {lineno}" for lineno, _f, _s in sites)
        + ") but has lost the deferral marker(s) "
        + ", ".join(repr(marker) for marker in missing)
        + ".\n  An unexplained subprocess import is a chokepoint bypass in "
        "waiting. Fix: restore the DEFERRED HOST EXECUTION comment (it must "
        "name host_run_async, HostRunHandle and NotImplementedError), or finish "
        "the migration to host_run_async() and remove the import."
    )


# ---------------------------------------------------------------------------
# 4. the migrated modules really are migrated
# ---------------------------------------------------------------------------


def test_migrated_modules_import_no_subprocess():
    """Modules migrated onto the chokepoint must not import subprocess at all."""
    offenders: list[str] = []
    for module in MIGRATED_MODULES:
        sites = _import_sites_for(module)
        if sites:
            offenders.append(f"  {module}\n" + _describe(sites))

    assert not offenders, (
        "these modules were migrated onto thoughtmachine/host_port.py in this "
        "wave but import subprocess again:\n"
        + "\n".join(offenders)
        + "\n  Fix: this is a migration regression -- call host_run() / "
        "host_run_async() from thoughtmachine/host_port.py. Do NOT add these "
        "files to ALLOWED_EXCEPTIONS; they are listed in MIGRATED_MODULES "
        "precisely so this cannot be papered over."
    )

    # Positive control: the chokepoint DOES import subprocess, so a green run
    # above cannot be the result of a scan that finds nothing at all.
    sites = _import_sites_for(CHOKEPOINT_MODULE)
    assert sites, (
        f"{CHOKEPOINT_MODULE} no longer imports subprocess.\n"
        "  If host execution moved to another module, that module becomes the "
        "new chokepoint: point CHOKEPOINT_MODULE at it and update "
        "PINNED_IMPORTERS. If the import simply disappeared, something else is "
        "spawning host processes unguarded."
    )
    assert any(
        form.split()[0] == "import" and "subprocess" in form for _l, form, _s in sites
    ), f"{CHOKEPOINT_MODULE} must import subprocess directly; found: {sites}"


# ---------------------------------------------------------------------------
# 5. allowlist hygiene: no duplicates, no stale entries
# ---------------------------------------------------------------------------


def test_allowlist_has_no_duplicates_and_no_stale_entries():
    """A duplicated or stale allowlist entry is how these guards rot."""
    duplicates = sorted(
        {
            item
            for item in ALLOWED_EXCEPTIONS
            if ALLOWED_EXCEPTIONS.count(item) > 1
        }
    )
    assert not duplicates, (
        "ALLOWED_EXCEPTIONS in tests/test_tool_import_declaration_match.py "
        "contains duplicate entries: " + ", ".join(duplicates) + ".\n"
        "  Fix: keep exactly one entry (with one reason) per file."
    )

    stale = sorted(
        item for item in ALLOWED_EXCEPTIONS if not (REPO_ROOT / item).is_file()
    )
    assert not stale, (
        "ALLOWED_EXCEPTIONS in tests/test_tool_import_declaration_match.py "
        "names files that do not exist: " + ", ".join(stale) + ".\n"
        "  Fix: prune the entry (renamed or deleted module) -- a stale entry "
        "silently re-permits a file path that a future module could reuse."
    )

    # The conditional bucket must be a subset of the allowlist, otherwise the
    # marker test above would guard a module the guard does not actually allow.
    undeclared = sorted(set(DEFERRED_EXCEPTIONS) - set(ALLOWED_EXCEPTIONS))
    assert not undeclared, (
        "DEFERRED_EXCEPTIONS names modules that are missing from "
        "ALLOWED_EXCEPTIONS: " + ", ".join(undeclared) + ".\n"
        "  Fix: add them to ALLOWED_EXCEPTIONS with their reason, or drop them "
        "from DEFERRED_EXCEPTIONS."
    )


# ---------------------------------------------------------------------------
# 6. the doctor exception stays off the tool path
# ---------------------------------------------------------------------------


def test_doctor_exception_stays_off_the_tool_path():
    """The doctor exception is lawful only while no tool path reaches the module.

    ``thoughtmachine/doctor.py`` is allowlisted BECAUSE of the claim "a dev/ops
    diagnostic, never reachable from an agent tool call" -- that claim is the
    entire reason the module may keep its own ``import subprocess``.  Pinned
    here: if a tool, a route or the agent runtime ever imports it, or shells out
    to ``python3 -m thoughtmachine.doctor``, the module HAS become a tool path.
    Migrate it onto host_run()/host_run_async() and prune the entry -- do not
    re-word the comment.
    """
    assert DOCTOR_MODULE in ALLOWED_EXCEPTIONS, (
        f"{DOCTOR_MODULE} lost its allowlist entry while it still imports "
        "subprocess; restore it in ALLOWED_EXCEPTIONS of "
        "tests/test_tool_import_declaration_match.py, or migrate the module."
    )

    sites = _import_sites_for(DOCTOR_MODULE)
    assert sites, (
        f"{DOCTOR_MODULE} no longer imports subprocess.\n"
        "  Fix: this is the happy ending -- delete the exception comment, prune "
        "the ALLOWED_EXCEPTIONS and PINNED_IMPORTERS entries, and drop this "
        "test together with the constants it uses."
    )

    offenders: list[str] = []
    scanned: list[str] = []
    for root in TOOL_PATH_ROOTS:
        for path in sorted((REPO_ROOT / root).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            rel = _rel(path)
            if rel == DOCTOR_MODULE:
                # The module names itself in its own docstring/argv handling.
                continue
            scanned.append(rel)
            refs = _doctor_references(path.read_text(encoding="utf-8"))
            if refs:
                offenders.append(
                    f"  {rel}\n"
                    + "\n".join(f"    {lineno}: {form}" for lineno, form in refs)
                )

    # Positive control: the walk really covered the tool path, so an empty
    # offender list cannot be the result of a scan that saw nothing at all.
    assert "tools/host_bash_tool.py" in scanned, (
        "the tool-path walk in tests/test_tool_import_declaration_match.py did "
        "not even see tools/host_bash_tool.py -- the scan over "
        f"{', '.join(TOOL_PATH_ROOTS)} is broken, so this guard would pass "
        "vacuously. Fix the scan, not the allowlist."
    )

    assert not offenders, (
        f"{DOCTOR_MODULE} is now reachable from the tool path:\n"
        + "\n".join(offenders)
        + "\n  Its allowlist entry exists ONLY because nothing on the tool path "
        "reaches it. Fix: migrate thoughtmachine/doctor.py onto host_run() / "
        "host_run_async() from thoughtmachine/host_port.py, then prune its "
        "ALLOWED_EXCEPTIONS and PINNED_IMPORTERS entries -- do NOT re-word the "
        "exception comment so the import can stay."
    )


# ---------------------------------------------------------------------------
# 7. the reach predicate: code that REACHES the module vs prose that DOCUMENTS
#    it.  ``test_doctor_exception_stays_off_the_tool_path`` above is only worth
#    as much as this predicate is precise -- a scanner that flags a docstring
#    would force the tree to stop documenting its host-execution doors, and one
#    that misses an argv string would hide a real reach.
# ---------------------------------------------------------------------------


def test_a_documentary_mention_is_not_a_reach():
    """A docstring that DOCUMENTS the door does not REACH it.

    Synthetic fixture: a scanned file whose only mention of the module is in its
    module docstring -- the shape of ``thoughtmachine/host_port.py``'s normative
    door inventory, which names ``thoughtmachine/doctor.py`` as one of the
    tree's host-execution doors (kind: fixed argv internal).  A docstring is
    never an argument to a spawn: it imports nothing and launches nothing.
    """
    source = '''"""host_port.py -- an audited host-execution port.

The inventory below is normative; ``tests/test_host_execution_door_inventory.py``
parses it and fails if it drifts from the code in either direction:

    INVENTORY | fixed argv internal | thoughtmachine/doctor.py | `thoughtmachine
doctor` self-check probes (python3 / docker) through a local _run() helper

Runnable from the repo root with ``python3 -m thoughtmachine.doctor``.
"""
'''

    assert _doctor_references(source) == [], (
        "the reach predicate flagged a docstring: a file that only DOCUMENTS "
        "the door was reported as REACHING it. Fix the predicate in "
        "_doctor_references -- do not remove the door from the inventory."
    )


def test_a_comment_mention_is_not_a_reach():
    """A comment naming the module is not a reach (comments are not in the AST)."""
    source = (
        "# The dev/ops diagnostic lives at thoughtmachine/doctor.py and is\n"
        "# invoked as python3 -m thoughtmachine.doctor by the human launcher.\n"
        "VALUE = 1\n"
    )

    assert _doctor_references(source) == []


def test_a_path_mention_in_prose_text_is_not_a_reach():
    """Prose and markdown-style text naming the path is documentation."""
    source = (
        'HELP = "the doctor module lives at thoughtmachine/doctor.py, run it by '
        'hand"\n'
        'TABLE = "| thoughtmachine/doctor.py | self-check probes |"\n'
    )

    assert _doctor_references(source) == [], (
        "the reach predicate flagged a prose/markdown string that merely names "
        "the path -- documentation must not count as reachability."
    )


def test_a_dotted_import_is_a_reach():
    """``import thoughtmachine.doctor`` and its ``from`` forms still bite."""
    for source in (
        "import thoughtmachine.doctor\n",
        "import thoughtmachine.doctor as doctor\n",
        "from thoughtmachine.doctor import main\n",
        "from thoughtmachine import doctor\n",
        "def run():\n    from thoughtmachine.doctor import main\n",
    ):
        assert _doctor_references(source), (
            f"the reach predicate no longer sees this import: {source!r}"
        )


def test_an_argv_list_entry_is_a_reach():
    """An argv list spelling the module still bites.

    ``subprocess.run(["python3", "-m", "thoughtmachine.doctor"])`` -- the
    interpreter and the module are separate argv elements, so the module name
    arrives as a bare string.
    """
    source = (
        "import subprocess\n"
        "\n"
        'subprocess.run(["python3", "-m", "thoughtmachine.doctor"])\n'
    )

    assert _doctor_references(source), (
        "the reach predicate no longer sees an argv list naming the module: "
        f"{source!r}"
    )


def test_a_shell_command_string_is_a_reach():
    """A command-shaped string with ``shell=True`` still bites."""
    for source in (
        'import subprocess\nsubprocess.run("python3 -m thoughtmachine.doctor", '
        'shell=True)\n',
        'import subprocess\nsubprocess.run(["/bin/sh", "-c", "python3 -m '
        'thoughtmachine.doctor"])\n',
        'host_run(grain="host_bash", command="/usr/bin/python3 -m '
        'thoughtmachine.doctor", shell=True)\n',
    ):
        assert _doctor_references(source), (
            "the reach predicate no longer sees a command line naming the "
            f"module: {source!r}"
        )


def test_the_script_path_used_as_a_command_is_a_reach():
    """``python3 thoughtmachine/doctor.py`` is a command, not a mention."""
    for source in (
        'import subprocess\nsubprocess.run("python3 thoughtmachine/doctor.py", '
        'shell=True)\n',
        'import subprocess\nsubprocess.run([sys.executable, '
        '"thoughtmachine/doctor.py"])\n',
        'import subprocess\nsubprocess.run("./thoughtmachine/doctor.py --check", '
        'shell=True)\n',
    ):
        assert _doctor_references(source), (
            "the reach predicate no longer sees the file path used AS A "
            f"COMMAND: {source!r}"
        )
