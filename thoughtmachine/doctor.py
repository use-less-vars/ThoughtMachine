#!/usr/bin/env python3
"""thoughtmachine/doctor.py -- system health table for ThoughtMachine.

Runnable from the repo root with ``python3 -m thoughtmachine.doctor``.
Stdlib only; reuses the check helpers from scripts/doctor_checks.py where
possible (check_node_version, check_docker_daemon, check_docker_group,
check_venv, check_dot_thoughtmachine_writable).

Prints a table:

      Check                     Status     Fix
      Python >=3.11             PASS
      Node >=18                 PASS
      ...

and exits 1 when any check FAILs, else 0.

The module has no side effects at import time; the small ``_check_*``
helpers and ``_which``/``_run``/``_python_version_ok`` are module-level so
tests can monkeypatch them.  The port check runs no probe of its own: it
reads ``scripts.doctor_checks.probe_port``, the one probe the launcher and the
setup-status route also read.
"""

from __future__ import annotations
from thoughtmachine.vault import vault_root

import os
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional

from scripts import doctor_checks


# ---------------------------------------------------------------------------
# monkeypatchable primitives
# ---------------------------------------------------------------------------


def _which(name: str) -> Optional[str]:
    """Return the path to ``name`` on PATH, or None (shutil.which)."""
    return shutil.which(name)


def _run(cmd: List[str], timeout: int = 60) -> subprocess.CompletedProcess:
    """Run ``cmd`` with captured text output (subprocess.run)."""
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
    )


def _python_version_ok() -> bool:
    """True when the running python3 is >= 3.11.

    Parses the "major minor" pair printed by ``python3 -c``.
    """
    try:
        proc = _run(
            [sys.executable, "-c", "import sys; print('%d %d' % sys.version_info[:2])"],
            timeout=15,
        )
    except Exception:
        return False
    if proc.returncode != 0:
        return False
    parts = (proc.stdout or "").split()
    if len(parts) < 2:
        return False
    try:
        major, minor = int(parts[0]), int(parts[1])
    except ValueError:
        return False
    return (major, minor) >= (3, 11)


# ---------------------------------------------------------------------------
# individual checks -> {"check": str, "status": "PASS"|"WARN"|"FAIL", "fix": str}
# ---------------------------------------------------------------------------


def _check_python() -> Dict[str, Any]:
    name = "Python >=3.11"
    if _which("python3") is None:
        return {"check": name, "status": "FAIL", "fix": "sudo apt-get install python3"}
    if _python_version_ok():
        return {"check": name, "status": "PASS", "fix": ""}
    return {"check": name, "status": "FAIL", "fix": "install Python >= 3.11 (https://www.python.org/downloads/)"}


def _check_node() -> Dict[str, Any]:
    name = "Node >=18"
    result = doctor_checks.check_node_version("18")
    if result.get("ok"):
        return {"check": name, "status": "PASS", "fix": ""}
    return {"check": name, "status": "FAIL", "fix": "install Node.js >= 18 (https://nodejs.org)"}


def _check_docker_daemon() -> Dict[str, Any]:
    name = "Docker daemon"
    result = doctor_checks.check_docker_daemon()
    if result.get("ok"):
        return {"check": name, "status": "PASS", "fix": ""}
    reason = result.get("reason")
    if reason == "daemon_down":
        fix = "sudo systemctl enable --now docker"
    elif reason == "lib_missing":
        fix = "install Docker (https://docs.docker.com/engine/install/)"
    elif reason == "permission_denied":
        fix = "add your user to the docker group and re-login"
    else:
        fix = "see: %s" % (result.get("detail") or "docker info failed")
    return {"check": name, "status": "FAIL", "fix": fix}


def _check_docker_group() -> Dict[str, Any]:
    name = "Docker group"
    result = doctor_checks.check_docker_group()
    if result.get("ok"):
        return {"check": name, "status": "PASS", "fix": ""}
    return {"check": name, "status": "FAIL", "fix": "sudo usermod -aG docker $USER"}


def _check_port(port: int) -> Dict[str, Any]:
    """Port check, read from THE one probe (``doctor_checks.probe_port``).

    ``unknown`` -- the probe could not tell -- is a WARN, never a PASS and
    never a FAIL: an unverifiable port must not fail an install.
    """
    name = "Port %d free" % port
    verdict = doctor_checks.probe_port(port)
    state = verdict.get("state")
    if state == doctor_checks.PORT_FREE:
        return {"check": name, "status": "PASS", "fix": ""}
    if state == doctor_checks.PORT_IN_USE:
        return {"check": name, "status": "FAIL", "fix": "free port %d (stop the process using it)" % port}
    return {
        "check": name,
        "status": "WARN",
        "fix": "could not verify port %d: %s" % (port, verdict.get("detail") or state),
    }


def _check_port_env(name: str, default: int) -> Dict[str, Any]:
    """Port check for the port named by env var ``name`` (default ``default``).

    The launcher (start_thoughtmachine.sh) and origin_policy.py already treat
    TM_BACKEND_PORT / TM_FRONTEND_PORT as the source of truth, so the table
    reports on the same ports. A value that is not a port FAILs by name: the
    default is NOT substituted silently, because a misconfigured port is
    exactly what this table exists to surface.
    """
    raw = os.environ.get(name, "")
    port: Optional[int] = default
    if raw.strip():
        try:
            port = int(raw.strip(), 10)
        except ValueError:
            port = None
        if port is not None and not 1 <= port <= 65535:
            port = None
    if port is None:
        return {
            "check": "Port %s" % name,
            "status": "FAIL",
            "fix": "%s='%s' is not a port (expected 1-65535)" % (name, raw),
        }
    return _check_port(port)


def _check_venv() -> Dict[str, Any]:
    name = "Venv healthy"
    result = doctor_checks.check_venv(".venv")
    if result.get("ok"):
        return {"check": name, "status": "PASS", "fix": ""}
    return {"check": name, "status": "FAIL", "fix": "python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"}


def _check_vault() -> Dict[str, Any]:
    name = "Vault writable"
    result = doctor_checks.check_dot_thoughtmachine_writable()
    if result.get("ok"):
        return {"check": name, "status": "PASS", "fix": ""}
    return {"check": name, "status": "FAIL", "fix": "sudo chown -R $USER ~/.thoughtmachine"}


def _check_vault_repair() -> Dict[str, Any]:
    """Report machine-applyable vault drift; fixes happen via CLI/UI REST only.

    Read-only: runs vault_repair.run_inspection() and FAILs when findings
    that can be machine-applied exist, pointing the operator at the CLI
    command and the Vault Health REST endpoints. A missing vault root (or an
    engine that is not importable here, e.g. installer preflight) is PASS.
    """
    name = "Vault repair"
    fix = (
        "apply via CLI: python3 -m thoughtmachine.vault_repair --apply; "
        "UI REST: /api/vault/repair/status, /api/vault/repair/apply"
    )
    try:
        from thoughtmachine.vault_repair import run_inspection
    except Exception:
        return {"check": name, "status": "PASS", "fix": ""}
    env_root = os.environ.get("THOUGHTMACHINE_VAULT_ROOT")
    root = env_root if env_root else str(vault_root())
    if not os.path.isdir(root):
        return {"check": name, "status": "PASS", "fix": ""}
    try:
        report = run_inspection(root)
        summary = (report or {}).get("summary") or {}
        machine = int(summary.get("by_classification", {}).get("machine_apply", 0) or 0)
    except Exception:
        machine = -1
    if machine:
        return {"check": name, "status": "FAIL", "fix": fix}
    return {"check": name, "status": "PASS", "fix": ""}


def run_checks() -> List[Dict[str, Any]]:
    """Run all checks in order and return the list of result dicts."""
    return [
        _check_python(),
        _check_node(),
        _check_docker_daemon(),
        _check_docker_group(),
        _check_port_env("TM_BACKEND_PORT", 8000),
        _check_port_env("TM_FRONTEND_PORT", 5173),
        _check_venv(),
        _check_vault(),
        _check_vault_repair(),
    ]


def main(argv: Optional[List[str]] = None) -> int:
    """Print the health table; return 1 when any check FAILed, else 0."""
    print("  " + "Check".ljust(24) + "Status".ljust(10) + "Fix")
    failed = False
    for result in run_checks():
        name = result.get("check", "")
        status = result.get("status", "FAIL")
        fix = result.get("fix", "")
        if status == "FAIL":
            failed = True
        print("  " + name.ljust(24) + status.ljust(10) + fix)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
