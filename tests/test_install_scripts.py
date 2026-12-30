"""Regression tests for scripts/doctor_checks.py (start-script helpers).

All tests mock subprocess execution (_run); no real docker daemon, `ss`,
or pip is required. scripts/ has no __init__.py, so it is a namespace
package importable from the repo root.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import scripts.doctor_checks as doctor_checks


def test_start_script_doctor_detects_missing_docker_group(monkeypatch):
    def fake_run(cmd, timeout=60):
        assert cmd == ["docker", "info"]
        return subprocess.CompletedProcess(
            cmd,
            1,
            "",
            "Got permission denied while trying to connect to the "
            "Docker daemon socket at unix:///var/run/docker.sock: "
            "Get http://%2Fvar%2Frun%2Fdocker.sock/v1.45/info: "
            "dial unix /var/run/docker.sock: connect: permission denied",
        )

    monkeypatch.setattr(doctor_checks, "_run", fake_run)

    result = doctor_checks.check_docker_daemon()

    assert result["ok"] is False
    assert result["reason"] == "permission_denied"
    assert "permission denied" in result["detail"]


def test_start_script_doctor_detects_busy_port(monkeypatch):
    calls = []

    def fake_run(cmd, timeout=60):
        calls.append(cmd)
        if cmd == ["ss", "-ltn"]:
            stdout = (
                "State   Recv-Q  Send-Q  Local Address:Port  Peer Address:Port\n"
                "LISTEN  0       128     0.0.0.0:8000         0.0.0.0:*\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout, "")
        if cmd == ["ss", "-ltnp"]:
            stdout = (
                "State   Recv-Q  Send-Q  Local Address:Port  Peer Address:Port  Process\n"
                'LISTEN  0       128     0.0.0.0:8000         0.0.0.0:*          '
                'users:(("uvicorn",pid=1234,fd=3))\n'
            )
            return subprocess.CompletedProcess(cmd, 0, stdout, "")
        raise AssertionError(f"unexpected cmd: {cmd}")

    monkeypatch.setattr(doctor_checks, "_run", fake_run)

    result = doctor_checks.check_port_free(8000)

    assert result["ok"] is False
    assert result["reason"] == "in_use"
    assert "8000" in result["detail"]
    assert calls == [["ss", "-ltn"], ["ss", "-ltnp"]]


def test_installer_script_is_idempotent(exec_tmp, monkeypatch):
    venv = exec_tmp / ".venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").write_text("#!/bin/sh\n")
    # Fixture divergence: doctor_checks now classifies a venv as BROKEN when
    # bin/python is not executable or pyvenv.cfg is missing (un-gated
    # predicates), so the fake venv gets +x and a pyvenv.cfg to stay
    # structurally healthy and exercise the 'updated' path as before.
    (venv / "bin" / "python").chmod(0o755)
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n")
    (venv / "bin" / "pip").write_text("#!/bin/sh\n")
    requirements = exec_tmp / "requirements.txt"
    requirements.write_text("fastapi>=0.100\n")

    calls = []

    def fake_run(cmd, timeout=60):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(doctor_checks, "_run", fake_run)

    first = doctor_checks.ensure_venv(str(venv), str(requirements))
    assert first["ok"] is True
    assert first["changed"] is True

    second = doctor_checks.ensure_venv(str(venv), str(requirements))
    assert second["ok"] is True
    assert second["changed"] is False
    assert "up to date" in second["detail"]

    pip_installs = [c for c in calls if c[0].endswith("pip") and c[1] == "install"]
    assert len(pip_installs) == 1


# ---------------------------------------------------------------------------
# start_thoughtmachine.sh integration tests (shim-based)
#
# A fake `python3` is prepended to PATH so every `python3` invocation from the
# shell script (doctor_checks.py calls, `python3 -m thoughtmachine.doctor`,
# json_get's `-c` snippet) is answered by the shim without touching the real
# interpreter/daemon. The shim's shebang is the REAL test-runner interpreter
# (absolute path), so there is no PATH recursion.
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[1]
EXEC_TMP = REPO_ROOT / ".tmp-test"


@pytest.fixture()
def exec_tmp():
    """Repo-local scratch dir (REPO_ROOT/.tmp-test).

    /tmp (and TMPDIR) may be mounted noexec on this host, so scripts and
    shims that must be *executed* by the shell cannot live there. A
    repo-local dir sits on an executable filesystem and is git-ignored.
    """
    if EXEC_TMP.exists():
        shutil.rmtree(EXEC_TMP)
    EXEC_TMP.mkdir(parents=True)
    yield EXEC_TMP
    if EXEC_TMP.exists():
        shutil.rmtree(EXEC_TMP)

DOCTOR_SHIM_TEMPLATE = """\
import json
import os
import sys

REASON = "__REASON__"
PORT_REASON = "__PORT_REASON__"


def _emit(payload):
    print(json.dumps(payload))
    sys.exit(0 if payload.get("ok") else 1)


args = sys.argv[1:]

if args and args[0].endswith("doctor_checks.py"):
    flag = args[1]
    if flag == "--check-tools":
        _emit({
            "ok": True,
            "critical_missing": [],
            "tools": {
                "docker": {
                    "present": False,
                    "critical": False,
                    "hint": "apt-get install docker.io",
                }
            },
            "docker_present": False,
            "docker_hint": "apt-get install docker.io",
            "advisory": {"package_manager": {"present": True, "name": "apt-get", "hint": "sudo apt-get install <pkg>"}},
        })
    elif flag == "--ensure-venv":
        _emit({"ok": True, "changed": False, "broken_reason": "", "detail": "up to date"})
    elif flag == "--check-docker":
        _emit({"ok": False, "reason": REASON, "detail": "Cannot connect to the Docker daemon"})
    elif flag == "--check-port":
        port = args[2]
        # Record the probed port so a test can assert WHICH ports the launcher
        # asked about, not merely what it printed.
        with open(os.path.join(os.environ.get("HOME", "."), "port_calls.log"), "a") as fh:
            fh.write("%s\\n" % port)
        if PORT_REASON == "in_use":
            _emit({"ok": False, "reason": "in_use", "detail": "%s is in use by some-process" % port})
        if PORT_REASON:
            _emit({"ok": False, "reason": PORT_REASON, "detail": "cannot verify port %s" % port})
        _emit({"ok": True})
    elif flag == "--check-node":
        _emit({"ok": True, "reason": "", "detail": "", "version": "20.0.0"})
    elif flag == "--check-dotthoughtmachine":
        _emit({"ok": True})
    elif flag == "--check-python":
        _emit({"ok": True, "reason": "", "detail": "python3 3.11.9 meets the >= 3.11 requirement", "version": "3.11.9"})
    elif flag == "--check-stale-containers":
        _emit({"ok": True, "count": 0, "containers": [], "detail": "no stale ThoughtMachine containers"})
    elif flag == "--clean-stale-containers":
        _emit({"ok": True, "changed": False, "removed": [], "failed": [], "detail": "no stale ThoughtMachine containers to remove"})
    sys.exit(1)

if args[:2] == ["-m", "thoughtmachine.doctor"]:
    print("ThoughtMachine system health table")
    print("  Docker daemon    | FAIL")
    sys.exit(0)

if args and args[0] == "-c":
    sys.argv = ["-c"] + args[2:]
    exec(args[1], globals())
    sys.exit(0)

sys.exit(1)
"""


def _make_repo(base):
    """Copy the real start script into an isolated repo dir."""
    repo = base / "repo"
    repo.mkdir()
    shutil.copy(REPO_ROOT / "start_thoughtmachine.sh", repo / "start_thoughtmachine.sh")
    return repo


def _write_shim(base, reason, port_reason=""):
    shim_dir = base / "bin"
    shim_dir.mkdir()
    shim = shim_dir / "python3"
    shim.write_text(
        f"#!{sys.executable}\n"
        + DOCTOR_SHIM_TEMPLATE.replace("__REASON__", reason).replace(
            "__PORT_REASON__", port_reason
        )
    )
    shim.chmod(0o755)
    return shim_dir


def _run_script(repo, base, reason, extra_args=("--check-only",), port_reason="", extra_env=None):
    shim_dir = _write_shim(base, reason, port_reason)
    env = dict(os.environ)
    env["PATH"] = str(shim_dir) + os.pathsep + env.get("PATH", "")
    env["HOME"] = str(base)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(repo / "start_thoughtmachine.sh")] + list(extra_args),
        capture_output=True,
        text=True,
        env=env,
    )


def test_check_only_tolerates_docker_daemon_down(exec_tmp):
    repo = _make_repo(exec_tmp)
    result = _run_script(repo, exec_tmp, "daemon_down")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING: Docker is not usable" in result.stdout
    assert "continuing in --check-only mode" in result.stdout
    assert "(--check-only: preflight done, nothing was started)" in result.stdout


def test_check_only_tolerates_docker_lib_missing(exec_tmp):
    repo = _make_repo(exec_tmp)
    result = _run_script(repo, exec_tmp, "lib_missing")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING: Docker is not usable" in result.stdout
    assert "NOTE: docker not found" in result.stdout


def test_check_only_doctor_table_still_reports_docker_fail(exec_tmp):
    repo = _make_repo(exec_tmp)
    result = _run_script(repo, exec_tmp, "daemon_down")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "FAIL" in result.stdout


def test_normal_mode_boots_degraded_without_docker(exec_tmp):
    # NEW CONTRACT (fix/startup-docker-optional): a default, non-check-only,
    # non-doctor boot WITHOUT Docker now DEGRADES instead of refusing - a
    # WARNING is printed and execution CONTINUES through the remaining preflight
    # steps and into the dev launch (parity with start_windows.py, which warns
    # and still starts the backend + Vite). The old rc==1 + "FAILED" refusal is
    # now only reachable when TM_REQUIRE_DOCKER=1, so it is no longer the
    # default behaviour.
    #
    # NB: the final rc is deliberately NOT asserted. This hermetic repo contains
    # only start_thoughtmachine.sh (no .venv / web_ui), so the dev launch cannot
    # succeed here and rc reflects that, not the Docker contract. The contract
    # under test is "did not refuse and kept going", asserted below.
    # Every Docker failure reason - including the "other" catch-all, the only
    # unhandled value scripts/doctor_checks.py can emit - must degrade the same
    # way (each iteration needs its own fresh scratch base: the helpers mkdir()
    # their subdirs without exist_ok).
    for idx, reason in enumerate(("lib_missing", "daemon_down", "other")):
        sub = exec_tmp / f"reason_{idx}"
        sub.mkdir()
        repo = _make_repo(sub)
        result = _run_script(repo, sub, reason, extra_args=())
        assert "WARNING: Docker is not usable" in result.stdout, (reason, result.stdout)
        assert "FAILED: Docker is not usable" not in result.stdout, reason
        # degradation is not a silent refusal: the next mandatory step still runs
        assert "[3/8]" in result.stdout, reason


def test_script_prepends_system_paths_for_docker_detection():
    source = (REPO_ROOT / "start_thoughtmachine.sh").read_text()
    assert 'export PATH="/usr/bin:$PATH"' in source
    assert 'export PATH="/usr/sbin:$PATH"' in source


# ---------------------------------------------------------------------------
# start_thoughtmachine.sh [4/8] port preflight
#
# These EXECUTE the real script against the fake python3 shim: the shim logs
# every --check-port port it is asked about ("$HOME/port_calls.log") and can
# answer with a chosen reason, so both the weight of a non-zero exit and the
# set of probed ports are observed behaviour, not source text.
# ---------------------------------------------------------------------------


def _probed_ports(base):
    return (base / "port_calls.log").read_text().split()


def test_port_check_is_fatal_when_reason_is_in_use(exec_tmp):
    repo = _make_repo(exec_tmp)
    result = _run_script(repo, exec_tmp, "daemon_down", port_reason="in_use")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "FAILED: 8000 is in use by some-process." in result.stdout
    assert "Stop the other process, then re-run this script." in result.stdout


def test_port_check_warns_and_continues_when_it_cannot_verify(exec_tmp):
    # reason="other" is doctor_checks.py's "neither ss nor lsof" answer: the
    # port is UNKNOWN, so the launcher must not tell the operator it is in use.
    repo = _make_repo(exec_tmp)
    result = _run_script(repo, exec_tmp, "daemon_down", port_reason="other")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING: could not verify that port 8000 is free (reason: other)." in result.stdout
    assert "cannot verify port 8000" in result.stdout
    assert "is in use" not in result.stdout
    assert "FAILED" not in result.stdout
    # it really continued: the next preflight step ran and --check-only finished
    assert "[5/8]" in result.stdout
    assert "(--check-only: preflight done, nothing was started)" in result.stdout


def test_port_check_warns_and_continues_on_an_unknown_reason(exec_tmp):
    repo = _make_repo(exec_tmp)
    result = _run_script(repo, exec_tmp, "daemon_down", port_reason="something_new")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "could not verify that port 8000 is free (reason: something_new)." in result.stdout
    assert "is in use" not in result.stdout
    assert "[5/8]" in result.stdout


def test_prod_mode_probes_only_the_backend_port(exec_tmp):
    # Prod is a single process (backend serves the built frontend), so 5173 is
    # never bound and must not be probed - let alone be fatal.
    repo = _make_repo(exec_tmp)
    result = _run_script(repo, exec_tmp, "daemon_down")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _probed_ports(exec_tmp) == ["8000"]
    assert "[4/8] Port 8000 (backend) ..." in result.stdout


def test_dev_mode_probes_both_ports(exec_tmp):
    repo = _make_repo(exec_tmp)
    result = _run_script(
        repo, exec_tmp, "daemon_down", extra_args=("--dev", "--check-only")
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _probed_ports(exec_tmp) == ["8000", "5173"]


def test_dev_mode_probes_the_configured_frontend_port(exec_tmp):
    repo = _make_repo(exec_tmp)
    result = _run_script(
        repo,
        exec_tmp,
        "daemon_down",
        extra_args=("--dev", "--check-only"),
        extra_env={"TM_FRONTEND_PORT": "5174"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _probed_ports(exec_tmp) == ["8000", "5174"]


# ---------------------------------------------------------------------------
# install.sh integration tests (shim-based, same pattern as above)
#
# install.sh's doctor() calls are answered by the same fake `python3` shim,
# which reports Docker as unusable (lib_missing) so both the CI and the
# normal-machine paths are exercised without a real daemon. A fake `sudo`
# (exit 1) keeps the non-CI abort path deterministic (no passwordless sudo).
# ---------------------------------------------------------------------------


def _make_install_repo(base):
    """Copy the real install.sh (and its doctor helper) into an isolated repo dir."""
    repo = base / "install_repo"
    repo.mkdir()
    shutil.copy(REPO_ROOT / "install.sh", repo / "install.sh")
    scripts_dir = repo / "scripts"
    scripts_dir.mkdir()
    shutil.copy(
        REPO_ROOT / "scripts" / "doctor_checks.py",
        scripts_dir / "doctor_checks.py",
    )
    return repo


def _run_install_script(repo, base, reason, extra_env=None, fake_sudo=False):
    shim_dir = _write_shim(base, reason)
    if fake_sudo:
        sudo = shim_dir / "sudo"
        sudo.write_text("#!/bin/sh\nexit 1\n")
        sudo.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = str(shim_dir) + os.pathsep + env.get("PATH", "")
    env["HOME"] = str(base)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(repo / "install.sh")],
        capture_output=True,
        text=True,
        env=env,
    )


def test_install_ci_mode_skips_docker_checks(exec_tmp):
    repo = _make_install_repo(exec_tmp)
    result = _run_install_script(
        repo, exec_tmp, "lib_missing", extra_env={"CI": "true"}
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "NOTE: CI environment detected — Docker checks skipped." in result.stdout
    assert "[1/5] Python >= 3.11" in result.stdout  # non-Docker steps still run
    assert "[2/5] Docker daemon" not in result.stdout
    assert "sudo apt-get update && sudo apt-get install -y docker.io" not in result.stdout
    assert "Installation aborted" not in result.stdout
    assert "Next step: ./start_thoughtmachine.sh" in result.stdout


def test_install_normal_mode_degrades_without_docker(exec_tmp):
    # NEW CONTRACT (fix/startup-docker-optional): in NORMAL mode (CI unset/empty)
    # WITHOUT Docker, install.sh no longer aborts - it records the Docker step as
    # a DONE_SKIP ("[--]" summary line) and falls through to the remaining steps
    # (rc 0, no "Installation aborted"). The old rc==1 abort path is now only
    # reachable when TM_REQUIRE_DOCKER=1.
    #
    # Pin CI="" rather than unsetting it: GitHub Actions exports CI=true for
    # every step, which would flip install.sh into CI mode (docker checks
    # skipped, rc 0) and make this test pass vacuously there. install.sh's
    # `CI="${CI:-}"; [ -n "$CI" ]` treats the empty string as "not CI", so
    # the normal-machine path is exercised everywhere.
    # Every Docker failure reason - including the "other" catch-all, the only
    # unhandled value scripts/doctor_checks.py can emit - must degrade the same
    # way in normal mode.
    for idx, reason in enumerate(("lib_missing", "daemon_down", "other")):
        sub = exec_tmp / f"reason_{idx}"
        sub.mkdir()
        repo = _make_install_repo(sub)
        result = _run_install_script(
            repo, sub, reason, fake_sudo=True, extra_env={"CI": ""}
        )
        assert result.returncode == 0, (reason, result.stdout + result.stderr)
        assert "NOTE: CI environment detected" not in result.stdout, reason
        assert "Installation aborted" not in result.stdout, reason
        # the Docker step is recorded as skipped, not as a fatal error
        assert "[--]" in result.stdout, reason
        # and the run still reaches the end (degraded, not refused)
        assert "Next step: ./start_thoughtmachine.sh" in result.stdout, reason


def test_install_require_docker_opt_in_still_aborts(exec_tmp):
    # TM_REQUIRE_DOCKER=1 is the strict opt-in: it restores the old fail-fast
    # contract, so a Docker problem still ABORTS the install even in normal mode
    # (CI unset/empty). This is the only path that keeps the pre-branch
    # "FAILED ... Installation aborted" behaviour.
    repo = _make_install_repo(exec_tmp)
    result = _run_install_script(
        repo,
        exec_tmp,
        "lib_missing",
        fake_sudo=True,
        extra_env={"CI": "", "TM_REQUIRE_DOCKER": "1"},
    )
    assert result.returncode != 0, result.stdout + result.stderr
    assert "FAILED" in result.stdout
    assert "Installation aborted" in result.stdout
    # Only the literal "1" opts in: every other value (the default "" plus
    # "0"/"true"/"yes"/"on") keeps Docker optional, so the SAME Docker problem
    # is recorded as a "[--]" skip with rc 0 instead of aborting.
    for idx, value in enumerate(("", "0", "true", "yes", "on")):
        o_base = exec_tmp / f"optin_{idx}"
        o_base.mkdir()
        o_repo = _make_install_repo(o_base)
        r = _run_install_script(
            o_repo,
            o_base,
            "lib_missing",
            fake_sudo=True,
            extra_env={"CI": "", "TM_REQUIRE_DOCKER": value},
        )
        assert r.returncode == 0, (value, r.stdout + r.stderr)
        assert "Installation aborted" not in r.stdout, value
        assert "[--]" in r.stdout, value


# ---------------------------------------------------------------------------
# check_port_free lsof fallback (macOS has no iproute2 / `ss`)
#
# `ss` is Linux-only; when it is absent (e.g. on macOS) the port check must
# fall back to `lsof -nP -iTCP:<port> -sTCP:LISTEN`. These tests mock the
# module-level _run, so nothing shells out.
# ---------------------------------------------------------------------------


def test_check_port_free_lsof_fallback_detects_busy_port(monkeypatch):
    def fake_run(cmd, timeout=60):
        if cmd == ["ss", "-ltn"]:
            raise FileNotFoundError("ss")
        if cmd == ["lsof", "-nP", "-iTCP:8000", "-sTCP:LISTEN"]:
            stdout = (
                "COMMAND  PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME\n"
                "uvicorn 1234 jojo    7u  IPv4  12345      0t0  TCP *:8000 (LISTEN)\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout, "")
        raise AssertionError(f"unexpected cmd: {cmd}")

    monkeypatch.setattr(doctor_checks, "_run", fake_run)

    result = doctor_checks.check_port_free(8000)

    assert result["ok"] is False
    assert result["reason"] == "in_use"
    # procname comes from the FIRST data line (line 0 is the lsof header).
    assert result["detail"] == "8000 is in use by uvicorn"


def test_check_port_free_lsof_fallback_port_free_on_nonzero_rc(monkeypatch):
    def fake_run(cmd, timeout=60):
        if cmd == ["ss", "-ltn"]:
            raise FileNotFoundError("ss")
        if cmd == ["lsof", "-nP", "-iTCP:8000", "-sTCP:LISTEN"]:
            # lsof exits non-zero when no listener matches -> port is free.
            return subprocess.CompletedProcess(cmd, 1, "", "")
        raise AssertionError(f"unexpected cmd: {cmd}")

    monkeypatch.setattr(doctor_checks, "_run", fake_run)

    result = doctor_checks.check_port_free(8000)

    assert result == {"ok": True, "state": "free", "detail": "port 8000 is free"}


def _make_fake_run_no_ss(stdout):
    """Return a fake ``_run``: raise on ``ss``, answer ``lsof`` with ``stdout``.

    A factory (rather than a loop-local closure) binds ``stdout`` per call, so
    no fake closes over a loop variable (flake8-bugbear B023).
    """
    def fake_run(cmd, timeout=60):
        if cmd == ["ss", "-ltn"]:
            raise FileNotFoundError("ss")
        if cmd == ["lsof", "-nP", "-iTCP:8000", "-sTCP:LISTEN"]:
            return subprocess.CompletedProcess(cmd, 0, stdout, "")
        raise AssertionError(f"unexpected cmd: {cmd}")

    return fake_run


def test_check_port_free_lsof_fallback_port_free_when_header_only(monkeypatch):
    # rc 0 with only the header, and header + a trailing blank line, both
    # mean no listener -> free. The blank line must not raise IndexError
    # (regression: the parser used to index lines[1] unconditionally).
    for stdout in (
        "COMMAND  PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME\n",
        "COMMAND  PID USER   FD   TYPE DEVICE SIZE/OFF NODE NAME\n\n",
    ):
        monkeypatch.setattr(doctor_checks, "_run", _make_fake_run_no_ss(stdout))

        result = doctor_checks.check_port_free(8000)

        assert result == {"ok": True, "state": "free", "detail": "port 8000 is free"}


def test_check_port_free_reports_when_neither_ss_nor_lsof(monkeypatch):
    def fake_run(cmd, timeout=60):
        # Both `ss` and `lsof` are missing on this host.
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(doctor_checks, "_run", fake_run)

    result = doctor_checks.check_port_free(8000)

    assert result == {
        "ok": False,
        "state": "unknown",
        "reason": "other",
        "detail": "Neither ss nor lsof is available - cannot verify port 8000",
    }


def test_check_port_free_ss_path_unchanged_when_port_free(monkeypatch):
    calls = []

    def fake_run(cmd, timeout=60):
        calls.append(cmd)
        if cmd == ["ss", "-ltn"]:
            stdout = (
                "State   Recv-Q  Send-Q  Local Address:Port  Peer Address:Port\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout, "")
        raise AssertionError(f"unexpected cmd: {cmd}")

    monkeypatch.setattr(doctor_checks, "_run", fake_run)

    result = doctor_checks.check_port_free(8000)

    assert result == {"ok": True, "state": "free", "detail": "port 8000 is free"}
    # no ss/lsof regression: the ss fast path in use, no lsof probe
    assert calls == [["ss", "-ltn"]]


def test_check_port_free_ss_path_unchanged_when_port_busy(monkeypatch):
    calls = []

    def fake_run(cmd, timeout=60):
        calls.append(cmd)
        if cmd == ["ss", "-ltn"]:
            stdout = (
                "State   Recv-Q  Send-Q  Local Address:Port  Peer Address:Port\n"
                "LISTEN  0       128     0.0.0.0:8000         0.0.0.0:*\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout, "")
        if cmd == ["ss", "-ltnp"]:
            stdout = (
                "State   Recv-Q  Send-Q  Local Address:Port  Peer Address:Port  Process\n"
                'LISTEN  0       128     0.0.0.0:8000         0.0.0.0:*          '
                'users:(("uvicorn",pid=1234,fd=3))\n'
            )
            return subprocess.CompletedProcess(cmd, 0, stdout, "")
        raise AssertionError(f"unexpected cmd: {cmd}")

    monkeypatch.setattr(doctor_checks, "_run", fake_run)

    result = doctor_checks.check_port_free(8000)

    assert result["ok"] is False
    assert result["reason"] == "in_use"
    assert result["detail"] == "8000 is in use by uvicorn"
    assert calls == [["ss", "-ltn"], ["ss", "-ltnp"]]
