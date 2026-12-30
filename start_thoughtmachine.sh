#!/usr/bin/env bash
#===============================================================================
# start_thoughtmachine.sh
#
#  Preflight doctor + launcher for ThoughtMachine.
#  Runs all checks first; when they pass it starts the app:
#    * default (prod): production mode, single process -- backend serves the
#                      built frontend from web_ui/frontend/dist on
#                      TM_BACKEND_PORT (default 8000). Fast. For daily use.
#                      The bundle is rebuilt ONLY when the frontend inputs
#                      changed: scripts/frontend_build_gate.py hashes them
#                      (content, never mtimes) and remembers the hash in
#                      web_ui/frontend/.dist-build-stamp. No stamp, changed
#                      hash, or a missing/empty dist/ all mean "build"; a
#                      matching stamp plus a real dist/ means "skip".
#                      Force a rebuild with --rebuild-frontend or
#                      TM_FORCE_FRONTEND_BUILD=1.
#    * --dev / -d:     development mode -- vite dev server on TM_FRONTEND_PORT
#                      (default 5173) in the background, plus the backend.
#                      Slow (unbundled modules, HMR, dev React). For editing
#                      frontend code only.
#    * --doctor:       preflight (tolerates a missing/unusable Docker daemon) +
#                      start the backend, verify /api/health, print
#                      BACKEND-HEALTHY and keep running.
#    * --check-only:   run ONLY the preflight checks, then exit 0 without
#                      starting anything (also honors TM_CHECK_ONLY=1).
#
#  The backend is always started in the background; its stdout+stderr are
#  mirrored to the console AND appended to logs/backend_startup.log (via
#  `tee -a`). The previous run's log is rotated first to
#  logs/backend_startup.<UTC>.log (newest 5 kept). Every backend death is
#  appended to logs/backend_death.log -- raw status, decoded cause ("exit N" /
#  "signal N SIGNAME"), launcher pid/pgid/sid, cwd and the startup-log tail --
#  plus one topology record per launch. The script polls
#  http://127.0.0.1:<TM_BACKEND_PORT>/api/health for up to 30 s before
#  considering the backend up. The frontend is only started after the
#  backend is healthy.
#===============================================================================
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Make sure standard system paths are on PATH for docker detection even in
# minimal environments (cron/systemd, non-login shells).
case ":$PATH:" in *:/usr/bin:*) ;; *) export PATH="/usr/bin:$PATH" ;; esac
case ":$PATH:" in *:/usr/sbin:*) ;; *) export PATH="/usr/sbin:$PATH" ;; esac
mkdir -p "$SCRIPT_DIR/logs"

DOCTOR="$SCRIPT_DIR/scripts/doctor_checks.py"
DEV_MODE=false
CHECK_ONLY=false
DOCTOR_MODE=false
FORCE_FRONTEND_BUILD=false

for arg in "$@"; do
    case "$arg" in
        --dev|-d)           DEV_MODE=true ;;
        --prod|-p)          DEV_MODE=false ;;   # legacy alias; prod is now default
        --check-only)       CHECK_ONLY=true ;;
        --doctor)           DOCTOR_MODE=true ;;
        --rebuild-frontend) FORCE_FRONTEND_BUILD=true ;;   # ignore the stamp
        --help|-h)
            echo "Usage: $0 [--dev] [--check-only] [--doctor] [--rebuild-frontend]"
            echo "  (default)     production: backend serves the built frontend on one port"
            echo "  --dev / -d    development: vite dev server on TM_FRONTEND_PORT (slow, HMR)"
            echo "  --check-only  run preflight checks only, then exit 0"
            echo "  --rebuild-frontend"
            echo "                rebuild the production bundle even if the inputs are"
            echo "                unchanged (same as TM_FORCE_FRONTEND_BUILD=1)"
            echo "  --doctor      preflight (Docker problems only warn) + start the backend,"
            echo "                verify /api/health, print BACKEND-HEALTHY and keep running"
            exit 0
            ;;
        *)
            echo "Unknown argument: $arg"
            echo "Usage: $0 [--dev] [--check-only] [--doctor] [--rebuild-frontend]"
            exit 1
            ;;
    esac
done
if [ "${TM_CHECK_ONLY:-}" = "1" ]; then
    CHECK_ONLY=true
fi

# TM_REQUIRE_DOCKER: strict opt-in for failing the boot on a Docker problem.
# Value "1" ONLY (mirrors install.sh's DOCKER_NONFATAL idiom); unset/empty/any
# other value keeps Docker optional, so a Docker problem degrades the boot
# (warn + continue) instead of refusing to start.
TM_REQUIRE_DOCKER="${TM_REQUIRE_DOCKER:-}"
if [ "$TM_REQUIRE_DOCKER" = "1" ]; then
    DOCKER_REQUIRED=1
else
    DOCKER_REQUIRED=0
fi

# TM_REQUIRE_FRONTEND: strict opt-in for failing the boot on a frontend problem.
# Value "1" ONLY (mirrors TM_REQUIRE_DOCKER above); unset/empty/any other value
# keeps the frontend optional, so a frontend dev-server failure degrades the
# boot (warn + continue with the backend only) instead of refusing to start.
TM_REQUIRE_FRONTEND="${TM_REQUIRE_FRONTEND:-}"
if [ "$TM_REQUIRE_FRONTEND" = "1" ]; then
    FRONTEND_REQUIRED=1
else
    FRONTEND_REQUIRED=0
fi

# TM_BACKEND_PORT / TM_FRONTEND_PORT: ports the launcher binds and probes.
# Defaults preserve the historical values exactly (backend 8000, frontend 5173)
# so an unset environment behaves the same as before.
TM_BACKEND_PORT="${TM_BACKEND_PORT:-8000}"
TM_FRONTEND_PORT="${TM_FRONTEND_PORT:-5173}"

doctor() {
    python3 "$DOCTOR" "$@"
}

# Extract a field from a JSON document passed on stdin. Prints "" on any error.
json_get() {
    python3 -c 'import json,sys
d = json.load(sys.stdin)
print(d.get(sys.argv[1], "") if isinstance(d, dict) else "")' "$1" 2>/dev/null || true
}

BACKEND_PID=""
VITE_PID=""
BACKEND_LOG="$SCRIPT_DIR/logs/backend_startup.log"

# ---------------------------------------------------------------------------
# Crash receipt: an append-only witness for backend deaths.
#
# The witness must not be the victim: every record is appended with ">>" and is
# written *before* this process can die, so a backend that is SIGKILLed (and a
# launcher that is killed with it) still leaves a parseable trace behind.  The
# file is private (0600) and never truncated.  Record kinds:
#   backend_exit|ts=..|pid=..|status=..|cause=..|launcher=..|pgid=..|sid=..|cwd=..
#   tail|..                        last RECEIPT_TAIL lines of the startup log
#   topology|ts=..|role=..|..      once per launch: launcher + backend
#   kill_switch|..                 written by kill_thoughtmachine.sh
# ---------------------------------------------------------------------------
DEATH_LOG="$SCRIPT_DIR/logs/backend_death.log"
RECEIPT_KEEP=5          # rotated backend_startup.*.log files to retain
RECEIPT_TAIL=60         # startup-log lines copied into the receipt at death
RECEIPT_LINE_MAX=500    # per-line truncation for those copied lines
BACKEND_EXIT_RECORDED=0

# ISO-8601 local time with its UTC offset, e.g. 2025-01-31T09:15:02+0100.
receipt_ts() {
    date +%Y-%m-%dT%H:%M:%S%z
}

# decode_wait_status <raw wait status> -> "exit N" | "signal N SIGNAME"
# bash reports a signal-killed child as 128+N, so 137 => signal 9 SIGKILL.
# The status is capped at 255, so a plain "exit 255" is indistinguishable from
# signal 127; 129..165 (signals 1..37) is decoded as a signal, the rest as an
# exit code -- which is what every real death (0, 1, 2, 137, 143) falls into.
decode_wait_status() {
    local rc="${1:-0}" signo signame
    case "$rc" in
        ''|*[!0-9]*) printf 'unknown %s' "${rc:-empty}"; return 0 ;;
    esac
    if [ "$rc" -gt 128 ] && [ "$rc" -le 165 ]; then
        signo=$((rc - 128))
        case "$signo" in
            1)  signame=SIGHUP    ;;
            2)  signame=SIGINT    ;;
            3)  signame=SIGQUIT   ;;
            6)  signame=SIGABRT   ;;
            9)  signame=SIGKILL   ;;
            11) signame=SIGSEGV   ;;
            13) signame=SIGPIPE   ;;
            14) signame=SIGALRM   ;;
            15) signame=SIGTERM   ;;
            17) signame=SIGCHLD   ;;
            18) signame=SIGCONT   ;;
            19) signame=SIGSTOP   ;;
            *)  signame="SIG$signo" ;;
        esac
        printf 'signal %s %s' "$signo" "$signame"
    else
        printf 'exit %s' "$rc"
    fi
}

# Make sure the receipt exists and stays private.  "umask 077" + "chmod 600"
# so the witness cannot be read by whoever is allowed to kill the backend.
receipt_init() {
    mkdir -p "$SCRIPT_DIR/logs" 2>/dev/null || true
    ( umask 077; : >> "$DEATH_LOG" ) 2>/dev/null || true
    chmod 600 "$DEATH_LOG" 2>/dev/null || true
}

# Append one already-formatted record line (never truncate, never rewrite).
receipt_write() {
    receipt_init
    printf '%s\n' "$*" >> "$DEATH_LOG"
}

# Append the tail of the current startup log, one truncated line per record.
receipt_write_log_tail() {
    [ -f "$BACKEND_LOG" ] || return 0
    receipt_init
    tail -n "$RECEIPT_TAIL" "$BACKEND_LOG" 2>/dev/null \
        | while IFS= read -r _line; do
              printf 'tail|%s\n' "${_line:0:RECEIPT_LINE_MAX}"
          done >> "$DEATH_LOG"
    return 0
}

# Rotate the startup log before every launch.  tee used to truncate the log on
# start, destroying the previous run's evidence, so a non-empty log is moved
# aside first and the newest RECEIPT_KEEP rotated files are kept.
# $BACKEND_LOG itself keeps its exact name (other tools read that path).
rotate_backend_log() {
    [ -s "$BACKEND_LOG" ] || return 0
    local stamp dest old n
    stamp="$(date -u +%Y%m%dT%H%M%SZ)"
    dest="$SCRIPT_DIR/logs/backend_startup.$stamp.log"
    # Two launches inside the same UTC second must never overwrite each other.
    n=1
    while [ -e "$dest" ]; do
        dest="$SCRIPT_DIR/logs/backend_startup.$stamp.$n.log"
        n=$((n + 1))
    done
    mv "$BACKEND_LOG" "$dest" 2>/dev/null || return 0
    # Keep the well-known path present for readers that tail it.
    : >> "$BACKEND_LOG"
    ls -1t "$SCRIPT_DIR"/logs/backend_startup.*.log 2>/dev/null \
        | tail -n "+$((RECEIPT_KEEP + 1))" \
        | while IFS= read -r old; do rm -f "$old" 2>/dev/null || true; done
    return 0
}

# The launcher's process-group / session ids, for attributing a kill later.
#
# BSD/macOS ps and GNU ps do not agree on keyword spelling, and BSD answers an
# UNKNOWN keyword by printing its whole keyword table on stdout with a zero
# exit status -- which is how a forensic field once came to hold a keyword list
# instead of a command line.  Only `sess` (session id) and `command` (command
# line) are spelled the same way on both, while `sid` and `cmd` are GNU-only.
# So no spelling is trusted blindly: every value is probed and validated.
PS_MAX_ID=4194304        # above Linux's pid_max; a larger number is a pointer
PS_KEYWORD_TABLE=""      # this platform's `ps` keyword dump (empty on GNU ps)
PS_KEYWORD_TABLE_READ=0

# Must be called directly (never inside "$( )"), so the cache survives the call.
ps_probe_keyword_table() {
    if [ "$PS_KEYWORD_TABLE_READ" = "1" ]; then
        return 0
    fi
    PS_KEYWORD_TABLE_READ=1
    # A deliberately bogus keyword: GNU ps fails and prints nothing, BSD answers
    # with its keyword table -- that difference is the probe.
    PS_KEYWORD_TABLE="$(ps -o tm_ps_probe_= -p "$$" 2>/dev/null | tr -d '\n' || true)"
    return 0
}

# ps_id <pid> <keyword>... -> a pid-like number from the first keyword that
# answers one; non-zero and no output when none does.
ps_id() {
    local pid="$1" kw val
    shift
    for kw in "$@"; do
        val="$(ps -o "$kw=" -p "$pid" 2>/dev/null | tr -d ' \n' || true)"
        case "$val" in
            ''|*[!0-9]*) continue ;;
        esac
        if [ "$val" -gt 0 ] && [ "$val" -le "$PS_MAX_ID" ]; then
            printf '%s' "$val"
            return 0
        fi
    done
    return 1
}

# ps_line <pid> <keyword>... -> the normalised line from the first keyword that
# answers a real value; a leaked keyword dump is rejected, never recorded.
ps_line() {
    local pid="$1" kw line
    shift
    for kw in "$@"; do
        line="$(ps -o "$kw=" -p "$pid" 2>/dev/null \
                | tr -s ' ' ' ' | sed 's/^ //;s/ $//' || true)"
        if [ -z "$line" ]; then
            continue
        fi
        if [ -n "$PS_KEYWORD_TABLE" ] && [ "$line" = "$PS_KEYWORD_TABLE" ]; then
            continue
        fi
        printf '%s' "$line"
        return 0
    done
    return 1
}

launcher_pgid() {
    ps_probe_keyword_table
    ps_id "$$" pgid || printf 'unknown'
}

launcher_sid() {
    ps_probe_keyword_table
    ps_id "$$" sess sid || printf 'unknown'
}

# Once per launch: who launched whom, so a death can be attributed to a process
# group instead of a bare number.
record_topology() {
    [ -n "${BACKEND_PID:-}" ] || return 0
    local ts role pid row
    ts="$(receipt_ts)"
    receipt_init
    ps_probe_keyword_table
    for role in launcher backend; do
        if [ "$role" = "launcher" ]; then pid="$$"; else pid="$BACKEND_PID"; fi
        # Every field goes through ps_id/ps_line: a platform that lacks a
        # spelling yields "unknown" instead of a keyword dump.
        pid="$(ps_id "$pid" pid)" || continue   # the pid anchors the row
        row="pid=$pid"
        row="$row ppid=$(ps_id "$pid" ppid || printf 'unknown')"
        row="$row pgid=$(ps_id "$pid" pgid || printf 'unknown')"
        row="$row sid=$(ps_id "$pid" sess sid || printf 'unknown')"
        row="$row cmd=$(ps_line "$pid" command cmd || printf 'unknown')"
        printf 'topology|ts=%s|role=%s|%s\n' "$ts" "$role" "$row" >> "$DEATH_LOG"
    done
    return 0
}

# Record the backend's death.  Idempotent: the first caller wins, so the
# INT/TERM and EXIT paths can never overwrite a status recorded earlier.
record_backend_exit() {
    [ "${BACKEND_EXIT_RECORDED:-0}" = "1" ] && return 0
    BACKEND_EXIT_RECORDED=1
    local status="${1:-0}" cause
    cause="$(decode_wait_status "$status")"
    receipt_write "backend_exit|ts=$(receipt_ts)|pid=${BACKEND_PID:-unknown}|status=$status|cause=$cause|launcher=$$|pgid=$(launcher_pgid)|sid=$(launcher_sid)|cwd=$PWD" || true
    receipt_write_log_tail || true
    return 0
}

# EXIT trap: covers the paths that do not record explicitly (dev mode,
# --doctor, early exits).  The launcher exits with the backend's raw wait
# status on those paths, so the trap status *is* the backend's status.
record_launcher_exit() {
    if [ -n "${BACKEND_PID:-}" ] && [ "${BACKEND_EXIT_RECORDED:-0}" != "1" ]; then
        record_backend_exit "${1:-0}"
    fi
    return 0
}

# Sourced?  Then only define: `source ./start_thoughtmachine.sh` gets the
# receipt functions and returns, while an executed file always launches.  This
# is a check on how we were invoked, not a flag -- no environment variable can
# make the launcher silently not launch.
if [ "${BASH_SOURCE[0]}" != "$0" ]; then
    return 0
fi

cleanup() {
    if [ -n "${VITE_PID:-}" ]; then
        kill "$VITE_PID" 2>/dev/null || true
        wait "$VITE_PID" 2>/dev/null || true
    fi
    if [ -n "${BACKEND_PID:-}" ]; then
        kill "$BACKEND_PID" 2>/dev/null || true
        # Capture the real status of the backend we just asked to stop: the
        # receipt must say "signal 15 SIGTERM", not the launcher's exit code.
        wait "$BACKEND_PID" 2>/dev/null
        record_backend_exit "$?"
    fi
}
trap 'cleanup; exit 130' INT TERM
trap 'record_launcher_exit $?' EXIT

# Poll GET http://127.0.0.1:<TM_BACKEND_PORT>/api/health for up to 30 s (30 x 1 s).
# Returns 0 when the backend answers 200; 1 on timeout or early exit.
# Fallback: when /api/health returns 404 (route not registered in this build),
# probe /api/health/containers (the real readiness endpoint) instead.
wait_for_backend() {
    # $1 = backend PID; $2 = backend port to probe.
    python3 - "$1" "$2" <<'PY'
import os
import sys
import time
import urllib.error
import urllib.request

pid = sys.argv[1]
port = sys.argv[2]
have_proc = os.path.isdir("/proc")
deadline = time.time() + 30
while time.time() < deadline:
    if have_proc and not os.path.isdir("/proc/%s" % pid):
        break
    try:
        with urllib.request.urlopen("http://127.0.0.1:%s/api/health" % port, timeout=2) as resp:
            if resp.status == 200:
                sys.exit(0)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            try:
                with urllib.request.urlopen("http://127.0.0.1:%s/api/health/containers" % port, timeout=2) as resp2:
                    if resp2.status == 200:
                        sys.exit(0)
            except Exception:
                pass
    except Exception:
        pass
    time.sleep(1)
sys.exit(1)
PY
    return $?
}

# Start the backend in the background with stdout+stderr mirrored to the
# console and logs/backend_startup.log, then wait for it to become healthy.
# Exits 1 (with the log tail) on failure.
start_backend() {
    # $1 = backend command line (kept word-split on purpose)
    mkdir -p "$SCRIPT_DIR/logs"
    echo "  Starting backend; console output mirrored to logs/backend_startup.log ..."
    # Move the previous run's log aside first; nothing may truncate it.
    rotate_backend_log
    # shellcheck disable=SC2086
    # The subshell execs the backend, so $! is the backend's own PID (tee's
    # PID is not captured).  tee -a, never tee: the log is rotated above, so
    # appending is safe and a second writer can never truncate the evidence.
    ( exec $1 ) > >(tee -a "$BACKEND_LOG") 2>&1 &
    BACKEND_PID=$!
    echo "  Backend PID: $BACKEND_PID"
    record_topology
    if ! wait_for_backend "$BACKEND_PID" "$TM_BACKEND_PORT"; then
        kill "$BACKEND_PID" 2>/dev/null || true
        wait "$BACKEND_PID" 2>/dev/null
        _backend_rc=$?
        record_backend_exit "$_backend_rc"
        echo ""
        echo "Backend failed to start. See logs/backend_startup.log. Last lines:"
        tail -50 "$BACKEND_LOG" 2>/dev/null | sed 's/^/  /'
        exit 1
    fi
    echo "  Backend is healthy (/api/health)."
}

echo "============================================"
echo "  ThoughtMachine - preflight check"
echo "============================================"
echo ""

# ------------------------------------------- required tools (before all checks)
echo "Required tools ..."
TOOLS_OUT="$(doctor --check-tools 2>&1)"
TOOLS_RC=$?
if [ "$TOOLS_RC" -ne 0 ]; then
    if [ "$(uname -s)" = "Darwin" ]; then
        echo "      macOS detected - skipping Linux-only tool requirements."
    else
        echo "      FAILED: required tools are missing:"
        printf '%s' "$TOOLS_OUT" | python3 -c 'import json, sys
d = json.load(sys.stdin)
for name in d.get("critical_missing", []):
    print("    - %s: %s" % (name, d["tools"][name].get("hint", "")))' 2>/dev/null | sed 's/^/      /'
        echo "      Install the missing tools, then re-run this script."
        exit 1
    fi
fi
DOCKER_PRESENT="$(printf '%s' "$TOOLS_OUT" | json_get docker_present)"
if [ "$DOCKER_PRESENT" = "False" ]; then
    echo "      NOTE: docker not found - continuing without Docker (degraded mode)."
    echo "      Install it with:  $(printf '%s' "$TOOLS_OUT" | json_get docker_hint)"
fi
echo "      ok."

# system health table (informational; failures do not block startup)
python3 -m thoughtmachine.doctor || true
echo ""

# --------------------------------------------------------- [1/8] venv (critical)
echo "[1/8] Python virtual environment ..."
VENV_OUT="$(doctor --ensure-venv 2>&1)"
VENV_RC=$?
if [ "$VENV_RC" -ne 0 ]; then
    echo "      FAILED: virtual environment (.venv) could not be set up."
    printf '%s\n' "$VENV_OUT" | sed 's/^/      /'
    echo "      Run ./install.sh first"
    exit 1
fi
VENV_BROKEN="$(printf '%s' "$VENV_OUT" | json_get broken_reason)"
if [ -n "$VENV_BROKEN" ]; then
    echo "Venv is broken. Recreating automatically..."
fi
echo "      ok."

# ------------------------------------------------------------ [2/8] Docker access
echo "[2/8] Docker ..."
DOCKER_OUT="$(doctor --check-docker 2>&1)"
DOCKER_RC=$?
if [ "$DOCKER_RC" -ne 0 ]; then
    DOCKER_REASON="$(printf '%s' "$DOCKER_OUT" | json_get reason)"
    DOCKER_DETAIL="$(printf '%s' "$DOCKER_OUT" | json_get detail)"
    case "$DOCKER_REASON" in
        permission_denied)
            if $CHECK_ONLY; then
                echo "      WARNING: Docker permission problem (reason: permission_denied) - continuing in --check-only mode."
                [ -n "$DOCKER_DETAIL" ] && printf '%s\n' "$DOCKER_DETAIL" | sed 's/^/      /'
            elif [ "${TM_REEXEC:-}" = "1" ]; then
                if $DOCTOR_MODE; then
                    echo "      WARNING: Docker permission problem persists even inside the 'docker' group (continuing in --doctor mode)."
                else
                    echo "      FAILED: Docker permission problem persists even inside the 'docker' group."
                    echo "      Re-login or run: newgrp docker"
                    exit 1
                fi
            elif ! command -v sg >/dev/null 2>&1; then
                echo "      FAILED: 'sg' command not found - cannot re-run inside the docker group."
                echo "      Re-login or run: newgrp docker"
                exit 1
            else
                echo "      Re-running inside the 'docker' group ..."
                export TM_REEXEC=1
                exec sg docker -c "cd '$SCRIPT_DIR' && '$SCRIPT_DIR/$(basename "$0")' $*"
            fi
            ;;
        daemon_down|lib_missing)
            if $CHECK_ONLY; then
                echo "      WARNING: Docker is not usable (reason: $DOCKER_REASON) - continuing in --check-only mode."
                [ -n "$DOCKER_DETAIL" ] && printf '%s\n' "$DOCKER_DETAIL" | sed 's/^/      /'
            elif $DOCTOR_MODE; then
                echo "      WARNING: Docker is not usable (reason: $DOCKER_REASON) - continuing in --doctor mode."
                [ -n "$DOCKER_DETAIL" ] && printf '%s\n' "$DOCKER_DETAIL" | sed 's/^/      /'
            elif [ "$DOCKER_REQUIRED" -eq 1 ]; then
                echo "      FAILED: Docker is not usable (reason: ${DOCKER_REASON:-unknown})."
                [ -n "$DOCKER_DETAIL" ] && echo "      $DOCKER_DETAIL"
                if [ "$DOCKER_REASON" = "daemon_down" ]; then
                    echo "      Start it with:  sudo systemctl enable --now docker"
                fi
                exit 1
            else
                echo "      WARNING: Docker is not usable (reason: ${DOCKER_REASON:-unknown}) - the boot continues degraded without Docker."
                [ -n "$DOCKER_DETAIL" ] && echo "      $DOCKER_DETAIL"
                if [ "$DOCKER_REASON" = "daemon_down" ]; then
                    echo "      Start Docker and re-run to enable container features (sudo systemctl enable --now docker)."
                fi
            fi
            ;;
        *)
            if $CHECK_ONLY; then
                echo "      WARNING: Docker check failed (reason: ${DOCKER_REASON:-unknown}) - continuing in --check-only mode."
                [ -n "$DOCKER_DETAIL" ] && printf '%s\n' "$DOCKER_DETAIL" | sed 's/^/      /'
            elif $DOCTOR_MODE; then
                echo "      WARNING: Docker check failed (reason: ${DOCKER_REASON:-unknown}) - continuing in --doctor mode."
                [ -n "$DOCKER_DETAIL" ] && printf '%s\n' "$DOCKER_DETAIL" | sed 's/^/      /'
            elif [ "$DOCKER_REQUIRED" -eq 1 ]; then
                echo "      FAILED: Docker is not usable (reason: ${DOCKER_REASON:-unknown})."
                [ -n "$DOCKER_DETAIL" ] && echo "      $DOCKER_DETAIL"
                exit 1
            else
                echo "      WARNING: Docker is not usable (reason: ${DOCKER_REASON:-unknown}) - the boot continues degraded without Docker."
                [ -n "$DOCKER_DETAIL" ] && echo "      $DOCKER_DETAIL"
            fi
            ;;
    esac
else
    echo "      ok."
fi

# ---------------------------------------------- [3/8] Stale containers cleanup
echo "[3/8] Stale ThoughtMachine containers ..."
STALE_OUT="$(doctor --check-stale-containers 2>&1)"
STALE_RC=$?
STALE_COUNT="$(printf '%s' "$STALE_OUT" | json_get count)"
if [ "$STALE_RC" -eq 0 ]; then
    echo "      ok (no stale containers)."
elif [ -z "$STALE_COUNT" ]; then
    echo "      (stale-container check skipped)"
else
    STALE_DETAIL="$(printf '%s' "$STALE_OUT" | json_get detail)"
    echo "      found ${STALE_COUNT} stale container(s)."
    [ -n "$STALE_DETAIL" ] && printf '%s\n' "$STALE_DETAIL" | sed 's/^/      /'
    if $CHECK_ONLY; then
        echo "      (--check-only: stale containers reported, not removed)"
    else
        CLEAN_OUT="$(doctor --clean-stale-containers 2>&1)" || true
        CLEAN_DETAIL="$(printf '%s' "$CLEAN_OUT" | json_get detail)"
        if [ -n "$CLEAN_DETAIL" ]; then
            echo "      $CLEAN_DETAIL."
        else
            echo "      (cleanup output unavailable - ignoring)"
        fi
    fi
fi
echo ""

# ---------------------------------------------- [4/8] Ports (backend API) / (Vite frontend)
# Prod binds one port only (the backend serves the built frontend from
# web_ui/frontend/dist), so TM_FRONTEND_PORT is probed in dev mode only.
if $DEV_MODE; then
    PROBE_PORTS="$TM_BACKEND_PORT $TM_FRONTEND_PORT"
    echo "[4/8] Ports $TM_BACKEND_PORT (backend) and $TM_FRONTEND_PORT (frontend) ..."
else
    PROBE_PORTS="$TM_BACKEND_PORT"
    echo "[4/8] Port $TM_BACKEND_PORT (backend) ..."
fi
PORT_WARNED=false
for port in $PROBE_PORTS; do
    PORT_OUT="$(doctor --check-port "$port" 2>&1)"
    PORT_RC=$?
    if [ "$PORT_RC" -ne 0 ]; then
        PORT_STATE="$(printf '%s' "$PORT_OUT" | json_get state)"
        PORT_REASON="$(printf '%s' "$PORT_OUT" | json_get reason)"
        PORT_DETAIL="$(printf '%s' "$PORT_OUT" | json_get detail)"
        # The probe reports one state: free / in_use / unknown. Only in_use is
        # a definite conflict; anything else - unknown (the probe could not
        # tell) and an absent state - means the port could not be verified, and
        # must not be reported as another process holding it. Older doctor
        # shims emit only reason, so fall back to it.
        case "${PORT_STATE:-$PORT_REASON}" in
            in_use)
                echo "      FAILED: ${PORT_DETAIL:-port $port is in use}."
                echo "      Stop the other process, then re-run this script."
                exit 1
                ;;
            *)
                echo "      WARNING: could not verify that port $port is free (reason: ${PORT_REASON:-unknown})."
                [ -n "$PORT_DETAIL" ] && echo "      $PORT_DETAIL"
                echo "      Continuing; the port may still be unusable."
                PORT_WARNED=true
                ;;
        esac
    fi
done
if $PORT_WARNED; then
    echo "      ok (unverified ports above)."
else
    echo "      ok."
fi

# -------------------------------------------------------------- [5/8] Node.js
echo "[5/8] Node.js >= 18 ..."
NODE_OUT="$(doctor --check-node 2>&1)"
NODE_RC=$?
if [ "$NODE_RC" -ne 0 ]; then
    NODE_REASON="$(printf '%s' "$NODE_OUT" | json_get reason)"
    NODE_DETAIL="$(printf '%s' "$NODE_OUT" | json_get detail)"
    echo "      FAILED: Node.js >= 18 is required but not available (reason: ${NODE_REASON:-unknown})."
    [ -n "$NODE_DETAIL" ] && echo "      $NODE_DETAIL"
    echo "      Install Node.js 18+ (e.g. https://nodejs.org)"
    exit 1
fi
echo "      ok."

# ------------------------------------------------ [6/8] ~/.thoughtmachine writable
echo "[6/8] ~/.thoughtmachine writable ..."
# Ensure the vault exists with factory defaults BEFORE we check writability,
# so a fresh machine (no ~/.thoughtmachine) can start. Idempotent; the
# read-only doctor check below then verifies the vault as a post-condition.
BOOTSTRAP_OUT="$(PYTHONPATH="$SCRIPT_DIR${PYTHONPATH:+:$PYTHONPATH}" python3 -m thoughtmachine.bootstrap 2>&1)"
BOOTSTRAP_RC=$?
if [ "$BOOTSTRAP_RC" -ne 0 ]; then
    echo "      WARNING: vault bootstrap failed; continuing to the read-only vault check below."
    printf '%s\n' "$BOOTSTRAP_OUT" | sed 's/^/      /'
fi
TM_OUT="$(doctor --check-dotthoughtmachine 2>&1)"
TM_RC=$?
if [ "$TM_RC" -ne 0 ]; then
    if sudo -n true 2>/dev/null; then
        sudo chown -R "$USER" ~/.thoughtmachine 2>/dev/null || true
        TM_OUT="$(doctor --check-dotthoughtmachine 2>&1)"
        TM_RC=$?
    fi
fi
if [ "$TM_RC" -ne 0 ]; then
    echo "Vault not writable. Fix with: sudo chown -R $USER ~/.thoughtmachine"
    exit 1
fi
echo "      ok."

# ------------------------------------------------------------------ [7/8] Locale
echo "[7/8] Locale ..."
export LANG=C.UTF-8
echo "      LANG set to C.UTF-8 (avoids locale-related errors)."

# ------------------------------------------------------------ [8/8] Ready message
echo "[8/8] All checks passed."
echo ""

if $CHECK_ONLY; then
    echo "  (--check-only: preflight done, nothing was started)"
    exit 0
fi

# ------------------------------------------------------------------- launch
if $DOCTOR_MODE; then
    echo "============================================"
    echo "  ThoughtMachine - doctor mode"
    echo "============================================"
    echo ""
    start_backend ".venv/bin/python -m web_ui.backend.server --port $TM_BACKEND_PORT"
    echo ""
    echo "BACKEND-HEALTHY"
    echo "  (--doctor: backend verified healthy; press Ctrl-C to stop)"
    wait "$BACKEND_PID"
    BACKEND_RC=$?
    echo "  Backend exited (rc=$BACKEND_RC)."
    exit "$BACKEND_RC"
fi

if ! $DEV_MODE; then
    FRONTEND_DIR="$SCRIPT_DIR/web_ui/frontend"
    # dist/ is inspected by scripts/frontend_build_gate.py, not here.
    VITE_BIN="$FRONTEND_DIR/node_modules/.bin/vite"
    # Stale-bundle gate: rebuild only when the frontend sources changed (a
    # change of BUILD TOOLING is tracked by bumping SCHEMA in the gate script,
    # not by the hash), when dist/ is missing/empty, or when forced.  See
    # scripts/frontend_build_gate.py for the exact input set and stamp format.
    GATE="$SCRIPT_DIR/scripts/frontend_build_gate.py"
    if [ -x "$VITE_BIN" ]; then BUILD_CMD="vite build"; else BUILD_CMD="npm run build"; fi
    FORCE_ARG=""
    if $FORCE_FRONTEND_BUILD || [ -n "${TM_FORCE_FRONTEND_BUILD:-}" ]; then
        FORCE_ARG="--force"
    fi
    NEED_BUILD=true
    # TM_SKIP_FRONTEND_BUILD=1 -> never build; only an existing dist/ is served
    # (same contract as start_thoughtmachine.bat).  A missing bundle is a hard
    # error, not a silent 404 later on.
    if [ "${TM_SKIP_FRONTEND_BUILD:-}" = "1" ]; then
        if [ ! -f "$FRONTEND_DIR/dist/index.html" ]; then
            echo ""
            echo "  FAILED: TM_SKIP_FRONTEND_BUILD=1 skips the frontend build, but"
            echo "          $FRONTEND_DIR/dist/index.html is missing."
            echo "  Fix one of these:"
            echo "    1. unset TM_SKIP_FRONTEND_BUILD and restart this launcher, or"
            echo "    2. build the bundle once:"
            echo "       cd \"$FRONTEND_DIR\" && npm run build"
            exit 1
        fi
        echo "  TM_SKIP_FRONTEND_BUILD=1 - skipping the frontend build."
        NEED_BUILD=false
    elif [ -f "$GATE" ] && command -v python3 >/dev/null 2>&1; then
        GATE_LINE="$(python3 "$GATE" check --frontend-dir "$FRONTEND_DIR" --build-cmd "$BUILD_CMD" $FORCE_ARG)"
        GATE_HASH="$(printf '%s\n' "$GATE_LINE" | sed -n 's/.*hash=\([^ ]*\).*/\1/p')"
        case "$GATE_LINE" in
            *DECISION=skip*)
                echo "  frontend up to date (hash ${GATE_HASH:-unknown}), skipping build."
                NEED_BUILD=false ;;
            *DECISION=build*)
                NEED_BUILD=true ;;
            *)
                echo "  WARNING: frontend build gate produced no decision - building to be safe."
                NEED_BUILD=true ;;
        esac
    else
        echo "  WARNING: frontend build gate unavailable - cannot tell whether dist/ is stale."
    fi
    if $NEED_BUILD; then
        echo "============================================"
        echo "  ThoughtMachine - frontend build"
        echo "  Building the production frontend bundle ..."
        echo "============================================"
        echo ""
        if [ -x "$VITE_BIN" ]; then
            (cd "$FRONTEND_DIR" && "$VITE_BIN" build) || {
                echo ""; echo "  FAILED: production build failed."; exit 1; }
        else
            (cd "$FRONTEND_DIR" && npm run build) || {
                echo ""; echo "  FAILED: production build failed."; exit 1; }
        fi
        if [ -f "$GATE" ]; then
            python3 "$GATE" stamp --frontend-dir "$FRONTEND_DIR" --build-cmd "$BUILD_CMD" >/dev/null || \
                echo "  WARNING: could not write the frontend build stamp; the next run will rebuild."
        fi
        echo ""
    fi
    echo "============================================"
    echo "  ThoughtMachine - production mode (default)"
    echo "  MODE:      production (single process, no vite dev server)"
    echo "  Open:      http://127.0.0.1:$TM_BACKEND_PORT"
    echo "  (backend serves the built frontend from web_ui/frontend/dist)"
    echo "============================================"
    echo ""
    export TM_NPM_CMD="$(command -v npm 2>/dev/null || true)"
    start_backend ".venv/bin/python scripts/tm_witness.py --ledger logs/witness/ledger.jsonl -- .venv/bin/python -m web_ui.backend.server --serve-frontend --port $TM_BACKEND_PORT"
    echo ""
    echo "  Backend is running (PID $BACKEND_PID); serving the frontend on http://127.0.0.1:$TM_BACKEND_PORT."
    echo "  Stop it with Ctrl-C."
    wait "$BACKEND_PID"
    BACKEND_RC=$?
    # Record the death before exiting; the launcher must not leave silently.
    record_backend_exit "$BACKEND_RC"
    exit "$BACKEND_RC"
fi

echo "============================================"
echo "  ThoughtMachine - development mode (--dev)"
echo "  MODE:      development (vite dev server, HMR, slow -- for editing code only)"
echo "  Backend:   http://127.0.0.1:$TM_BACKEND_PORT"
echo "  Frontend:  http://127.0.0.1:$TM_FRONTEND_PORT  <-- open this"
echo "============================================"
echo ""

start_backend ".venv/bin/python -m web_ui.backend.server --port $TM_BACKEND_PORT"

FRONTEND_DIR="$SCRIPT_DIR/web_ui/frontend"
VITE_BIN="$FRONTEND_DIR/node_modules/.bin/vite"

# vite.config.js reads VITE_PORT (dev-server bind port) and VITE_BACKEND_PORT
# (API/WS proxy target); export both so the dev server follows TM_*_PORT.
export VITE_PORT="$TM_FRONTEND_PORT"
export VITE_BACKEND_PORT="$TM_BACKEND_PORT"

if [ -x "$VITE_BIN" ]; then
    echo "  Starting vite ($VITE_BIN --host 127.0.0.1, port $TM_FRONTEND_PORT) ..."
    (cd "$FRONTEND_DIR" && "$VITE_BIN" --host 127.0.0.1) &
    VITE_PID=$!
else
    echo "  vite binary not found - using 'npm run dev' ..."
    (cd "$FRONTEND_DIR" && npm run dev) &
    VITE_PID=$!
fi

# Wait briefly (max ~10s) until the frontend answers on its port.
FRONTEND_DIED=0
for i in 1 2 3 4 5 6 7 8 9 10; do
    if ! kill -0 "$VITE_PID" 2>/dev/null; then
        if [ "$FRONTEND_REQUIRED" = "1" ]; then
            echo "  FAILED: the frontend dev server exited during startup."
            cleanup
            exit 1
        fi
        echo ""
        echo "  WARNING: the frontend dev server exited during startup."
        echo "    The web UI at http://127.0.0.1:$TM_FRONTEND_PORT will NOT be available."
        echo "    The backend API/WebSocket server is unaffected: http://127.0.0.1:$TM_BACKEND_PORT"
        echo "    To fix, re-run ./install.sh to install the frontend dependencies."
        echo "    To restore strict behaviour (fail the boot instead): TM_REQUIRE_FRONTEND=1 ./start_thoughtmachine.sh"
        echo ""
        VITE_PID=""
        FRONTEND_DIED=1
        break
    fi
    if (command -v ss >/dev/null 2>&1 && ss -tln 2>/dev/null | grep -q ":$TM_FRONTEND_PORT ") || \
       (command -v lsof >/dev/null 2>&1 && lsof -iTCP:"$TM_FRONTEND_PORT" -sTCP:LISTEN >/dev/null 2>&1); then
        break
    fi
    sleep 1
done

echo ""
if [ "$FRONTEND_DIED" = "1" ]; then
    echo "  Backend is running (PID $BACKEND_PID) at http://127.0.0.1:$TM_BACKEND_PORT; the frontend dev server is NOT running."
    echo "  Stop it with Ctrl-C."
else
    echo "  Backend is running (PID $BACKEND_PID) with the frontend dev server on http://127.0.0.1:$TM_FRONTEND_PORT."
    echo "  Stop it with Ctrl-C; the frontend dev server is stopped automatically."
fi
echo ""
wait "$BACKEND_PID"
BACKEND_RC=$?

echo "  Backend exited (rc=$BACKEND_RC) - stopping the frontend dev server ..."
cleanup

exit "$BACKEND_RC"
