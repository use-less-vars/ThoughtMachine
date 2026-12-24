"""Clean-stop contract tests (operator finding W7: Ctrl+C left Vite running).

Two questions, two halves of the answer:

* ``kill_thoughtmachine.bat`` must stop BOTH ports on demand -- the backend
  (8000) and the Vite dev server (5173-5177) -- by the OWNER PID of the
  listening socket, with a tree kill, no matter who started the process.
* ``start_thoughtmachine.bat`` / ``start_windows.py`` must not leave Vite
  behind on Ctrl+C: the dev launcher puts Vite in the SAME console (so Ctrl+C
  reaches it) and runs its cleanup on the normal exit path; the Python
  launcher sweeps the ports it owns after killing its child trees.

Structural assertions read the shipped files (the .bat files are CRLF + pure
ASCII and are read as bytes so the line endings stay visible).
"""

import re
from pathlib import Path

import start_windows as sw

REPO_ROOT = Path(__file__).resolve().parents[1]
KILL_BAT = REPO_ROOT / "kill_thoughtmachine.bat"
KILL_SH = REPO_ROOT / "kill_thoughtmachine.sh"
START_BAT = REPO_ROOT / "start_thoughtmachine.bat"


def _text(path):
    return path.read_bytes().decode("utf-8")


def _code_lines(path):
    """Non-blank, non-REM lines of a batch file (CRLF preserved for split)."""
    out = []
    for line in _text(path).split("\r\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.upper() == "REM" or stripped.upper().startswith("REM "):
            continue
        out.append(stripped)
    return out


# ---------------------------------------------------------------------------
# kill_thoughtmachine.bat: both ports, owner PID, tree kill
# ---------------------------------------------------------------------------


def test_kill_bat_enumerates_the_two_ports_this_launcher_owns():
    text = _text(KILL_BAT)
    assert "5173,5174,5175,5176,5177,8000" in text
    assert "Get-NetTCPConnection" in text
    assert "OwningProcess" in text


def test_kill_bat_kills_the_owner_pid_with_a_tree_kill():
    """The Vite node.exe is a CHILD of the cmd.exe that owns the socket, so the
    owner PID must be taken down with its tree, not on its own."""
    text = _text(KILL_BAT)
    assert re.search(r"taskkill\s+/T\s+/F\s+/PID", text, re.IGNORECASE), text
    assert re.search(r"for %%q in \(!TM_KILL_PIDS:,= !\)", text), text


def test_kill_bat_keeps_a_window_title_fallback():
    """An old-style `start "Vite Dev Server" ... cmd /k` window may hold a Vite
    that has no listening socket yet, so the title kill stays as the fallback."""
    text = _text(KILL_BAT)
    assert "WINDOWTITLE eq Vite Dev Server*" in text
    assert "WINDOWTITLE eq ThoughtMachine Backend*" in text
    for line in _code_lines(KILL_BAT):
        if line.lower().startswith("taskkill"):
            assert ">nul 2>&1" in line, line


def test_kill_bat_enumerates_in_one_powershell_pass():
    """No per-port PowerShell spawn (the old file ran six of them, one per
    port): one enumeration pass, then a bounded loop over the pids it found."""
    text = _text(KILL_BAT)
    assert text.count("powershell -NoProfile") == 1
    assert "for %%p in (5173" not in text
    assert "Killed process using port" not in text


def test_kill_bat_is_pure_ascii_with_crlf_endings():
    raw = KILL_BAT.read_bytes()
    assert all(b < 0x80 for b in raw)
    assert raw.count(b"\n") == raw.count(b"\r\n")


def test_kill_sh_targets_the_same_ports_and_takes_the_children_too():
    """Parity check on the shell twin: same hard-coded port set, and the
    children a bare `kill -9` of the parent would leave behind."""
    text = _text(KILL_SH)
    assert "PORTS=(5173/tcp 5174/tcp 5175/tcp 5176/tcp 5177/tcp 8000/tcp)" in text
    assert "pgrep -P" in text
    assert 'kill -9 "$_pid"' in text


# ---------------------------------------------------------------------------
# start_thoughtmachine.bat: Ctrl+C reaches Vite, cleanup runs
# ---------------------------------------------------------------------------


def test_start_bat_starts_vite_in_the_launcher_console():
    """Ctrl+C is delivered to every process attached to the console. Vite must
    therefore be a background child of THIS console, never its own cmd /k
    window -- that window is exactly what survived Ctrl+C in finding W7."""
    text = _text(START_BAT)
    code = "\n".join(_code_lines(START_BAT))
    assert "cmd /k" not in code
    assert 'start "Vite Dev Server"' not in code
    assert re.search(
        r'start "" /b /d "%FRONTEND_DIR%" cmd /c ""%FRONTEND_DIR%\\node_modules'
        r'\\\.bin\\vite\.cmd" --host 127\.0\.0\.1"',
        text,
    ), text


def test_start_bat_keeps_the_cleanup_after_the_backend_in_both_paths():
    """Prod and dev both capture the backend exit code and then ALWAYS run the
    kill switch, and the launcher returns the BACKEND exit code (the kill
    script's own status must not overwrite it)."""
    lines = _text(START_BAT).split("\r\n")
    launches = [
        i
        for i, line in enumerate(lines)
        if line.strip().startswith('"%TM_PYTHON%" -m web_ui.backend.server')
    ]
    assert len(launches) == 2  # prod (--serve-frontend) and dev
    for i in launches:
        window = lines[i : i + 16]
        assert window[1].strip() == 'set "TM_EXIT=%ERRORLEVEL%"', window
        cleanup = [n for n, line in enumerate(window) if "kill_thoughtmachine.bat" in line]
        assert cleanup, window
        rest = [line.strip() for line in window if line.strip().startswith("exit /b")]
        assert rest == ["exit /b %TM_EXIT%"], window


# ---------------------------------------------------------------------------
# start_windows.py: the shutdown sweep stops both ports
# ---------------------------------------------------------------------------


def test_stop_port_listeners_kills_the_owner_of_both_ports():
    seen_ports = []
    pids = {sw.BACKEND_PORT: 111, sw.FRONTEND_PORT: 222}

    def fake_check(port):
        seen_ports.append(port)
        return (False, pids[port])

    killed = sw.stop_port_listeners(
        sw.ports_to_free(True), check=fake_check, killer=lambda pid: True
    )
    assert seen_ports == [sw.BACKEND_PORT, sw.FRONTEND_PORT]
    assert killed == [111, 222]


def test_stop_port_listeners_is_quiet_when_nothing_listens():
    calls = []
    killed = sw.stop_port_listeners(
        sw.ports_to_free(False),
        check=lambda port: (True, None),
        killer=lambda pid: calls.append(pid) or True,
    )
    assert killed == []
    assert calls == []


def test_stop_port_listeners_reports_only_successful_kills():
    def fake_kill(pid):
        return pid == 111

    killed = sw.stop_port_listeners(
        sw.ports_to_free(True),
        check=lambda port: (False, {8000: 111, 5173: 222}[port]),
        killer=fake_kill,
    )
    assert killed == [111]


class _FakeProc:
    def __init__(self, pid):
        self.pid = pid
        self.terminated = False

    def poll(self):
        return None

    def terminate(self):
        self.terminated = True


def test_terminate_all_sweeps_the_ports_this_run_owns(monkeypatch):
    """Tree kill first, then the port sweep -- so a Vite whose tree kill was
    impractical (detached grandchild, someone else's window) still dies."""
    order = []
    procs = [_FakeProc(111), _FakeProc(222)]
    monkeypatch.setattr(sw, "_processes", procs)
    monkeypatch.setattr(sw, "_active_ports", sw.ports_to_free(True))

    def fake_kill(pid, runner=None):
        order.append(("tree", pid))
        return True

    monkeypatch.setattr(sw, "kill_process_tree", fake_kill)
    monkeypatch.setattr(
        sw,
        "check_port_free",
        lambda port: (False, {8000: 9001, 5173: 9002}[port]),
    )

    sw._terminate_all()
    assert all(p.terminated for p in procs)
    assert order == [
        ("tree", 111),
        ("tree", 222),
        ("tree", 9001),
        ("tree", 9002),
    ]


def test_terminate_all_does_not_touch_foreign_ports_without_a_dev_run(monkeypatch):
    """A production run owns only the backend port; the sweep must not reach
    for 5173 there (an unrelated local server may be listening on it)."""
    checked = []
    monkeypatch.setattr(sw, "_processes", [])
    monkeypatch.setattr(sw, "_active_ports", sw.ports_to_free(False))
    monkeypatch.setattr(
        sw, "check_port_free", lambda port: checked.append(port) or (True, None)
    )
    monkeypatch.setattr(sw, "kill_process_tree", lambda pid, runner=None: True)

    sw._terminate_all()
    assert checked == [sw.BACKEND_PORT]


def test_terminate_stops_the_vite_child_on_sigint(monkeypatch):
    """The Ctrl+C handler must take the Vite child down too."""
    procs = [_FakeProc(4242)]
    killed = []
    monkeypatch.setattr(sw, "_processes", procs)
    monkeypatch.setattr(sw, "_active_ports", sw.ports_to_free(True))
    monkeypatch.setattr(sw.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        sw, "kill_process_tree", lambda pid, runner=None: killed.append(pid) or True
    )
    monkeypatch.setattr(
        sw, "check_port_free", lambda port: (False, {8000: 1, 5173: 2}[port])
    )

    sw._handle_sigint(None, None)
    assert killed == [4242, 1, 2]
    assert procs[0].terminated
