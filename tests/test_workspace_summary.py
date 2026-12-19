"""Workspace summary endpoint tests (backend layer).

Covers ``GET /api/workspace/{ws_id}/summary``: a read-only dashboard payload
combining configuration (permissions ceiling, capabilities, dockerfile,
worker templates) with live state (active workers, open sessions,
containers) and global registries (tool list, resource catalog).

The payload key set is exact - no extra keys, no secrets - and an unknown
workspace id yields HTTP 404.
"""

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from security.security_gate import get_workspace_capabilities
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities

from web_ui.backend import workspace_routes


# Live-container fixtures for the summary producers.  ``_containers_for_workspace``
# hides free-use/resource internals and returns only session-owned containers
# (AGENT_CONTAINERS); ``_containers_listed_for_workspace`` counts every live
# container including resources (hence ``len(UI_CONTAINERS)``).
AGENT_CONTAINERS = [
    {"id": "c1", "name": "session-runner", "type": "free_use",
     "workspace_id": "ws-1", "status": "running"},
]
UI_CONTAINERS = AGENT_CONTAINERS + [
    {"id": "r1", "name": "tm-res-4f9c2ab1e3d7-git", "type": "resource",
     "workspace_id": "ws-1", "status": "running"},
]


# ── helpers ───────────────────────────────────────────────────────────────────


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _patch_registry(monkeypatch, ws_id="ws-1"):
    """Patch WorkspaceRegistry.get_default with an entry for *ws_id* (and
    None for anything else, exercising the 404 branch)."""
    entry = SimpleNamespace(id=ws_id, label="L", root_path="/tmp/ws-root")
    fake = SimpleNamespace(get_workspace=lambda wid: entry if wid == ws_id else None)
    monkeypatch.setattr(
        workspace_routes.WorkspaceRegistry,
        "get_default",
        classmethod(lambda cls: fake),
    )
    return entry


def _patch_summary_deps(monkeypatch, tmp_path):
    """Patch every external dependency the summary touches onto tmp_path /
    fakes so the payload is fully deterministic."""
    # Canonical seam: point the vault root at tmp_path so the SSOT config
    # reader and ``_workspace_dir`` agree on ``<vault_root>/workspaces/<id>``.
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path))
    monkeypatch.setattr(workspace_routes, "ensure_workspace_dirs", lambda ws_id: None)

    import web_ui.backend.config_manager as config_manager
    monkeypatch.setattr(
        config_manager,
        "_load_workspace_permission_ceiling",
        lambda ws: {"fs_read": "read", "fs_write": "write"},
    )

    # Capabilities are NOT patched: the summary resolves them through the
    # fail-closed security gate, and the canonical vault root above makes that
    # resolution hermetic (no capabilities.json was written, so the gate
    # reports its restrictive profile).

    import session.session_registry as sreg

    fake_sessions = SimpleNamespace(get_all=lambda: {
        "s1": {"session_id": "s1", "workspace_id": "ws-1", "is_open": True,
               "name": "n1", "mode": "m1", "created_at": "2024-01-01T00:00:00Z"},
        "s2": {"session_id": "s2", "workspace_id": "ws-1", "is_open": False,
               "name": "n2", "mode": "m2", "created_at": "2024-01-02T00:00:00Z"},
        "s3": {"session_id": "s3", "workspace_id": "ws-other", "is_open": True,
               "name": "n3", "mode": "m3", "created_at": "2024-01-03T00:00:00Z"},
    })
    monkeypatch.setattr(
        sreg.SessionRegistry, "get_default", classmethod(lambda cls: fake_sessions)
    )

    monkeypatch.setattr(
        workspace_routes,
        "_collect_active_workers",
        lambda ws_id: [{"worker_name": "w1", "instance_id": 1,
                        "status": "ready", "elapsed": 1.5}],
    )
    monkeypatch.setattr(
        workspace_routes,
        "_containers_for_workspace",
        lambda entry: list(AGENT_CONTAINERS),
    )
    monkeypatch.setattr(
        workspace_routes,
        "_containers_listed_for_workspace",
        lambda entry: len(UI_CONTAINERS),
    )

    import session.tool_presets as tool_presets

    monkeypatch.setattr(tool_presets, "_ALL_TOOLS",
                        ["file_read", "shell_exec", "alpha"])

    catalog_path = tmp_path / "resource_catalog.json"
    monkeypatch.setattr(workspace_routes, "_RESOURCE_CATALOG_PATH", catalog_path)
    _write_json(catalog_path, [{"name": "fs", "kind": "mount"}])


def _all_keys(obj):
    """Recursively collect every dict key in *obj*."""
    keys = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.append(k)
            keys.extend(_all_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            keys.extend(_all_keys(item))
    return keys


# ── GET /api/workspace/{ws_id}/summary ───────────────────────────────────────


def test_summary_full_payload(tmp_path, monkeypatch):
    """A registered workspace yields the exact key set with all sections
    populated and no secret-looking keys anywhere in the payload."""
    _patch_registry(monkeypatch)
    _patch_summary_deps(monkeypatch, tmp_path)

    ws_dir = tmp_path / "workspaces" / "ws-1"
    _write_json(ws_dir / "config.json",
                {"purpose": "general", "allow_host_resources": True})
    (ws_dir / "Dockerfile").write_text("FROM x\n", encoding="utf-8")
    _write_json(ws_dir / "workers.json",
                [{"name": "w1", "system_prompt": "p1"}])

    result = asyncio.run(workspace_routes.get_workspace_overview("ws-1"))

    assert set(result.keys()) == {
        "workspace_id", "label", "root_path", "allow_host_resources",
        "permissions", "capabilities", "dockerfile", "worker_templates",
        "active_workers", "active_sessions", "total_sessions_count",
        "containers_in_use", "containers_listed",
        "tools", "resource_catalog",
        # Additive dashboard statistics: the pre-existing keys above are
        # unchanged (regression pin), these four are the new ones.
        "files", "containers_count", "sessions", "kb",
    }, result.keys()

    assert result["workspace_id"] == "ws-1"
    assert result["label"] == "L"
    assert result["root_path"] == "/tmp/ws-root"
    assert result["allow_host_resources"] is True
    assert result["permissions"] == {"fs_read": "read", "fs_write": "write"}
    # Display parity with the gate: with no capabilities.json saved the gate
    # fails CLOSED, so the summary must report that profile verbatim - never
    # the fully-permissive ``WorkspaceCapabilities.default()`` (which is what
    # the summary used to advertise while the gate denied network/git/docker
    # /write).
    assert result["capabilities"] == get_workspace_capabilities("ws-1").to_dict()
    assert result["capabilities"] != WorkspaceCapabilities.default().to_dict()
    assert result["capabilities"]["allow_network"] is False
    assert result["capabilities"]["allow_docker"] is False
    assert result["capabilities"]["filesystem_write"] is False
    assert result["capabilities"]["git_available"] is False
    assert result["dockerfile"] == {
        "path": str(tmp_path / "workspaces" / "ws-1" / "Dockerfile"),
        "content": "FROM x\n",
    }
    assert result["worker_templates"] == [{"name": "w1", "system_prompt": "p1"}]
    assert result["active_workers"] == [
        {"worker_name": "w1", "instance_id": 1, "status": "ready", "elapsed": 1.5}
    ]
    assert result["active_sessions"] == [{
        "session_id": "s1", "workspace_id": "ws-1", "name": "n1", "mode": "m1",
        "started_at": "2024-01-01T00:00:00Z",
    }]
    # s1 (open) + s2 (closed) belong to ws-1; s3 belongs to another workspace.
    assert result["total_sessions_count"] == 2
    assert result["containers_in_use"] == AGENT_CONTAINERS
    assert result["containers_listed"] == len(UI_CONTAINERS)
    assert result["tools"] == ["alpha", "file_read", "shell_exec"]
    assert result["resource_catalog"] == [{"name": "fs", "kind": "mount"}]

    # No secret-looking keys anywhere in the payload.
    keys = set(_all_keys(result))
    for banned in ("api_key", "apiKey", "password", "secret", "token",
                   "credential", "private_key"):
        assert banned not in keys, f"secret-looking key leaked: {banned}"


def test_summary_missing_assets_and_empty_sections(tmp_path, monkeypatch):
    """Missing dockerfile/resource catalog/workers config and no live state
    degrade gracefully: content None / empty lists, no exceptions."""
    _patch_registry(monkeypatch)
    _patch_summary_deps(monkeypatch, tmp_path)

    # Override the full-payload fixtures with empty ones.
    import session.session_registry as sreg

    monkeypatch.setattr(
        sreg.SessionRegistry, "get_default",
        classmethod(lambda cls: SimpleNamespace(get_all=lambda: {})),
    )
    monkeypatch.setattr(workspace_routes, "_collect_active_workers",
                        lambda ws_id: [])
    monkeypatch.setattr(workspace_routes, "_containers_for_workspace",
                        lambda entry: None)
    monkeypatch.setattr(workspace_routes, "_containers_listed_for_workspace",
                        lambda entry: 0)
    import session.tool_presets as tool_presets

    monkeypatch.setattr(tool_presets, "_ALL_TOOLS", ["shell_exec"])

    # _patch_summary_deps seeded a resource catalog file for the full-payload
    # test; remove it here so the "missing asset" branch is exercised.
    (tmp_path / "resource_catalog.json").unlink()

    # No config.json -> allow_host_resources False; no Dockerfile; no
    # resource catalog file; no workers.json.
    result = asyncio.run(workspace_routes.get_workspace_overview("ws-1"))

    assert result["allow_host_resources"] is False
    assert result["dockerfile"] == {
        "path": str(tmp_path / "workspaces" / "ws-1" / "Dockerfile"),
        "content": None,
    }
    assert result["worker_templates"] == []
    assert result["active_workers"] == []
    assert result["active_sessions"] == []
    assert result["total_sessions_count"] == 0
    assert result["containers_in_use"] == []
    assert result["containers_listed"] == 0
    assert result["tools"] == ["shell_exec"]
    assert result["resource_catalog"] == []


def test_summary_capabilities_track_the_saved_file(tmp_path, monkeypatch):
    """The summary's capabilities are the gate's resolution at request time:
    verbatim when a profile is saved, fail-closed when the file is missing or
    corrupt.  Nothing is invented locally."""
    _patch_registry(monkeypatch)
    _patch_summary_deps(monkeypatch, tmp_path)

    caps_path = tmp_path / "workspaces" / "ws-1" / "capabilities.json"

    # Nothing saved -> the gate's restrictive profile.
    before = asyncio.run(workspace_routes.get_workspace_overview("ws-1"))
    assert before["capabilities"] == get_workspace_capabilities("ws-1").to_dict()
    assert before["capabilities"]["git_available"] is False
    assert before["capabilities"]["filesystem_write"] is False

    # A saved permissive profile is reported verbatim (same key set).
    saved = WorkspaceCapabilities.default().to_dict()
    _write_json(caps_path, saved)
    after = asyncio.run(workspace_routes.get_workspace_overview("ws-1"))
    assert after["capabilities"] == get_workspace_capabilities("ws-1").to_dict()
    assert after["capabilities"]["git_available"] is True
    assert after["capabilities"]["filesystem_write"] is True
    assert set(after["capabilities"]) == set(saved)

    # A corrupt file fails closed in the gate, and the summary follows it.
    caps_path.write_text("{not json", encoding="utf-8")
    corrupt = asyncio.run(workspace_routes.get_workspace_overview("ws-1"))
    assert corrupt["capabilities"] == get_workspace_capabilities("ws-1").to_dict()
    assert corrupt["capabilities"]["git_available"] is False
    assert corrupt["capabilities"]["allow_network"] is False


def _patch_registry_at(monkeypatch, root_path, ws_id="ws-1"):
    """Patch WorkspaceRegistry.get_default with an entry whose ``root_path``
    is a real directory (so the file statistics walk something real)."""
    entry = SimpleNamespace(id=ws_id, label="L", root_path=str(root_path))
    fake = SimpleNamespace(get_workspace=lambda wid: entry if wid == ws_id else None)
    monkeypatch.setattr(
        workspace_routes.WorkspaceRegistry,
        "get_default",
        classmethod(lambda cls: fake),
    )
    return entry


def test_summary_files_stats_prune_vendor_dirs(tmp_path, monkeypatch):
    """``files`` counts the workspace ROOT but never descends into .git /
    .venv / node_modules, and reports the walk cap that applied."""
    root = tmp_path / "ws-root"
    root.mkdir()
    (root / "keep.txt").write_text("0123456789", encoding="utf-8")  # 10 bytes
    (root / "sub").mkdir()
    (root / "sub" / "nested.bin").write_bytes(b"x" * 4)  # 4 bytes
    for heavy in (".git", ".venv", "node_modules"):
        deep = root / heavy / "packages" / "deep"
        deep.mkdir(parents=True)
        (deep / "junk.dat").write_bytes(b"y" * 4096)

    _patch_registry_at(monkeypatch, root)
    _patch_summary_deps(monkeypatch, tmp_path)

    result = asyncio.run(workspace_routes.get_workspace_overview("ws-1"))

    files = result["files"]
    assert set(files) == {"count", "bytes", "partial", "limit"}
    # Only the two real workspace files: nothing under the pruned dirs.
    assert files["count"] == 2, files
    assert files["bytes"] == 14, files
    assert files["partial"] is False
    assert files["limit"] == workspace_routes._FILE_STATS_MAX_ENTRIES


def test_summary_files_stats_stop_at_the_cap(tmp_path, monkeypatch):
    """The walk is bounded: hitting the entry cap stops it and says so
    (``partial=True``) instead of walking an arbitrarily large tree."""
    root = tmp_path / "ws-root"
    root.mkdir()
    for i in range(10):
        (root / f"f{i}.txt").write_bytes(b"z")

    _patch_registry_at(monkeypatch, root)
    _patch_summary_deps(monkeypatch, tmp_path)
    monkeypatch.setattr(workspace_routes, "_FILE_STATS_MAX_ENTRIES", 3)

    result = asyncio.run(workspace_routes.get_workspace_overview("ws-1"))

    files = result["files"]
    assert files["partial"] is True
    assert files["limit"] == 3
    assert files["count"] == 3, files


def test_summary_files_stats_fail_soft_on_missing_root(tmp_path, monkeypatch):
    """A missing/unreadable workspace root degrades to a partial zero count —
    the overview never 500s over a statistic."""
    _patch_registry(monkeypatch)  # root_path=/tmp/ws-root, which is not created
    _patch_summary_deps(monkeypatch, tmp_path)

    stats = workspace_routes._workspace_file_stats(str(tmp_path / "does-not-exist"))
    assert stats["count"] == 0
    assert stats["bytes"] == 0
    assert stats["partial"] is True

    result = asyncio.run(workspace_routes.get_workspace_overview("ws-1"))
    assert set(result["files"]) == {"count", "bytes", "partial", "limit"}


def test_summary_sessions_carry_their_workers_honestly(tmp_path, monkeypatch):
    """``sessions`` lists every session of the workspace (open and closed) and
    attaches each session's live workers.  The link is the WORKER's own
    ``session_id`` (the session record carries no worker reference), so a
    session with no live worker honestly reports ``workers: []`` and a worker
    naming no session is attached to none."""
    _patch_registry(monkeypatch)
    _patch_summary_deps(monkeypatch, tmp_path)
    monkeypatch.setattr(
        workspace_routes,
        "_collect_active_workers",
        lambda ws_id: [
            {"worker_name": "w1", "instance_id": 1, "status": "ready",
             "elapsed": 1.5, "session_id": "s1"},
            {"worker_name": "orphan", "instance_id": 1, "status": "ready",
             "elapsed": 0.1, "session_id": ""},
        ],
    )

    result = asyncio.run(workspace_routes.get_workspace_overview("ws-1"))

    by_id = {s["session_id"]: s for s in result["sessions"]}
    # ws-1 owns s1 (open) and s2 (closed); s3 belongs to another workspace.
    assert set(by_id) == {"s1", "s2"}
    assert by_id["s1"]["is_open"] is True
    assert [w["worker_name"] for w in by_id["s1"]["workers"]] == ["w1"]
    assert by_id["s2"]["workers"] == []
    assert by_id["s2"]["is_open"] is False
    # The unattributed worker is attached to no session, never guessed onto one.
    assert all(
        w["worker_name"] != "orphan"
        for s in result["sessions"]
        for w in s["workers"]
    )

    # containers_count is the count the overview already gathered.
    assert result["containers_count"] == result["containers_listed"]
    assert result["containers_count"] == len(UI_CONTAINERS)


def test_summary_kb_is_an_existence_check(tmp_path, monkeypatch):
    """``kb`` reports whether <vault>/workspaces/<id>/knowledge exists, with a
    note; nothing is walked and nothing is invented."""
    _patch_registry(monkeypatch)
    _patch_summary_deps(monkeypatch, tmp_path)

    kb_path = tmp_path / "workspaces" / "ws-1" / "knowledge"

    result = asyncio.run(workspace_routes.get_workspace_overview("ws-1"))
    assert set(result["kb"]) == {"present", "path", "note"}
    assert result["kb"]["present"] is False
    assert result["kb"]["path"] == str(kb_path)
    assert isinstance(result["kb"]["note"], str) and result["kb"]["note"]

    kb_path.mkdir(parents=True, exist_ok=True)
    again = asyncio.run(workspace_routes.get_workspace_overview("ws-1"))
    assert again["kb"]["present"] is True


def test_summary_unknown_workspace_404(monkeypatch):
    """Unregistered workspace id -> HTTP 404 before any other work."""
    _patch_registry(monkeypatch)  # get_workspace returns None for "nope"

    with pytest.raises(HTTPException) as exc:
        asyncio.run(workspace_routes.get_workspace_overview("nope"))
    assert exc.value.status_code == 404
    assert "nope" in str(exc.value.detail)
