"""Windows-correct frontend build command + first-run build decisions.

Pins four things:

1. ``infra.frontend_build_cmd.node_tool_argv`` -- on Windows the npm/vite
   ``.cmd`` shim is resolved and run through ``cmd.exe /c`` (handing the bare
   name to ``CreateProcess`` is the WinError 193 first-run crash); on POSIX the
   plain argv is returned untouched.
2. ``web_ui/backend/server.py`` builds its subprocess argv through that one
   helper (``_frontend_build_argv`` / ``_build_frontend``), honouring
   ``TM_NPM_CMD``.
3. ``TM_SKIP_FRONTEND_BUILD=1`` with no built dist: ``_setup_frontend_serving()``
   answers False and the ERROR names the missing ``dist/index.html``.
4. ``server._gate_decision()`` never raises -- ``'skip'``, ``'build'`` or None.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from infra import frontend_build_cmd


def _fake_which(found):
    """A ``shutil.which`` stub that only resolves the names in *found*."""

    def _which(candidate):
        return found.get(candidate)

    return _which


@pytest.fixture(scope='module')
def server():
    """The real ``web_ui.backend.server`` module (functions under test)."""
    import web_ui.backend.server as server_mod

    return server_mod


# ---------------------------------------------------------------------------
# 1. the platform helper
# ---------------------------------------------------------------------------

def test_node_tool_argv_windows_runs_the_cmd_shim_through_cmd_exe(monkeypatch):
    shim = 'C:\\Program Files\\nodejs\\npm.cmd'
    monkeypatch.setattr(frontend_build_cmd.os, 'name', 'nt')
    monkeypatch.setattr(frontend_build_cmd.platform, 'system', lambda: 'Windows')
    monkeypatch.setattr(frontend_build_cmd.shutil, 'which',
                        _fake_which({'npm.cmd': shim}))

    assert frontend_build_cmd.is_windows() is True
    assert frontend_build_cmd.node_tool_argv('npm', 'run', 'build') == [
        'cmd.exe', '/c', shim, 'run', 'build',
    ]


def test_node_tool_argv_posix_is_the_plain_argv(monkeypatch):
    searched = []
    monkeypatch.setattr(frontend_build_cmd.os, 'name', 'posix')
    monkeypatch.setattr(frontend_build_cmd.platform, 'system', lambda: 'Linux')
    monkeypatch.setattr(frontend_build_cmd.shutil, 'which',
                        lambda candidate: searched.append(candidate))

    assert frontend_build_cmd.is_windows() is False
    assert frontend_build_cmd.node_tool_argv('npm', 'run', 'build') == [
        'npm', 'run', 'build',
    ]
    # POSIX never PATH-searches: the name is used exactly as given.
    assert searched == []


def test_resolve_node_tool_keeps_a_name_that_is_already_a_windows_shim():
    assert frontend_build_cmd.resolve_node_tool(
        'C:\\nodejs\\npm.cmd', which=_fake_which({}), windows=True,
    ) == 'C:\\nodejs\\npm.cmd'
    # Unresolvable name is passed through so cmd.exe /c can still look it up.
    assert frontend_build_cmd.resolve_node_tool(
        'npm', which=_fake_which({}), windows=True,
    ) == 'npm'


# ---------------------------------------------------------------------------
# 2. server.py funnels the build through the helper
# ---------------------------------------------------------------------------

def test_frontend_build_argv_on_windows_is_cmd_exe_plus_the_shim(
    server, monkeypatch, tmp_path
):
    shim = 'C:\\nodejs\\npm.cmd'
    frontend = tmp_path / 'frontend'
    frontend.mkdir()
    monkeypatch.setattr(frontend_build_cmd, 'is_windows', lambda *a, **k: True)
    monkeypatch.setattr(frontend_build_cmd.shutil, 'which',
                        _fake_which({'npm.cmd': shim}))
    monkeypatch.setenv('TM_NPM_CMD', 'npm')

    argv, _label = server._frontend_build_argv(frontend)
    assert argv == ['cmd.exe', '/c', shim, 'run', 'build']

    # An explicit TM_NPM_CMD that is already a .cmd path is used as-is.
    monkeypatch.setenv('TM_NPM_CMD', shim)
    argv, _label = server._frontend_build_argv(frontend)
    assert argv == ['cmd.exe', '/c', shim, 'run', 'build']


def test_frontend_build_argv_on_posix_is_plain_npm(server, monkeypatch, tmp_path):
    frontend = tmp_path / 'frontend'
    frontend.mkdir()
    monkeypatch.setattr(frontend_build_cmd, 'is_windows', lambda *a, **k: False)
    monkeypatch.setenv('TM_NPM_CMD', 'npm')

    argv, _label = server._frontend_build_argv(frontend)
    assert argv == ['npm', 'run', 'build']


def test_build_frontend_hands_the_cmd_exe_argv_to_subprocess_run(
    server, monkeypatch, tmp_path
):
    shim = 'C:\\nodejs\\npm.cmd'
    dist = tmp_path / 'dist'
    dist.mkdir()
    (tmp_path / 'package.json').write_text('{"name": "frontend"}\n', encoding='utf-8')
    monkeypatch.setattr(server, '_FRONTEND_DIST', dist)
    monkeypatch.setattr(frontend_build_cmd, 'is_windows', lambda *a, **k: True)
    monkeypatch.setattr(frontend_build_cmd.shutil, 'which',
                        _fake_which({'npm.cmd': shim}))
    monkeypatch.setenv('TM_NPM_CMD', 'npm')
    monkeypatch.setattr(server, 'log', lambda *a, **k: None)

    calls = []

    class _Completed:
        returncode = 0
        stderr = ''

    def _fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return _Completed()

    monkeypatch.setattr(subprocess, 'run', _fake_run)

    assert server._build_frontend() is True
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ['cmd.exe', '/c', shim, 'run', 'build']
    assert kwargs['cwd'] == str(tmp_path)


# ---------------------------------------------------------------------------
# 3. TM_SKIP_FRONTEND_BUILD=1 with no dist is an actionable failure
# ---------------------------------------------------------------------------

def test_skip_frontend_build_without_dist_fails_and_names_the_dist(
    server, monkeypatch, tmp_path
):
    dist = tmp_path / 'dist'
    dist.mkdir()
    monkeypatch.setattr(server, '_FRONTEND_DIST', dist)
    monkeypatch.setattr(server, '_SERVE_FRONTEND', server._SERVE_FRONTEND)
    monkeypatch.setenv('TM_SKIP_FRONTEND_BUILD', '1')

    logged = []

    def _capture(*args, **kwargs):
        logged.append(args)

    monkeypatch.setattr(server, 'log', _capture)

    assert server._setup_frontend_serving() is False
    errors = [a[2] for a in logged if a and a[0] == 'ERROR']
    assert errors, f'no ERROR logged, got {logged}'
    message = errors[0]
    assert str(dist) in message
    assert 'TM_SKIP_FRONTEND_BUILD' in message
    # Both remedies are named: unset the env var, or build by hand.
    assert 'npm run build' in message


# ---------------------------------------------------------------------------
# 4. _gate_decision never raises
# ---------------------------------------------------------------------------

def _make_frontend(root: Path) -> Path:
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'main.js').write_text("console.log('v1')\n", encoding='utf-8')
    (root / 'index.html').write_text('<div id=root></div>\n', encoding='utf-8')
    (root / 'package.json').write_text('{"name": "frontend"}\n', encoding='utf-8')
    (root / 'dist').mkdir()
    (root / 'dist' / 'index.html').write_text('<html>built</html>\n', encoding='utf-8')
    return root


def test_gate_decision_on_a_tiny_frontend_answers_skip_build_or_none(
    server, tmp_path
):
    frontend = _make_frontend(tmp_path / 'frontend')
    assert server._gate_decision(frontend) in ('skip', 'build', None)


def test_gate_decision_is_none_when_the_gate_cannot_be_loaded(
    server, monkeypatch, tmp_path
):
    # No scripts/frontend_build_gate.py under the faked repo root.
    monkeypatch.setattr(server, '__file__',
                        str(tmp_path / 'a' / 'b' / 'c' / 'server.py'))
    frontend = _make_frontend(tmp_path / 'frontend')
    assert server._gate_decision(frontend) is None
