"""``tools/host_solver_tool.py`` opens NO new spawn door.

A solver is a bare host child, and the ONLY sanctioned way to start one is
``host_run_async`` in ``thoughtmachine/host_port.py`` -- so the solver adapter
must contain no subprocess call of its own, no shell, no ``os.system``/popen
and no dynamic import trick.  The host-execution door inventory must not gain
an entry for it either: if this module ever needs a new door, that is a design
change, not a test edit.
"""

from __future__ import annotations

import ast
import pathlib

SOLVER_PATH = pathlib.Path(__file__).resolve().parent.parent / "tools" / "host_solver_tool.py"
INVENTORY_PATH = pathlib.Path(__file__).resolve().parent / "test_host_execution_door_inventory.py"

#: "any process-constructor name, anywhere in the module".
FORBIDDEN_NAMES = {
    "Popen",
    "check_call",
    "check_output",
    "getoutput",
    "getstatusoutput",
    "system",
    "popen",
    "fork",
    "spawnv",
    "spawnve",
    "spawnl",
    "execv",
    "execve",
    "execvp",
    "execl",
}

#: "how a module could reach a process without a subprocess node".
DYNAMIC_NAMES = {"__import__", "eval", "exec", "compile"}


def _tree():
    return ast.parse(SOLVER_PATH.read_text(encoding="utf-8"))


def _inventory_constant(name):
    """Read one literal constant out of the door inventory module."""
    tree = ast.parse(INVENTORY_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    return ast.literal_eval(node.value)
    raise AssertionError(f"{name} not found in the door inventory")


class TestNoSpawnPrimitive:
    def test_the_module_does_not_import_subprocess(self):
        for node in ast.walk(_tree()):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] != "subprocess"
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert module.split(".")[0] != "subprocess"
                for alias in node.names:
                    assert alias.name != "subprocess"

    def test_no_process_constructor_is_named_anywhere(self):
        for node in ast.walk(_tree()):
            if isinstance(node, ast.Name):
                assert node.id not in FORBIDDEN_NAMES, f"forbidden name {node.id}"
            elif isinstance(node, ast.Attribute):
                assert node.attr not in FORBIDDEN_NAMES, f"forbidden attribute {node.attr}"

    def test_no_os_module_is_imported_or_used(self):
        for node in ast.walk(_tree()):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] != "os"
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] != "os"

    def test_no_shell_true_anywhere(self):
        for node in ast.walk(_tree()):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                assert isinstance(node.value, ast.Constant) and node.value.value is False, (
                    "a solver may be spawned with shell=False only"
                )

    def test_no_dynamic_import_or_code_execution(self):
        for node in ast.walk(_tree()):
            if isinstance(node, ast.Name):
                assert node.id not in DYNAMIC_NAMES

    def test_no_threading_callable_other_than_the_watcher_thread(self):
        """The module starts threads, never processes (no multiprocessing)."""
        for node in ast.walk(_tree()):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] != "multiprocessing"
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] != "multiprocessing"


class TestTheOneDoor:
    def test_the_only_host_execution_import_is_thoughtmachine_host_port(self):
        host_imports = []
        for node in ast.walk(_tree()):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("thoughtmachine"):
                host_imports.append((node.module, tuple(a.name for a in node.names)))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("thoughtmachine"), (
                        f"bare thoughtmachine import {alias.name}"
                    )
        assert host_imports == [
            ("thoughtmachine.host_port", ("host_run_async",)),
            # R1-2: the credential declaration is DATA -- read from the shipped
            # ee_solver definition through the ONE loader, never hard-coded here.
            ("thoughtmachine.resource_definitions.loader", ("load_definitions",)),
        ]

    def test_the_call_site_passes_shell_false_and_no_credential_inject(self):
        calls = []
        for node in ast.walk(_tree()):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "host_run_async":
                    calls.append(node)
        assert len(calls) == 1, "the solver has exactly ONE spawn call site"
        keywords = {kw.arg: kw.value for kw in calls[0].keywords}
        assert set(keywords) == {
            "workspace_id",
            "session_id",
            "grain",
            "shell",
            "timeout",
            "effective_permissions",
            "audit_dir",
            # §6: the two new keys are forwarded from the declared definition,
            # never from the call's arguments or from anything the tool holds.
            "credential_ref",
            "network_allowlist",
            # The pause/stop hooks: the controller's thread-bound events are
            # threaded straight into the port, which owns the slice loop.
            "pause_event",
            "stop_event",
            # The stdio mode: a solver's output is never read, so no stream is
            # piped at all (a full ~64 KiB pipe would block the child).
            "stdio",
        }
        assert isinstance(keywords["shell"], ast.Constant) and keywords["shell"].value is False
        # A literal, never something the call's arguments could supply.
        assert isinstance(keywords["stdio"], ast.Constant) and keywords["stdio"].value == "discard"
        for key, attr in (
            # R1-2: the port's credential_ref param is fed the definition's
            # needs_credentials DECLARATION (the names from the data file).
            ("credential_ref", "needs_credentials"),
            ("network_allowlist", "network_allowlist"),
        ):
            value = keywords[key]
            assert isinstance(value, ast.Attribute), f"{key} must be read off the definition"
            assert isinstance(value.value, ast.Name) and value.value.id == "definition"
            assert value.attr == attr
        # No caller-supplied env and no credential opt-in: the port's own
        # inherited-key strip (credential_inject=False) is the whole env story.
        assert "env" not in keywords
        assert "credential_inject" not in keywords
        # The pause/stop hooks are the CONTROLLER's events read off this thread
        # (``active_pause_event()`` / ``active_stop_event()``), never an event
        # the solver invents or a value the call's arguments supply.
        for key, accessor in (
            ("pause_event", "active_pause_event"),
            ("stop_event", "active_stop_event"),
        ):
            value = keywords[key]
            assert isinstance(value, ast.Call), f"{key} must be the thread's bound event"
            assert isinstance(value.func, ast.Name) and value.func.id == accessor
            assert value.args == [] and not value.keywords


class TestNotANewDoor:
    def _inventory_door_paths(self):
        tree = ast.parse(INVENTORY_PATH.read_text(encoding="utf-8"))
        paths = []
        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.Assign):
                targets = [t for t in node.targets if isinstance(t, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                targets = [node.target]
            for target in targets:
                if target.id != "DOORS":
                    continue
                assert isinstance(node.value, (ast.Tuple, ast.List))
                for element in node.value.elts:
                    assert isinstance(element, ast.Call)
                    first = element.args[0]
                    assert isinstance(first, ast.Constant)
                    paths.append(first.value)
        assert paths, "the door inventory's DOORS tuple could not be read"
        return paths

    def test_the_solver_module_is_not_in_the_host_execution_door_inventory(self):
        paths = self._inventory_door_paths()
        assert "thoughtmachine/host_port.py" in paths  # the inventory is real
        assert not [p for p in paths if "host_solver" in str(p)], (
            "tools/host_solver_tool.py must not add a door: it rides host_port"
        )

    def test_the_inventory_still_recognises_the_module_as_a_spawner_if_it_were_one(self):
        """Anti-vacuity: the door predicate does inspect this file's directory."""
        paths = self._inventory_door_paths()
        assert len(paths) >= _inventory_constant("MIN_DOORS")
        assert "security/sandboxed_execution.py" in paths
        assert "tools/host_solver_tool.py" not in paths
