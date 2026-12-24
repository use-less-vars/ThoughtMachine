"""Platform-correct argv for ``npm`` / ``npx`` / ``vite`` commands.

Why this exists
---------------
On Windows, ``npm``, ``npx`` and ``vite`` are ``.cmd`` batch shims, not
executables.  ``subprocess.run(["npm", "run", "build"])`` (no shell) hands the
bare word to ``CreateProcess``, which cannot load a batch file and fails with
``OSError: [WinError 193] %1 is not a valid Win32 application`` -- the
first-run crash this module removes.

The shim must be resolved to its ``.cmd`` path and executed through
``cmd.exe /c``.  POSIX is unaffected: the plain argv is returned unchanged.

Both the launchers and ``web_ui/backend/server.py`` call this one helper, so
there is exactly one place that knows the Windows invocation rule.
"""

from __future__ import annotations

import os
import platform
import shutil

__all__ = ["is_windows", "resolve_node_tool", "node_tool_argv"]

#: Windows extensions that are already runnable (or shell-runnable) as-is.
_WIN_SUFFIXES = (".cmd", ".bat", ".exe")


def is_windows(system=None):
    """Return True when this process is running on Windows.

    ``system`` is an injectable ``platform.system()`` value for tests; when it
    is omitted the answer combines ``os.name`` and ``platform.system()`` so a
    mocked one of the two is enough.
    """
    if system is not None:
        return str(system).strip().lower().startswith("win")
    return os.name == "nt" or platform.system().strip().lower().startswith("win")


def resolve_node_tool(name, which=None, windows=None):
    """Resolve *name* to a runnable path; on Windows prefer the ``.cmd`` shim.

    Returns the resolved path, or *name* unchanged when nothing resolves --
    ``cmd.exe /c`` still lets the shell look the name up on PATH.  On POSIX the
    name is returned untouched (no PATH search, no rewriting).
    """
    finder = which or shutil.which
    if windows is None:
        windows = is_windows()
    if not windows:
        return name
    if name.lower().endswith(_WIN_SUFFIXES) or "\\" in name or "/" in name:
        return name
    for candidate in (name + ".cmd", name + ".bat", name + ".exe", name):
        found = finder(candidate)
        if found:
            return found
    return name


def node_tool_argv(name, *args, which=None, windows=None):
    """Return the argv that runs ``name *args`` on this platform.

    Windows: ``["cmd.exe", "/c", <resolved .cmd path>, *args]``.
    POSIX:   ``[name, *args]``.
    """
    if windows is None:
        windows = is_windows()
    resolved = resolve_node_tool(name, which=which, windows=windows)
    if windows:
        return ["cmd.exe", "/c", resolved] + list(args)
    return [resolved] + list(args)
