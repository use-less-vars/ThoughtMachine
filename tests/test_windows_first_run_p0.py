"""Windows first-run P0 contract tests.

These lock the P0 fixes for the Windows first run: the launchers must stay
pure ASCII with CRLF endings, must not point the user at ``localhost`` (it
can resolve to ::1 while the servers bind 127.0.0.1), must default to
production, and ``start_windows.py`` must expose the --dev/--prod parser
surface while only freeing the Vite port in dev mode.

Structural assertions read the real files. The pure-ASCII checks for
install_thoughtmachine.bat / kill_thoughtmachine.bat / scripts/smoke_windows.ps1
/ start_windows.py already live in tests/test_windows_installer.py, so they
are not repeated here.
"""

import re
from pathlib import Path

import start_windows as sw

REPO_ROOT = Path(__file__).resolve().parents[1]
START_BAT = REPO_ROOT / "start_thoughtmachine.bat"
START_SH = REPO_ROOT / "start_thoughtmachine.sh"


def _bat_text():
    # decode the raw bytes: Path.read_text() would translate CRLF to LF and
    # hide the line-ending contract we are asserting.
    return START_BAT.read_bytes().decode("utf-8")


def _sh_text():
    return START_SH.read_bytes().decode("utf-8")


def _bat_code_lines():
    """Non-blank, non-REM lines of the batch file (CRLF preserved for split)."""
    out = []
    for line in _bat_text().split("\r\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.upper() == "REM" or stripped.upper().startswith("REM "):
            continue
        out.append(stripped)
    return out


# ---------------------------------------------------------------------------
# start_thoughtmachine.bat
# ---------------------------------------------------------------------------


def test_start_bat_is_pure_ascii():
    assert all(b < 0x80 for b in START_BAT.read_bytes())


def test_start_bat_switches_code_page_after_echo_off():
    lines = _bat_text().split("\r\n")
    assert lines[0].strip().lower() == "@echo off"
    assert "chcp 65001" in lines[1].lower()


def test_start_bat_uses_crlf_line_endings():
    raw = START_BAT.read_bytes()
    assert b"\r\n" in raw
    # Every LF must be part of a CRLF pair: no bare-LF line endings anywhere.
    assert raw.count(b"\n") == raw.count(b"\r\n")


def test_start_bat_never_prints_localhost():
    assert "localhost" not in START_BAT.read_bytes().decode("utf-8").lower()


def test_start_bat_accepts_dev_and_prod_flags():
    text = _bat_text()
    assert "--dev" in text
    assert "--prod" in text
    assert "-d" in text
    assert "-p" in text


def test_start_bat_honours_skip_and_force_build_env():
    text = _bat_text()
    assert "TM_SKIP_FRONTEND_BUILD" in text
    assert "TM_FORCE_FRONTEND_BUILD" in text


def test_start_bat_for_f_backquotes_carry_no_double_quotes():
    """The old launcher had a ``for /f ... in (`where npm "..."`)`` line: cmd
    hands the backquoted text to the shell, where the inner double quotes are
    mangled, so the loop body never ran and the build was silently skipped.
    No form of that pattern may come back.
    """
    segments = []
    for line in _bat_code_lines():
        if not line.lower().startswith("for /f"):
            continue
        # Text between pairs of backticks: the command cmd is asked to run.
        for segment in line.split("`")[1::2]:
            segments.append(segment)
            assert '"' not in segment, line
    # Guard against a vacuous pass: the npm lookup must still use backquotes.
    assert segments


def test_start_bat_defaults_to_production():
    """Production is the default path, not dev.

    Deliberately structural rather than wording-based (help/banner text
    churns): (a) DEV_MODE must be initialised false before argument parsing,
    (b) dev is entered only via a conditional ``goto :dev_mode``, and (c) the
    single ``--serve-frontend`` backend launch sits ABOVE the ``:dev_mode``
    label, i.e. on the fall-through (default) path. So a plain
    ``start_thoughtmachine.bat`` serves the built bundle on :8000, and only
    --dev reaches the Vite block.
    """
    text = _bat_text()
    lines = text.split("\r\n")
    assert re.search(r'set\s+"DEV_MODE=false"', text, re.IGNORECASE)
    assert re.search(
        r'if\s+/i\s+"%DEV_MODE%"=="true"\s+goto\s+:dev_mode', text, re.IGNORECASE
    )

    serve = [
        i
        for i, line in enumerate(lines)
        if "--serve-frontend" in line and not line.strip().upper().startswith("REM")
    ]
    dev_labels = [i for i, line in enumerate(lines) if line.strip().lower() == ":dev_mode"]
    assert len(serve) == 1
    assert len(dev_labels) == 1
    assert serve[0] < dev_labels[0]


def test_start_bat_reads_gate_decision_without_backquote_for_f():
    """The build gate decision is read back through a temp file, not by
    piping the gate output through a backquoted for /f."""
    text = _bat_text().lower()
    assert "%temp%" in text
    assert "tm_frontend_gate_" in text
    assert 'usebackq delims=' in text


# ---------------------------------------------------------------------------
# start_thoughtmachine.sh
# ---------------------------------------------------------------------------


def test_start_sh_never_prints_localhost():
    assert "localhost" not in _sh_text().lower()


def test_start_sh_honours_skip_build_env():
    assert "TM_SKIP_FRONTEND_BUILD" in _sh_text()


def test_start_sh_defaults_to_production_with_dev_opt_in():
    text = _sh_text()
    assert re.search(r"^\s*DEV_MODE=false\s*$", text, re.MULTILINE)
    # --dev / -d is the only way to turn dev mode on.
    assert re.search(r"--dev\|-d\)\s*DEV_MODE=true", text)


# ---------------------------------------------------------------------------
# start_windows.py: parser surface (prod default, dev opt-in)
# ---------------------------------------------------------------------------


def test_build_parser_defaults_to_production_on_loopback():
    args = sw.build_parser().parse_args([])
    assert args.dev is False
    assert args.prod is False
    assert args.host == "127.0.0.1"


def test_build_parser_dev_flags():
    for flag in ("--dev", "-d"):
        args = sw.build_parser().parse_args([flag])
        assert args.dev is True, flag


def test_build_parser_prod_aliases_are_accepted_no_ops():
    for flag in ("--prod", "-p"):
        args = sw.build_parser().parse_args([flag])
        assert args.dev is False, flag
        assert args.prod is True, flag


def test_build_parser_host_override_is_honoured():
    args = sw.build_parser().parse_args(["--host", "0.0.0.0"])
    assert args.host == "0.0.0.0"
    assert args.dev is False


# ---------------------------------------------------------------------------
# start_windows.py: only the Vite port belongs to the dev run
# ---------------------------------------------------------------------------


def test_ports_to_free_includes_frontend_only_in_dev_mode():
    prod_ports = [port for port, _label in sw.ports_to_free(False)]
    dev_ports = [port for port, _label in sw.ports_to_free(True)]
    assert prod_ports == [sw.BACKEND_PORT]
    assert dev_ports == [sw.BACKEND_PORT, sw.FRONTEND_PORT]
