"""Docker availability: ONE cached, quiet probe of the Docker daemon.

Docker is OPTIONAL for ThoughtMachine.  On a Windows first run where Docker
Desktop cannot start ("Virtualization is disabled in firmware") or WSL reports
``HCS_E_HYPERV_NOT_INSTALLED``, the daemon is simply absent: the named pipe
``\\\\.\\pipe\\docker_engine`` does not exist and the SDK raises
``CreateFile ... The system cannot find the file specified``.

Polling that raw error on every UI request is what made first-run unreadable
(operator finding W8).  This module therefore:

* probes ONCE and caches the verdict (``probe()``),
* classifies the raw text into a small stable reason token
  (``classify_docker_error()``),
* backs off re-probing after a failure: 30s -> 60s -> 300s cap
  (``backoff_delay()``),
* emits ONE quiet line per distinct reason, never the raw SDK text
  (``log_unavailable_once()``).

Nothing here automates virtualization, BIOS, WSL or Docker Desktop setup.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import Any, Callable, Dict, Optional, Tuple

try:  # route through the agent logging facade when it is importable
    from agent.logging import log as _agent_log
except ImportError:  # pragma: no cover - defensive
    _agent_log = None

logger = logging.getLogger(__name__)

#: Log tag used for every line this module emits.
COMPONENT = "docker_availability"

# ── Reason vocabulary ─────────────────────────────────────────────────────
REASON_OK = "ok"
REASON_DAEMON_MISSING = "daemon_missing"
REASON_PIPE_MISSING = "pipe_missing"
REASON_WSL_HYPERV = "wsl_hyperv"
REASON_VIRTUALIZATION_DISABLED = "virtualization_disabled"
REASON_NOT_INSTALLED = "not_installed"
REASON_PERMISSION_DENIED = "permission_denied"
REASON_UNKNOWN = "unknown"

#: Re-probe delays (seconds) after 1, 2, 3+ consecutive failures. The last
#: entry is the cap, so a permanently daemon-less host settles on one probe
#: every 5 minutes instead of one per UI poll.
BACKOFF_SCHEDULE: Tuple[float, ...] = (30.0, 60.0, 300.0)

#: How long a SUCCESSFUL probe stays good for (seconds).
AVAILABLE_TTL = 30.0

#: Legacy reason tokens kept for the /api/health/containers contract.
LEGACY_DAEMON_DOWN = "daemon_down"
LEGACY_PERMISSION_DENIED = "permission_denied"
LEGACY_LIB_MISSING = "lib_missing"
LEGACY_IMPORT_FAILED = "import_failed"
LEGACY_HOST_UNREACHABLE = "docker_host_unreachable"

# ── Message tokens (lower-cased) ──────────────────────────────────────────
_VIRTUALIZATION_TOKENS = ("virtualization is disabled", "virtualisation is disabled")
_HYPERV_TOKENS = (
    "hcs_e_hyperv_not_installed",
    "hcs_e_",
    "hyperv",
    "hypervisor",
)
_NOT_INSTALLED_TOKENS = (
    "command not found",
    "not recognized as an internal or external command",
    "executable file not found",
    "docker: not found",
    "no such file or directory: 'docker'",
    'no such file or directory: "docker"',
)
_PERMISSION_TOKENS = ("permission denied", "access is denied", "docker.sock: permission")
_PIPE_TOKENS = ("docker_engine", "//./pipe/", "\\\\pipe\\", "named pipe")
_DAEMON_MISSING_TOKENS = (
    "createfile",
    "the system cannot find the file specified",
    "docker host unreachable",
    "cannot connect",
    "connection refused",
    "is the docker daemon running",
    "error while fetching server api version",
    "no such file or directory",
    "docker daemon",
    "daemon",
    "socket",
    "connect",
    "timeout",
    "unreachable",
)


def _log(level: str, component: str, message: str) -> None:
    """Log via the agent logging facade when available, else stdlib logging."""
    if _agent_log is not None:
        _agent_log(level, component, message)
    else:
        getattr(logger, level.lower(), logger.info)(message)


# ── Classification ────────────────────────────────────────────────────────
def classify_docker_error(error: Any) -> str:
    """Map a raw Docker SDK / OS error to a stable reason token.

    Pure: takes an exception or a message string and returns one of the
    ``REASON_*`` tokens.  Never raises.
    """
    if isinstance(error, BaseException):
        if isinstance(error, FileNotFoundError):
            return REASON_NOT_INSTALLED
        if isinstance(error, PermissionError):
            return REASON_PERMISSION_DENIED
        message = f"{type(error).__name__}: {error}"
    else:
        message = str(error or "")
    low = message.lower()

    if any(token in low for token in _VIRTUALIZATION_TOKENS):
        return REASON_VIRTUALIZATION_DISABLED
    if "virtualization" in low and "disabled" in low:
        return REASON_VIRTUALIZATION_DISABLED
    if any(token in low for token in _HYPERV_TOKENS):
        return REASON_WSL_HYPERV
    if any(token in low for token in _NOT_INSTALLED_TOKENS):
        return REASON_NOT_INSTALLED
    if any(token in low for token in _PERMISSION_TOKENS):
        return REASON_PERMISSION_DENIED
    if any(token in low for token in _PIPE_TOKENS):
        # A named pipe that is not there is the Windows "no daemon" signal.
        return REASON_PIPE_MISSING
    if any(token in low for token in _DAEMON_MISSING_TOKENS):
        return REASON_DAEMON_MISSING
    return REASON_UNKNOWN


def legacy_reason_for(error: Any) -> str:
    """The pre-existing /api/health/containers ``docker.reason`` token.

    Kept byte-compatible with the previous endpoint logic so existing callers
    and CI checks (reason in {daemon_down, lib_missing, permission_denied})
    keep working.
    """
    message = str(error or "")
    low = message.lower()
    if isinstance(error, PermissionError) or "permission denied" in low:
        return LEGACY_PERMISSION_DENIED
    if any(token in low for token in (
            "connection refused", "cannot connect", "socket",
            "connect", "timeout", "daemon")):
        return LEGACY_DAEMON_DOWN
    return LEGACY_HOST_UNREACHABLE


def _hint_for(legacy: str, reason: str) -> Optional[str]:
    """One-line, actionable-or-optional wording. Never the raw SDK text."""
    if legacy == LEGACY_PERMISSION_DENIED:
        return (
            "Add your user to the docker group "
            "(sudo usermod -aG docker $USER) and re-login, or run the server "
            "as a docker-group user."
        )
    if legacy == LEGACY_LIB_MISSING:
        return "Install the Docker SDK: .venv/bin/pip install docker"
    if reason == REASON_VIRTUALIZATION_DISABLED:
        return (
            "Docker not available - optional: Docker Desktop reports "
            "virtualization is disabled. Containers stay off; everything else "
            "runs locally."
        )
    if reason == REASON_WSL_HYPERV:
        return (
            "Docker not available - optional: WSL reports the hypervisor is "
            "not installed. Containers stay off; everything else runs locally."
        )
    if reason == REASON_NOT_INSTALLED:
        return (
            "Docker not available - optional: the Docker CLI/SDK was not "
            "found. Containers stay off; everything else runs locally."
        )
    if legacy == LEGACY_DAEMON_DOWN:
        return (
            "Docker not available - optional: no Docker daemon to connect to. "
            "Start Docker Desktop only if you need containers."
        )
    return (
        "Docker not available - optional: the Docker daemon could not be "
        "reached. Containers stay off; check DOCKER_HOST only if you need "
        "them."
    )


def _classify_import_failure(exc: BaseException) -> Tuple[str, str, Optional[str]]:
    """(reason, legacy_reason, hint) for a failed ``import docker``."""
    reason = classify_docker_error(exc)
    if not isinstance(exc, ImportError):
        return reason, LEGACY_HOST_UNREACHABLE, _hint_for(
            LEGACY_HOST_UNREACHABLE, reason)
    legacy = LEGACY_LIB_MISSING
    hint = _hint_for(LEGACY_LIB_MISSING, reason)
    try:  # a docker-backed TOOL that failed to import is a different problem
        import tools  # noqa: PLC0415 - optional, only for the refinement
        failed = [
            f for f in getattr(tools, "IMPORT_FAILURES", [])
            if f.get("tool") in ("DockerCodeRunner", "container_control")
        ]
        if failed:
            legacy = LEGACY_IMPORT_FAILED
            hint = (
                "The Docker tool failed to load: "
                f"{failed[0].get('error')} - check the server logs"
            )
    except Exception:  # pragma: no cover - defensive
        pass
    return reason, legacy, hint


# ── Backoff schedule ──────────────────────────────────────────────────────
def backoff_delay(fail_streak: int) -> float:
    """Seconds to wait before re-probing after ``fail_streak`` failures.

    Pure.  0 for a zero/negative streak (never failed), else the schedule
    entry for that streak, with the last entry as the cap.
    """
    if fail_streak <= 0:
        return 0.0
    index = min(fail_streak - 1, len(BACKOFF_SCHEDULE) - 1)
    return float(BACKOFF_SCHEDULE[index])


def _reuse_ttl(status: Dict[str, Any], fail_streak: int) -> float:
    """How long a cached verdict may be reused without re-probing."""
    if status.get("available"):
        return AVAILABLE_TTL
    return backoff_delay(fail_streak)


# ── The probe itself ──────────────────────────────────────────────────────
def _record(available: bool, reason: str, legacy: Optional[str],
            hint: Optional[str], version: Optional[str],
            error: Optional[str]) -> Dict[str, Any]:
    note = (
        "Docker available" if available
        else f"Docker not available - optional: {reason}"
    )
    return {
        "available": bool(available),
        "reason": reason,
        "note": note,
        "legacy_reason": legacy,
        "hint": hint,
        "version": version,
        "error": error,
    }


def _probe_once() -> Dict[str, Any]:
    """Do the actual single probe.  NEVER raises.

    Goes through the docker SDK, which resolves DOCKER_HOST / the Windows named
    pipe / the unix socket, so this is the same path the rest of the codebase
    takes.
    """
    client = None
    try:
        import docker as _docker
    except Exception as exc:
        reason, legacy, hint = _classify_import_failure(exc)
        return _record(False, reason, legacy, hint, None, str(exc))
    try:
        client = _docker.from_env()
        try:
            base_url = getattr(getattr(client, "api", None), "base_url", None)
            if base_url:
                _log("INFO", COMPONENT,
                     f"docker client resolved base_url={base_url} "
                     f"(DOCKER_HOST={os.environ.get('DOCKER_HOST')!r})")
        except Exception:
            pass
        client.ping()
        version = None
        try:
            version = client.version().get("Version")
        except Exception:
            version = None
        return _record(True, REASON_OK, None, None, version, None)
    except Exception as exc:
        reason = classify_docker_error(exc)
        legacy = legacy_reason_for(exc)
        return _record(False, reason, legacy, _hint_for(legacy, reason),
                       None, str(exc))
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


# ── Cache + one-quiet-line logging ────────────────────────────────────────
_cache: Dict[str, Any] = {
    "key": None,
    "status": None,
    "at": 0.0,
    "fail_streak": 0,
    "logged": set(),
}


def reset_cache() -> None:
    """Drop the cached verdict and the log-once memory (tests / re-check)."""
    _cache["key"] = None
    _cache["status"] = None
    _cache["at"] = 0.0
    _cache["fail_streak"] = 0
    _cache["logged"] = set()


def _probe_key() -> Tuple[Any, Any]:
    """What a cached verdict depends on: DOCKER_HOST + the SDK entry point.

    Replacing ``docker.from_env`` (or the whole ``docker`` module) invalidates
    the cache, which keeps the probe honest across mocks and re-imports.
    """
    module = sys.modules.get("docker")
    return (os.environ.get("DOCKER_HOST"),
            getattr(module, "from_env", None) if module is not None else None)


def log_unavailable_once(status: Dict[str, Any],
                         emit: Optional[Callable[[str, str, str], None]] = None
                         ) -> bool:
    """Emit ONE plain line per distinct unavailable reason.  Returns True if it
    logged.

    The raw SDK/OS text never reaches the log: Docker is optional, so the line
    is the one-line "optional" wording.
    """
    reason = status.get("reason") or REASON_UNKNOWN
    logged = _cache["logged"]
    if reason in logged:
        return False
    logged.add(reason)
    note = status.get("note") or f"Docker not available - optional: {reason}"
    (emit or _log)("WARNING", COMPONENT, note)
    return True


def probe(force: bool = False, now: Optional[float] = None
          ) -> Dict[str, Any]:
    """Probe the Docker daemon at most once per backoff window.

    Cached: a second call inside the window re-probes nothing.  NEVER raises.
    """
    clock = time.monotonic() if now is None else float(now)
    key = _probe_key()
    cached = _cache["status"]
    if cached is not None and not force and _cache["key"] == key:
        if clock - _cache["at"] < _reuse_ttl(cached, _cache["fail_streak"]):
            return dict(cached)
    try:
        status = _probe_once()
    except Exception as exc:  # _probe_once never raises; belt and braces
        status = _record(False, classify_docker_error(exc),
                         legacy_reason_for(exc), None, None, str(exc))
    if not isinstance(status, dict):
        status = _record(False, REASON_UNKNOWN,
                         LEGACY_HOST_UNREACHABLE,
                         _hint_for(LEGACY_HOST_UNREACHABLE, REASON_UNKNOWN),
                         None, None)
    _cache["key"] = _probe_key()
    _cache["status"] = dict(status)
    _cache["at"] = clock
    if status.get("available"):
        _cache["fail_streak"] = 0
    else:
        _cache["fail_streak"] = int(_cache.get("fail_streak", 0)) + 1
        log_unavailable_once(status)
    return dict(status)


def status_block(status: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The tiny read-only block surfaced to the UI: available/reason/note."""
    record = probe() if status is None else status
    return {
        "available": bool(record.get("available")),
        "reason": record.get("reason") or REASON_UNKNOWN,
        "note": record.get("note")
                or f"Docker not available - optional: "
                   f"{record.get('reason') or REASON_UNKNOWN}",
    }
