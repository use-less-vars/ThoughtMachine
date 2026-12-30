"""One probe, one truth: the backend port is probed ONCE, by doctor_checks.

Three modules used to answer "is 127.0.0.1:<port> busy?" three different ways:

* ``scripts/doctor_checks.py`` -- ``ss -ltn``, falling back to ``lsof``
  (the launcher's probe, ``doctor --check-port``);
* ``web_ui/backend/setup_routes.py`` -- ``socket.connect_ex`` then
  ``socket.bind``;
* ``thoughtmachine/doctor.py`` -- ``socket.bind``.

They disagreed on the third answer -- "neither ``ss`` nor ``lsof`` is
available".  doctor_checks said ``{"ok": False, "reason": "other"}`` and the
doctor table said FAIL ("free port 8000"), so a host that could not be probed
was reported as a port conflict.

The one source of truth is now ``doctor_checks.probe_port(port)``, which names
three states -- ``free`` / ``in_use`` / ``unknown`` -- and never folds
``unknown`` into either of the other two.  Each caller translates that verdict
into its own vocabulary.

The receipts pinned here:

1. EQUIVALENCE -- the SAME faked environment (a PATH holding only ``ss`` /
   ``lsof`` stubs) is fed to all three entry points; they must name the SAME
   state and carry the same polarity in their own vocabularies.
   ``unknown`` is never a pass and never a fail.
2. IMPORT/AST -- exactly one non-test module defines ``probe_port``; no
   non-test module calls ``connect_ex``; the two former probes import no
   ``socket`` and do call ``probe_port``.
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Dict, Iterator

import pytest

from scripts import doctor_checks
from thoughtmachine import doctor as tm_doctor
from web_ui.backend import setup_routes

REPO_ROOT = Path(__file__).resolve().parent.parent
PORT = 8000


# ── faked probe environments ────────────────────────────────────────────────
# A stub is a real executable on PATH, so the production code path
# (subprocess.run via doctor_checks._run) is what runs -- nothing is
# monkeypatched inside the probe itself.

SS_BUSY = """#!/bin/sh
case "$1" in
  -ltn)
    printf 'State   Recv-Q  Send-Q  Local Address:Port  Peer Address:Port\\n'
    printf 'LISTEN  0       128     0.0.0.0:8000        0.0.0.0:*\\n'
    ;;
  -ltnp)
    printf 'State   Recv-Q  Send-Q  Local Address:Port  Peer Address:Port  Process\\n'
    printf 'LISTEN  0       128     0.0.0.0:8000        0.0.0.0:*          users:(("uvicorn",pid=1234,fd=3))\\n'
    ;;
esac
exit 0
"""

#: A listener on a DIFFERENT port: the probe must be port-specific, so this
#: environment means 8000 is FREE.
SS_FREE = """#!/bin/sh
printf 'State   Recv-Q  Send-Q  Local Address:Port  Peer Address:Port\\n'
printf 'LISTEN  0       128     0.0.0.0:5173        0.0.0.0:*\\n'
exit 0
"""

LSOF_BUSY = """#!/bin/sh
printf 'COMMAND  PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME\\n'
printf 'uvicorn 1234 jojo    7u  IPv4  12345      0t0  TCP *:8000 (LISTEN)\\n'
exit 0
"""

#: lsof exits 1 when no listener matches -- that is a FREE port, not an error.
LSOF_FREE = """#!/bin/sh
exit 1
"""

_CASE_STUBS: Dict[str, Dict[str, str]] = {
    # iproute2 present, a listener on the port
    "busy": {"ss": SS_BUSY},
    # iproute2 present, no listener on the port
    "free": {"ss": SS_FREE},
    # macOS: no `ss`, lsof finds the listener
    "lsof_busy": {"lsof": LSOF_BUSY},
    # macOS: no `ss`, lsof finds nothing
    "lsof_free": {"lsof": LSOF_FREE},
    # neither binary exists: the probe CANNOT tell
    "unknown": {},
}

_CASE_STATE: Dict[str, str] = {
    "busy": "in_use",
    "free": "free",
    "lsof_busy": "in_use",
    "lsof_free": "free",
    "unknown": "unknown",
}


@pytest.fixture
def stub_bin():
    """A directory for the probe stubs, on an EXEC-capable filesystem.

    pytest's ``tmp_path`` lives under ``/tmp``, which some sandboxes mount
    ``noexec`` (this project's dev container does): a chmod 0o755 stub there
    then fails exec with EACCES, which the probe correctly reports as
    ``unknown``.  The repo root *is* exec, so the stubs live in a throwaway
    directory there and are removed when the test finishes.
    """
    base = Path(tempfile.mkdtemp(prefix="_port_probe_stubs_", dir=str(REPO_ROOT)))
    try:
        yield base
    finally:
        shutil.rmtree(base, ignore_errors=True)


def _fake_path(base: Path, case: str, monkeypatch) -> None:
    """Point PATH at a directory holding ONLY this case's probe stubs."""
    bin_dir = base / ("bin_" + case)
    bin_dir.mkdir()
    for name, source in _CASE_STUBS[case].items():
        stub = bin_dir / name
        stub.write_text(source, encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("TM_BACKEND_PORT", str(PORT))


# ── receipt 1: the same environment, the same verdict ───────────────────────


@pytest.mark.parametrize("case", sorted(_CASE_STATE))
def test_all_three_callers_name_the_same_state(stub_bin, monkeypatch, case):
    _fake_path(stub_bin, case, monkeypatch)
    expected = _CASE_STATE[case]

    verdict = doctor_checks.probe_port(PORT)
    check = doctor_checks.check_port_free(PORT)
    setup_status, setup_detail = setup_routes._check_port()
    doctor_row = tm_doctor._check_port(PORT)

    # 1. THE one probe names the state
    assert verdict["state"] == expected, verdict
    assert verdict["port"] == PORT

    # 2. the launcher's row carries that same state, and ok is derived from it
    assert check["state"] == expected, check
    assert check["ok"] is (expected == "free")
    assert check["detail"] == verdict["detail"]

    # 3. each caller's OWN vocabulary.  The two rows ask OPPOSITE questions of
    #    the same state, and keep the polarity they always had: the setup
    #    route asks "is the backend answering?" (a listener is ok), the doctor
    #    row asks "is the port free?" (a listener is not free -> FAIL).  What
    #    they may never do is disagree about the STATE.
    if expected == "in_use":
        assert setup_status == "ok"
        assert "listening" in setup_detail
        assert doctor_row["status"] == "FAIL"
        assert "free port %d" % PORT in doctor_row["fix"]
    elif expected == "free":
        assert setup_status == "warn"
        assert "nothing is listening" in setup_detail
        assert doctor_row["status"] == "PASS"
    else:
        assert setup_status == "warn"
        assert "could not verify" in setup_detail
        assert doctor_row["status"] == "WARN"


def test_unknown_is_never_reported_as_a_pass_or_a_fail(stub_bin, monkeypatch):
    """The whole point: cannot-verify is its own state, not a conflict."""
    _fake_path(stub_bin, "unknown", monkeypatch)

    check = doctor_checks.check_port_free(PORT)
    setup_status, setup_detail = setup_routes._check_port()
    row = tm_doctor._check_port(PORT)

    # the launcher reads `reason` to decide "conflict"; unknown must not be one
    assert check["state"] == "unknown"
    assert check["reason"] != "in_use"
    assert check["ok"] is False
    assert "is in use" not in check["detail"]

    # the setup advisory is a WARN and never claims the port is in use
    assert setup_status == "warn"
    assert "could not verify" in setup_detail
    assert "in use" not in setup_detail
    assert "held by" not in setup_detail

    # the doctor table WARNs: neither PASS (verified free) nor FAIL (busy)
    assert row["status"] == "WARN"
    assert "in use" not in row["fix"]


def test_the_cli_gives_unknown_its_own_exit_code(stub_bin, monkeypatch, capsys):
    """0 = free, 1 = in use, 2 = could not tell.  Unknown is neither 0 nor 1."""
    for case, expected_rc in (("free", 0), ("busy", 1), ("unknown", 2)):
        _fake_path(stub_bin, case, monkeypatch)

        rc = doctor_checks.main(["--check-port", str(PORT)])

        payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert payload["state"] == _CASE_STATE[case], (case, payload)
        assert rc == expected_rc, (case, payload)


# ── receipt 2: exactly one implementation, no second socket probe ───────────

#: Directories that hold no shipped source (VCS data, sandboxes, toolcrumbs).
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".thoughtmachine",
        ".worktrees",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        "dist",
        "build",
    }
)

#: The two former socket probers -- now plain translators of the one verdict.
_CALLERS = ("web_ui/backend/setup_routes.py", "thoughtmachine/doctor.py")


def _iter_py_files() -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(REPO_ROOT):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            if name.endswith(".py"):
                yield Path(dirpath) / name


def _is_test_module(path: Path) -> bool:
    rel = path.relative_to(REPO_ROOT)
    return (
        "tests" in rel.parts
        or rel.name.startswith("test_")
        or rel.name == "conftest.py"
    )


def _non_test_modules() -> Dict[str, str]:
    """{repo-relative path: source} for every shipped (non-test) module."""
    sources: Dict[str, str] = {}
    for path in _iter_py_files():
        if _is_test_module(path):
            continue
        sources[path.relative_to(REPO_ROOT).as_posix()] = path.read_text(
            encoding="utf-8", errors="replace"
        )
    return sources


def test_exactly_one_non_test_module_defines_the_probe():
    modules = _non_test_modules()
    assert len(modules) > 0, "sweep found no non-test modules to measure"

    definers = []
    unparsed = []
    for name, source in sorted(modules.items()):
        try:
            tree = ast.parse(source)
        except SyntaxError:
            unparsed.append(name)
            continue
        if any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "probe_port"
            for node in tree.body
        ):
            definers.append(name)

    assert definers == ["scripts/doctor_checks.py"]
    assert unparsed == []


def test_no_non_test_module_calls_connect_ex():
    modules = _non_test_modules()
    assert len(modules) > 0, "sweep found no non-test modules to measure"

    offenders = sorted(name for name, source in modules.items() if "connect_ex" in source)

    assert offenders == []


@pytest.mark.parametrize("caller", _CALLERS)
def test_the_callers_own_no_socket_probe_and_call_the_one_probe(caller):
    modules = _non_test_modules()
    assert len(modules) > 0, "sweep found no non-test modules to measure"
    assert caller in modules, caller

    tree = ast.parse(modules[caller])

    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert "socket" not in imported, (caller, sorted(imported))

    called_attrs = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "probe_port" in called_attrs, caller
    assert not ({"connect_ex", "bind"} & called_attrs), sorted(called_attrs)
