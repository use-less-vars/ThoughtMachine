"""setup_routes.py -- the first-run "setup status" probe.

``GET /api/setup/status`` answers the one first-run question -- "is this
install usable yet?" -- as a flat list of checks::

    {"ok": bool, "checks": [{"id": ..., "status": "ok"|"warn"|"fail",
                             "detail": "short text",
                             "advisory": bool}, ...]}

``ok`` is True exactly when NO check reports ``"fail"``.

Every check carries its own ``"advisory"`` flag (``true`` for the five
advisory ids, ``false`` for the three required ones), so a consumer never
has to hard-code the id list to tell "this warning cannot fail the
install" from "this required check is unhappy".

Required (may fail): the home directory resolves, the vault root is actually
writable (a real temp-file write, not an ``os.access`` guess), and the web UI
auth token store is usable.

Advisory (never fail -- they report ``"ok"`` or ``"warn"``): Python version /
venv, git on PATH, the built frontend ``dist/index.html``, Docker, and the
backend port.  Docker is OPTIONAL on every platform and is reported through
the shared cached probe (``infra.docker_availability``); the raw SDK/OS text
is never echoed here (operator finding W8: a Windows first run where Docker
Desktop cannot start must not turn the status probe into an error wall).

No check may raise: every one runs inside a guard that converts an exception
into ``{"status": "fail", "detail": <short text>}`` for a required check and
``{"status": "warn", "detail": <short text>}`` for an advisory one -- so an
advisory probe can never fail the install.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, Tuple

from fastapi import APIRouter

from scripts import doctor_checks
from thoughtmachine.vault import resolve_home_dir, vault_root

router = APIRouter(prefix="/api/setup")

#: Port the backend serves the API on (the launcher's TM_BACKEND_PORT default).
DEFAULT_BACKEND_PORT = 8000

#: How much of a child-process line is kept in a detail string.
_DETAIL_MAX = 160


def _short(text: Any) -> str:
    """One line, bounded, never empty."""
    line = str(text or "").strip().splitlines()
    out = line[0] if line else ""
    if len(out) > _DETAIL_MAX:
        out = out[:_DETAIL_MAX]
    return out or type(text).__name__


def _result(
    check_id: str, status: str, detail: str, advisory: bool
) -> Dict[str, Any]:
    """One check row: the four keys the endpoint promises, never fewer."""
    return {
        "id": check_id,
        "status": status,
        "detail": detail,
        "advisory": advisory,
    }


# ── required checks ───────────────────────────────────────────────────────
def _check_home() -> Tuple[str, str]:
    home = str(resolve_home_dir())
    if not home:
        return "fail", "the home directory could not be resolved"
    return "ok", home


def _check_vault_writable() -> Tuple[str, str]:
    root = Path(str(vault_root()))
    if not root.is_dir():
        return "fail", f"{root} does not exist"
    fd, tmp = tempfile.mkstemp(prefix=".setup-status-", dir=str(root))
    try:
        os.close(fd)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return "ok", f"{root} is writable"


def _check_auth_token() -> Tuple[str, str]:
    """Read the token store the boundary checks against; never mint one."""
    from web_ui.backend import auth_token

    path = auth_token.token_path()
    token = auth_token.read_token()
    if token:
        return "ok", f"configured ({path})"
    return "warn", f"{path} does not exist yet - minted on the next server start"


# ── advisory checks ───────────────────────────────────────────────────────
def _check_python() -> Tuple[str, str]:
    major, minor = sys.version_info[:2]
    in_venv = sys.prefix != sys.base_prefix
    where = "venv" if in_venv else "system interpreter"
    detail = f"Python {major}.{minor} ({where})"
    if (major, minor) < (3, 11):
        return "warn", f"{detail} - Python >= 3.11 is required"
    return "ok", detail


def _check_git() -> Tuple[str, str]:
    """git on PATH is enough: the probe never spawns a child process."""
    path = shutil.which("git")
    if not path:
        return "warn", "git was not found on PATH"
    return "ok", path


def _frontend_dist() -> Path:
    """The dist directory the running server serves (server._FRONTEND_DIST)."""
    try:
        from web_ui.backend import server as _server

        return Path(_server._FRONTEND_DIST)
    except Exception:
        return Path(__file__).resolve().parent.parent / "frontend" / "dist"


def _check_dist() -> Tuple[str, str]:
    index = _frontend_dist() / "index.html"
    if index.is_file():
        return "ok", str(index)
    return (
        "warn",
        f"{index} is missing - run the launcher once to build the frontend",
    )


def _check_docker() -> Tuple[str, str]:
    """Docker is optional: unavailable is a WARN with one plain line."""
    try:
        from infra.docker_availability import status_block

        block = status_block() or {}
    except Exception:
        return "warn", "Docker not available - optional: probe unavailable"
    if block.get("available"):
        version = block.get("version")
        return "ok", f"Docker available ({version})" if version else "Docker available"
    note = block.get("note") or (
        f"Docker not available - optional: {block.get('reason') or 'unknown'}"
    )
    return "warn", _short(note)


def _backend_port() -> int:
    raw = os.environ.get("TM_BACKEND_PORT", "").strip()
    try:
        port = int(raw, 10)
    except ValueError:
        return DEFAULT_BACKEND_PORT
    return port if 1 <= port <= 65535 else DEFAULT_BACKEND_PORT


def _check_port() -> Tuple[str, str]:
    """Advisory: the backend port, read from THE one probe.

    This module runs no probe of its own -- ``doctor_checks.probe_port`` is the
    same verdict the launcher and ``thoughtmachine.doctor`` read, so the three
    answers cannot disagree.  ``unknown`` (the probe could not tell) is its own
    state: it is reported as a WARN carrying the probe's own text, never as "in
    use" and never as a failure.
    """
    port = _backend_port()
    verdict = doctor_checks.probe_port(port)
    state = verdict.get("state")
    if state == doctor_checks.PORT_IN_USE:
        return "ok", f"127.0.0.1:{port} is listening"
    if state == doctor_checks.PORT_FREE:
        return "warn", f"nothing is listening on 127.0.0.1:{port} yet"
    return (
        "warn",
        f"could not verify 127.0.0.1:{port}: {verdict.get('detail') or state}",
    )


# ── the table ─────────────────────────────────────────────────────────────
#: (id, callable) in display order.  Required checks first.
_CHECKS: Tuple[Tuple[str, Callable[[], Tuple[str, str]]], ...] = (
    ("home", _check_home),
    ("vault_writable", _check_vault_writable),
    ("auth_token", _check_auth_token),
    ("python", _check_python),
    ("git", _check_git),
    ("dist", _check_dist),
    ("docker", _check_docker),
    ("port", _check_port),
)

#: Check ids that are ADVISORY: they may report ``"ok"`` or ``"warn"`` only, so
#: neither a raising probe nor an unexpected status token can turn one into a
#: ``"fail"`` -- and so neither can flip the top-level ``ok``.  Every other id
#: in ``_CHECKS`` is REQUIRED and may fail.  Membership here is also what the
#: per-check ``"advisory"`` boolean in the response reports.
_ADVISORY_CHECK_IDS: frozenset = frozenset({"python", "git", "dist", "docker", "port"})


def run_checks() -> list:
    """Run every check; an exception never escapes as an error.

    A REQUIRED check that raises (or returns an unexpected status token)
    becomes a ``"fail"``; an ADVISORY one becomes a ``"warn"``, because the
    contract is that advisory checks report ``"ok"``/``"warn"`` only.
    """
    results = []
    for check_id, fn in _CHECKS:
        advisory = check_id in _ADVISORY_CHECK_IDS
        degraded = "warn" if advisory else "fail"
        try:
            status, detail = fn()
        except Exception as exc:  # noqa: BLE001 - a probe must never raise
            results.append(
                _result(
                    check_id,
                    degraded,
                    _short(f"{type(exc).__name__}: {exc}"),
                    advisory,
                )
            )
            continue
        if status not in ("ok", "warn", "fail") or (advisory and status == "fail"):
            status, detail = degraded, _short(f"unexpected status {status!r}: {detail}")
        results.append(_result(check_id, status, _short(detail), advisory))
    return results


@router.get("/status")
def setup_status() -> Dict[str, Any]:
    """Report first-run setup state. Never raises; never echoes a secret."""
    checks = run_checks()
    return {
        "ok": not any(c["status"] == "fail" for c in checks),
        "checks": checks,
    }
