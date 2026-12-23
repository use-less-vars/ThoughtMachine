"""Tests for the ONE home-directory resolver (``thoughtmachine.vault``).

Windows first-run P0: ``Path.home()`` / ``os.path.expanduser("~")`` raise
``RuntimeError("Could not determine home directory.")`` in a stripped
subprocess environment (no ``USERPROFILE``, no ``HOME``), which used to take
the vault root -- and with it the whole backend -- down.  ``resolve_home_dir``
must always return a usable path and name the fallback it used in ONE WARNING.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path

import pytest

from thoughtmachine import vault


# Every variable the resolver reads (plus the vault-root override, which
# ``vault_root`` honours ahead of the resolver).
STRIPPED_VARS = (
    "THOUGHTMACHINE_HOME",
    "THOUGHTMACHINE_VAULT_ROOT",
    "USERPROFILE",
    "HOME",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
)


@pytest.fixture(autouse=True)
def _forget_warned_sources():
    """Each test starts with an empty "already warned" memo."""
    vault._WARNED_FALLBACK_SOURCES.clear()
    yield
    vault._WARNED_FALLBACK_SOURCES.clear()


def _home_unavailable():
    """Stand-in for ``Path.home()`` in a stripped environment (it raises)."""
    raise RuntimeError("Could not determine home directory.")


@pytest.fixture
def stripped_env(monkeypatch):
    """A stripped environment: no home hints AND ``Path.home()`` raises.

    Rung 2 of the resolver is ``pathlib.Path.home()`` (the canonical answer,
    and the seam the rest of the suite patches to redirect the vault), so a
    test that wants to reach the env/fallback rungs BELOW it must make rung 2
    fail exactly the way it does on a real stripped Windows first run.
    """
    for name in STRIPPED_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(Path, "home", _home_unavailable)
    return monkeypatch


def _warnings_from_resolver(caplog):
    return [r for r in caplog.records
            if r.name == vault.__name__ and r.levelno >= logging.WARNING]


# ── Priority order ──────────────────────────────────────────────────────────


def test_thoughtmachine_home_wins_over_everything(stripped_env, tmp_path):
    primary = tmp_path / "primary"
    stripped_env.setenv("THOUGHTMACHINE_HOME", str(primary))
    stripped_env.setenv("USERPROFILE", str(tmp_path / "userprofile"))
    stripped_env.setenv("HOME", str(tmp_path / "home"))
    stripped_env.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    assert vault.resolve_home_dir() == primary


def test_thoughtmachine_home_logs_no_warning(stripped_env, tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    stripped_env.setenv("THOUGHTMACHINE_HOME", str(tmp_path / "primary"))
    vault.resolve_home_dir()
    assert _warnings_from_resolver(caplog) == []


def test_empty_thoughtmachine_home_is_ignored(stripped_env, tmp_path):
    stripped_env.setenv("THOUGHTMACHINE_HOME", "   ")
    stripped_env.setenv("USERPROFILE", str(tmp_path / "userprofile"))
    assert vault.resolve_home_dir() == tmp_path / "userprofile"


def test_path_home_is_rung_two_ahead_of_the_env_vars(stripped_env, tmp_path):
    """A patched ``Path.home()`` redirects the vault even when env vars differ.

    This is the full-suite regression: the resolver read the env vars first,
    so every caller (and test) that redirected ``Path.home()`` had its vault
    root silently escape to the ambient home directory.
    """
    stripped_env.setenv("HOME", str(tmp_path / "env-home"))
    stripped_env.setenv("USERPROFILE", str(tmp_path / "env-userprofile"))
    stripped_env.setattr(Path, "home", staticmethod(lambda: tmp_path / "patched"))
    assert vault.resolve_home_dir() == tmp_path / "patched"
    assert vault._home_dir_candidate() == ("Path.home()", str(tmp_path / "patched"))


def test_thoughtmachine_home_still_beats_path_home(stripped_env, tmp_path):
    stripped_env.setenv("THOUGHTMACHINE_HOME", str(tmp_path / "primary"))
    stripped_env.setattr(Path, "home", staticmethod(lambda: tmp_path / "patched"))
    assert vault.resolve_home_dir() == tmp_path / "primary"


def test_userprofile_wins_over_home_on_windows(stripped_env, tmp_path):
    stripped_env.setattr(vault, "_is_windows", lambda: True)
    stripped_env.setenv("USERPROFILE", str(tmp_path / "userprofile"))
    stripped_env.setenv("HOME", str(tmp_path / "home"))
    assert vault.resolve_home_dir() == tmp_path / "userprofile"
    assert vault._home_dir_candidate() == ("USERPROFILE", str(tmp_path / "userprofile"))


def test_home_wins_over_userprofile_on_posix(stripped_env, tmp_path):
    """POSIX: ``USERPROFILE`` is not a variable the OS reads -- it cannot win."""
    stripped_env.setattr(vault, "_is_windows", lambda: False)
    stripped_env.setenv("USERPROFILE", str(tmp_path / "userprofile"))
    stripped_env.setenv("HOME", str(tmp_path / "home"))
    assert vault.resolve_home_dir() == tmp_path / "home"
    assert vault._home_dir_candidate() == ("HOME", str(tmp_path / "home"))

def test_home_used_when_userprofile_missing(stripped_env, tmp_path):
    stripped_env.setenv("HOME", str(tmp_path / "home"))
    stripped_env.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    assert vault.resolve_home_dir() == tmp_path / "home"
    assert vault._home_dir_candidate()[0] == "HOME"


def test_known_folder_used_when_env_missing(stripped_env, tmp_path, monkeypatch):
    profile = tmp_path / "known_profile"
    monkeypatch.setattr(vault, "_is_windows", lambda: True)
    monkeypatch.setattr(vault, "_windows_known_folder_profile", lambda: str(profile))
    stripped_env.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    assert vault.resolve_home_dir() == profile
    assert vault._home_dir_candidate()[0] == "WINDOWS_KNOWN_FOLDER_PROFILE"


def test_known_folder_rung_is_windows_only(stripped_env, tmp_path, monkeypatch):
    """Off Windows the known-folder rung yields nothing and rung 6 takes over."""
    # The real hook is the one that must decline: os.name is not "nt" here.
    stripped_env.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    assert vault._home_dir_candidate()[0] == "LOCALAPPDATA"


def test_real_known_folder_hook_is_a_noop_off_windows(monkeypatch):
    """The ctypes rung never runs (and never raises) where there is no shell32."""
    monkeypatch.setattr(vault, "_is_windows", lambda: os.name == "nt")
    if os.name == "nt":
        pytest.skip("running on Windows: the real shell32 call is exercised")
    assert vault._windows_known_folder_profile() is None


def test_homedrive_plus_homepath(stripped_env, monkeypatch):
    monkeypatch.setattr(vault, "_is_windows", lambda: False)
    stripped_env.setenv("HOMEDRIVE", "C:")
    stripped_env.setenv("HOMEPATH", r"\Users\tm")
    stripped_env.setenv("LOCALAPPDATA", r"C:\Users\tm\AppData\Local")
    assert vault._home_dir_candidate() == ("HOMEDRIVE+HOMEPATH", r"C:\Users\tm")
    assert str(vault.resolve_home_dir()).endswith(r"Users\tm")


def test_localappdata_fallback(stripped_env, tmp_path, monkeypatch):
    monkeypatch.setattr(vault, "_is_windows", lambda: False)
    local = tmp_path / "localappdata"
    stripped_env.setenv("LOCALAPPDATA", str(local))
    assert vault.resolve_home_dir() == local / "ThoughtMachine"
    assert vault._home_dir_candidate()[0] == "LOCALAPPDATA"


def test_expanduser_used_when_it_resolves(stripped_env, tmp_path, monkeypatch):
    expanded = tmp_path / "expanded"
    monkeypatch.setattr(os.path, "expanduser", lambda path: str(expanded))
    assert vault.resolve_home_dir() == expanded
    assert vault._home_dir_candidate()[0] == "expanduser(~)"


def test_tempdir_last_resort_when_expanduser_stays_literal(stripped_env, monkeypatch):
    monkeypatch.setattr(os.path, "expanduser", lambda path: "~")
    assert vault.resolve_home_dir() == Path(tempfile.gettempdir()) / "ThoughtMachine"
    assert vault._home_dir_candidate()[0] == "tempdir"


# ── Never raises ────────────────────────────────────────────────────────────


def test_fully_stripped_env_still_returns_a_usable_path(stripped_env):
    home = vault.resolve_home_dir()
    assert isinstance(home, Path)
    assert str(home).strip()
    assert not str(home).startswith("~")


def test_never_raises_when_os_cannot_determine_home(stripped_env, monkeypatch):
    """The real Windows failure: expanduser raises instead of returning '~'."""
    def _boom(path):
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(os.path, "expanduser", _boom)
    assert vault.resolve_home_dir() == Path(tempfile.gettempdir()) / "ThoughtMachine"


def test_vault_root_does_not_raise_with_env_stripped(stripped_env, monkeypatch):
    """The old failing entry point: ``vault_root()`` used ``Path.home()``."""
    monkeypatch.setattr(os.path, "expanduser", lambda path: "~")
    root = vault.vault_root()
    assert isinstance(root, Path)
    assert root.parent == Path(tempfile.gettempdir()) / "ThoughtMachine"
    assert root.name == ".thoughtmachine"


def test_vault_root_still_honours_the_vault_root_override(stripped_env, tmp_path):
    stripped_env.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path / "vault"))
    assert vault.vault_root() == (tmp_path / "vault").resolve()


def test_user_home_endpoint_returns_a_path_with_env_stripped(stripped_env, monkeypatch):
    """/api/user-home -- the endpoint the Create Workspace modal calls."""
    pytest.importorskip("fastapi")
    monkeypatch.setattr(os.path, "expanduser", lambda path: "~")
    from web_ui.backend import server

    payload = asyncio.run(server.user_home())
    assert isinstance(payload, dict)
    assert payload["home"].strip()
    assert not payload["home"].startswith("~")


# ── The warning names the fallback source ───────────────────────────────────


@pytest.mark.parametrize(
    "setup, expected_source",
    [
        ("path_home", "Path.home()"),
        ("userprofile", "USERPROFILE"),
        ("home", "HOME"),
        ("known_folder", "WINDOWS_KNOWN_FOLDER_PROFILE"),
        ("homedrive_homepath", "HOMEDRIVE+HOMEPATH"),
        ("localappdata", "LOCALAPPDATA"),
        ("expanduser", "expanduser(~)"),
        ("tempdir", "tempdir"),
    ],
)
def test_warning_names_the_fallback_source(
    setup, expected_source, stripped_env, tmp_path, monkeypatch, caplog
):
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(vault, "_is_windows", lambda: setup == "known_folder")
    if setup == "path_home":
        monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "path_home"))
    elif setup == "userprofile":
        stripped_env.setenv("USERPROFILE", str(tmp_path / "userprofile"))
        stripped_env.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    elif setup == "home":
        stripped_env.setenv("HOME", str(tmp_path / "home"))
        stripped_env.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    elif setup == "known_folder":
        monkeypatch.setattr(vault, "_windows_known_folder_profile",
                            lambda: str(tmp_path / "known"))
        stripped_env.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    elif setup == "homedrive_homepath":
        stripped_env.setenv("HOMEDRIVE", "C:")
        stripped_env.setenv("HOMEPATH", r"\Users\tm")
        stripped_env.setenv("LOCALAPPDATA", r"C:\Users\tm\AppData\Local")
    elif setup == "localappdata":
        stripped_env.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    elif setup == "expanduser":
        monkeypatch.setattr(os.path, "expanduser", lambda path: str(tmp_path / "exp"))
    elif setup == "tempdir":
        monkeypatch.setattr(os.path, "expanduser", lambda path: "~")

    vault.resolve_home_dir()

    emitted = _warnings_from_resolver(caplog)
    assert len(emitted) == 1, [r.getMessage() for r in emitted]
    assert expected_source in emitted[0].getMessage()
    assert "THOUGHTMACHINE_HOME" in emitted[0].getMessage()


def test_fallback_warning_is_logged_once_per_source(stripped_env, tmp_path, caplog):
    caplog.set_level(logging.WARNING)
    stripped_env.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    monkeypatch_needed = True  # noqa: F841  (documentation of intent)
    vault._WARNED_FALLBACK_SOURCES.clear()
    first = vault._home_dir_candidate()
    if first[0] in ("Path.home()", "USERPROFILE", "HOME", "expanduser(~)"):
        pytest.skip("host still provides a home variable; LOCALAPPDATA not reached")
    vault.resolve_home_dir()
    vault.resolve_home_dir()
    assert len(_warnings_from_resolver(caplog)) == 1



def test_worker_template_dir_resolves_from_the_resolver(stripped_env, monkeypatch, tmp_path):
    """get_worker_templates() reads the user templates from the vault resolver.

    Regression for the Windows first run: the user template dir used to be built
    from Path.home(), which raises when the OS cannot determine a home directory.
    It now routes through vault.vault_root().
    """
    pytest.importorskip("fastapi")
    monkeypatch.setattr(os.path, "expanduser", lambda path: "~")
    from web_ui.backend import workspace_routes

    # Fully stripped env: no exception, the repo templates are still returned.
    entries = asyncio.run(workspace_routes.get_worker_templates())
    assert isinstance(entries, list)

    # The user dir follows the resolver: THOUGHTMACHINE_HOME wins over Path.home().
    user_dir = tmp_path / ".thoughtmachine" / "worker_templates"
    user_dir.mkdir(parents=True)
    (user_dir / "from-place.json").write_text(
        json.dumps({
            "name": "from-place",
            "description": "resolver-routed template",
            "system_prompt": "You are a routed worker.",
            "tools": [],
        }),
        encoding="utf-8",
    )
    stripped_env.setenv("THOUGHTMACHINE_HOME", str(tmp_path))
    names = {
        item.get("name")
        for item in asyncio.run(workspace_routes.get_worker_templates())
    }
    assert "from-place" in names
