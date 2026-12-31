"""One truth for ``allow_host_resources``: the workspace config, never a global key.

``allow_host_resources`` is a TOP-LEVEL KEY of
``<vault_root>/workspaces/<workspace_id>/config.json``.  The wiring at this
commit is:

* the only policy READER is ``tools/host_resource_policy.py``
  (:74 ``return load_workspace_config(workspace_id).get("allow_host_resources") is True``);
* the only production WRITE is ``web_ui/backend/workspace_routes.py:3476``
  (``cfg["allow_host_resources"] = bool(body.allow_host_resources)``);
* the workspace summary SERVES it at ``web_ui/backend/workspace_routes.py:4055``
  and emits it at ``:4068``.

A frontend comment used to claim the tool registry's ``enabled`` was "derived
from GLOBAL settings (e.g. allow_host_resources)".  There is no such global
key, and ``GET /api/tools`` never reads one: ``enabled`` is the literal ``True``
for every tool and ``disabled_reason`` is computed only for ``host_bash`` from
``load_global_defaults()["session_permissions"]["host_bash"]``
(``web_ui/backend/server.py:4854-4869``).  The comment now says so
(``web_ui/frontend/src/components/workspace/workspaceApi.js:101-110``).

The receipts pinned here, so a second (global) owner cannot be silently
re-added:

1. MENTION CENSUS -- the set of production ``.py`` files that mention the name
   is non-empty and is EXACTLY the measured workspace-scope set (18 files);
   nothing else in the tree names it, and every pinned member is really read
   (per-file counts asserted, so a broken walk cannot pass).
2. ZERO IN THE TWO GLOBAL-CONFIG OWNERS -- ``web_ui/backend/server.py`` and
   ``web_ui/backend/config_manager.py`` carry ZERO occurrences, measured by
   scanning ``web_ui/backend`` on its own (27 production modules).
3. NO GLOBAL KEY TO READ -- ``GLOBAL_DEFAULT_KEYS`` (6 keys) and the
   ``user/defaults.json`` ``safe_default`` in ``agent/config/schema_manifest.json``
   (10 keys) do not carry the name.
4. BEHAVIOUR -- the policy reader answers from the workspace config alone: the
   absent key is ``False``, a JSON ``true`` is ``True``, a non-boolean is
   ``False``, and a ``user/defaults.json`` under the same vault root that DOES
   claim ``allow_host_resources: true`` does not move the verdict.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

from tools.host_resource_policy import workspace_allows_host_resources

KEY = "allow_host_resources"

REPO_ROOT = Path(__file__).resolve().parent.parent

#: Directories that hold no shipped source (VCS data, sandboxes, toolcrumbs,
#: and the test suites themselves).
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
        "tests",
    }
)

#: The MEASURED production modules that mention the name, and the role each one
#: has.  Every one of them is workspace-scope: the reader
#: (``tools/host_resource_policy.py``), the writer
#: (``web_ui/backend/workspace_routes.py``), the workspace-config served by
#: ``web_ui/backend/global_routes.py`` / ``tools/workspace/check_system.py``,
#: the workspace-scope enforcement ceiling (``security/security_gate.py``,
#: ``tools/host_*_tool.py``, ``tools/ci_read_tool.py``, ``tools/git_info_tool.py``,
#: ``thoughtmachine/host_port.py``), the vault schema/repair entries
#: (``thoughtmachine/vault_repair.py``), the retired SESSION-scope flag that
#: ``agent/config/session_config.py`` DROPS, and comment/vocabulary mentions
#: (``agent/config/risk_model.py``, ``agent/config/workspace_purpose.py``,
#: ``agent/core/tool_executor.py``, ``thoughtmachine/security.py``,
#: ``thoughtmachine/user_resources.py``,
#: ``thoughtmachine/resource_definitions/loader.py``).
#:
#: Adding a name to this set is the deliberate act this receipt exists to force.
_PINNED_MENTIONERS = frozenset(
    {
        "agent/config/risk_model.py",
        "agent/config/session_config.py",
        "agent/config/workspace_purpose.py",
        "agent/core/tool_executor.py",
        "security/security_gate.py",
        "thoughtmachine/host_port.py",
        "thoughtmachine/resource_definitions/loader.py",
        "thoughtmachine/security.py",
        "thoughtmachine/user_resources.py",
        "thoughtmachine/vault_repair.py",
        "tools/ci_read_tool.py",
        "tools/git_info_tool.py",
        "tools/host_bash_tool.py",
        "tools/host_resource_policy.py",
        "tools/host_solver_tool.py",
        "tools/workspace/check_system.py",
        "web_ui/backend/global_routes.py",
        "web_ui/backend/workspace_routes.py",
    }
)

#: The two files that own the GLOBAL config layer.  Neither may name the key:
#: that is the phantom this receipt keeps dead.
_GLOBAL_CONFIG_OWNERS = (
    "web_ui/backend/server.py",
    "web_ui/backend/config_manager.py",
)


# ── the census helpers (one directory per walk; counts, never a silent zero) ──


def _is_production_module(path: Path) -> bool:
    """A shipped module: not a test module, not a conftest."""
    return (
        path.suffix == ".py"
        and path.name != "conftest.py"
        and not path.name.startswith("test_")
    )


def _iter_py_files(directory: Path) -> Iterator[Path]:
    """Every production ``.py`` file under ONE directory (never the whole tree)."""
    for dirpath, dirnames, filenames in os.walk(directory):
        dirnames[:] = sorted(name for name in dirnames if name not in _SKIP_DIRS)
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if _is_production_module(path):
                yield path


def _scan(paths: List[Path]) -> Tuple[List[str], Dict[str, int]]:
    """(repo-relative files read, {repo-relative file: occurrences}) for *paths*."""
    scanned: List[str] = []
    counts: Dict[str, int] = {}
    for path in paths:
        rel = path.relative_to(REPO_ROOT).as_posix()
        scanned.append(rel)
        occurrences = path.read_text(encoding="utf-8", errors="replace").count(KEY)
        if occurrences:
            counts[rel] = occurrences
    return scanned, counts


def _top_level_buckets() -> List[Tuple[str, List[Path]]]:
    """One bucket per top-level entry, so the census stays a per-directory read."""
    buckets: List[Tuple[str, List[Path]]] = []
    for entry in sorted(REPO_ROOT.iterdir()):
        if entry.is_dir():
            if entry.name in _SKIP_DIRS:
                continue
            buckets.append((entry.name, sorted(_iter_py_files(entry))))
        elif entry.is_file() and _is_production_module(entry):
            buckets.append((entry.name, [entry]))
    return buckets


# ── receipt 1: the mention census ────────────────────────────────────────────


def test_the_only_production_mentioners_are_the_workspace_scope_set():
    buckets = _top_level_buckets()
    assert len(buckets) >= 8, [name for name, _ in buckets]

    scanned: List[str] = []
    counts: Dict[str, int] = {}
    per_bucket: Dict[str, int] = {}
    for name, paths in buckets:
        files, found = _scan(paths)
        per_bucket[name] = len(files)
        scanned.extend(files)
        counts.update(found)

    # Non-vacuity: the sweep really read the tree (285 production modules
    # measured at 75c13186) and the key really occurs.
    assert len(scanned) >= 200, (len(scanned), per_bucket)
    assert len(counts) == len(_PINNED_MENTIONERS) == 18, sorted(counts)

    # Neither global-config owner may name the key -- nor may anything else.
    offenders = sorted(set(counts) - _PINNED_MENTIONERS)
    assert offenders == [], (offenders, per_bucket)

    # Every pinned member was really read and really mentions the name (no
    # silent zero from a walker that missed a directory).
    missing = sorted(name for name in _PINNED_MENTIONERS if counts.get(name, 0) < 1)
    assert missing == [], (missing, per_bucket)

    for owner in _GLOBAL_CONFIG_OWNERS:
        assert owner not in counts, (owner, counts.get(owner))


# ── receipt 2: the zero in the two global-config owners ──────────────────────


def test_server_and_config_manager_carry_zero_occurrences_of_the_key():
    backend = REPO_ROOT / "web_ui" / "backend"
    scanned, counts = _scan(sorted(_iter_py_files(backend)))

    # 27 production modules measured in web_ui/backend at 75c13186.
    assert len(scanned) >= 20, (len(scanned), scanned)

    for owner in _GLOBAL_CONFIG_OWNERS:
        assert owner in scanned, (owner, scanned)
        assert counts.get(owner, 0) == 0, (owner, counts.get(owner))

    # The two that DO mention it are the workspace-config routes, not the
    # global ones: the census in this directory must not have gone empty.
    assert sorted(counts) == [
        "web_ui/backend/global_routes.py",
        "web_ui/backend/workspace_routes.py",
    ], sorted(counts)


# ── receipt 3: there is no global key to read ────────────────────────────────


def test_the_global_default_key_set_has_no_host_resources_switch():
    from web_ui.backend.config_manager import GLOBAL_DEFAULT_KEYS

    # 6 keys measured at 75c13186.
    assert len(GLOBAL_DEFAULT_KEYS) == 6, sorted(GLOBAL_DEFAULT_KEYS)
    assert KEY not in GLOBAL_DEFAULT_KEYS, sorted(GLOBAL_DEFAULT_KEYS)


def test_the_user_defaults_safe_default_has_no_host_resources_switch():
    manifest = json.loads(
        (REPO_ROOT / "agent" / "config" / "schema_manifest.json").read_text(
            encoding="utf-8"
        )
    )
    entry = manifest["files"]["user/defaults.json"]
    safe_default = entry["safe_default"]
    fields = entry["fields"]

    # 10 seeded keys / 10 documented fields measured at 75c13186.
    assert len(safe_default) == 10, sorted(safe_default)
    assert len(fields) == 10, sorted(fields)
    assert KEY not in safe_default
    assert KEY not in fields


# ── receipt 4: the reader answers from the workspace config alone ────────────


def _write_workspace_config(vault: Path, workspace_id: str, body: dict) -> None:
    workspace = vault / "workspaces" / workspace_id
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "config.json").write_text(json.dumps(body), encoding="utf-8")


def test_the_policy_reader_answers_from_the_workspace_config_only(
    tmp_path, monkeypatch
):
    """The real reader, pointed at a throwaway vault root.

    ``thoughtmachine.vault.vault_root`` honours ``THOUGHTMACHINE_VAULT_ROOT`` on
    every call, so the production reader runs unmodified against this temp dir.
    """
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path))

    # 1. no config.json at all -> fail closed
    assert workspace_allows_host_resources("ws-missing") is False

    # 2. a config.json without the key -> False
    _write_workspace_config(tmp_path, "ws-off", {"permissions": {}})
    assert workspace_allows_host_resources("ws-off") is False

    # 3. the key set to JSON true -> True (the one live truth)
    _write_workspace_config(
        tmp_path, "ws-on", {"permissions": {}, KEY: True}
    )
    assert workspace_allows_host_resources("ws-on") is True

    # 4. a non-boolean truthy value is still False (strict gate)
    for value in ("true", "yes", 1, None, [True]):
        _write_workspace_config(tmp_path, "ws-not-bool", {KEY: value})
        assert workspace_allows_host_resources("ws-not-bool") is False, value

    # 5. a GLOBAL defaults file that claims the key, under the same vault root,
    #    does not move the verdict: no workspace key, no host resources.
    user_dir = tmp_path / "user"
    user_dir.mkdir(parents=True, exist_ok=True)
    (user_dir / "defaults.json").write_text(
        json.dumps({KEY: True, "session_permissions": {"host_bash": "allow"}}),
        encoding="utf-8",
    )
    assert workspace_allows_host_resources("ws-missing") is False
    assert workspace_allows_host_resources("ws-off") is False
    # ... and it cannot revoke the workspace's own true either.
    assert workspace_allows_host_resources("ws-on") is True
