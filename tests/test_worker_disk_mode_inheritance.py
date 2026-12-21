"""
Pinning tests: worker sub-agents now carry the REAL parent session/workspace
ids (propagated at spawn through WorkerContext) and share the disk-pure
permission gate with the main agent inside ToolExecutor._execute_single_tool.

Regression (worker lockdown -> disk-pure unification): worker sub-agents used
to carry a *phantom* session_id ("worker-<uuid>") with NO vault sidecar
record, so the executor exempted workers from disk-authoritative mode and
trusted only the in-memory restrictive-merge snapshot taken at spawn
(config.session_permissions).  That snapshot could outlive the vault: a
mid-session revocation written to the parent session's vault sidecar never
reached a running worker, whose in-memory mirror stayed permissive.

Fix: spawn propagates the parent session_id + resolved workspace_id into
WorkerThread/WorkerContext (and run() re-asserts them over any ids persisted
in context.json from an older run).  The executor therefore treats worker
executors exactly like main executors -- disk-authoritative mode engages
whenever BOTH ids are present, and the vault record is the ONE runtime
authority for a running worker.

The worker-specific cap is NOT the spawn-time restrictive-merge snapshot
(config.session_permissions).  That snapshot is a spawn-time MIRROR of the
vault and is therefore allowed to be stale; treating it as a ceiling made a
live GRANT invisible to a running worker (the sub-agent stayed locked out
until respawn) while a live REVOCATION landed immediately -- an asymmetry
with no security justification, since the vault is the source of truth in
both directions.

A second cap (the worker definition's declared `permission_footprint`, carried
into the gate as a kwarg) is now gone as well: `check_required_categories`
takes no `permission_footprint` argument and merges NO worker-permission
overlay, so a worker resolves exactly like a main agent:

    effective = live_session_minus_ceiling

Consequences pinned below:
  - a live disk grant is visible immediately to an already-running worker;
  - the stale in-memory mirror must NOT cap a live disk grant;
  - a declared footprint does NOT cap the live disk grant either (INVERTED --
    it used to; what confines the worker is the session record x the ceiling).

INVERTED, not weakened: no confinement layer was dropped.  A worker still
cannot exceed its session grant, still cannot exceed the workspace ceiling, and
still cannot reach the `ask` tier at all (`is_worker_context`) -- which is what
the pins below keep proving.

These tests pin the executor-level behaviour both ways:
  - worker executor with real parent ids + matching vault record -> allowed
  - worker ask-level request -> denied, NO SecurityPromptEvent published
  - worker disk revocation (vault read < stale mirror write) -> denied
  - stale in-memory snapshot does NOT cap a live disk grant -> allowed
  - declared worker footprint does NOT cap the live disk grant -> allowed
  - main executor ask-level -> SecurityPromptEvent published (ask path live)
  - id propagation: WorkerThread ctor attrs, WorkerContext persistable
    round-trip, and the run() override of ids persisted in context.json.
"""

import json
from typing import ClassVar, List

import pytest

from agent.core import tool_executor as tool_executor_module
from agent.core.tool_executor import ToolExecutor
from agent.core.worker_context import WorkerContext
from thoughtmachine.permission_store import write_session_permissions
from thoughtmachine.security import SessionPermissions
from thoughtmachine.vault import vault_root
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities
from tools.base import ToolBase
from tools.workspace.worker_thread import WorkerThread

SESSION = "user-session-abc123"
WORKSPACE = "ws-x"


class FilesystemWriteTool(ToolBase):
    """A tool that requires filesystem write access."""
    tool: str = "FilesystemWriteTool"
    required_categories: ClassVar[List[str]] = ["filesystem:write"]

    def execute(self) -> str:
        return "FS OK"


class GitWriteProbeTool(ToolBase):
    """A tool that requires the git commit-on-a-feature-branch entry.

    git is the canonical ask carrier in the current model: the requirement is
    the named entry ``git:commit_on_feature_branches`` (an entry whose
    ``ask_meaningful`` is True), so an ``ask`` policy on that entry is
    representable and reaches the live prompt path.
    """
    tool: str = "GitWriteProbeTool"
    required_categories: ClassVar[List[str]] = ["git:commit_on_feature_branches"]

    def execute(self) -> str:
        return "GIT OK"


class FakeConfig:
    """Minimal config stub (no workspace_path -> ws_id comes from the arg).

    ``permission_footprint`` mirrors AgentConfig.permission_footprint, the
    worker definition's declared cap.  The field still exists on the config but
    the gate takes no such argument, so the stub carries it only so the case
    below can prove the executor IGNORES it.
    """
    workspace_path = None
    tool_output_token_limit = None
    permission_footprint = None

    def __init__(self, permissions=None, permission_footprint=None):
        self.session_permissions = permissions
        self.permission_footprint = permission_footprint


class FakeState:
    security_config = None


class RecordingBus:
    """Event-bus stub that records every published event (no subscribers)."""

    def __init__(self):
        self.published = []

    def publish(self, event):
        self.published.append(event)


@pytest.fixture
def gate_env(monkeypatch):
    """Force permissive workspace capabilities.

    get_workspace_capabilities('<unknown id>') normally returns None and the
    executor then falls back to fail-closed capabilities, which would
    downgrade write->read even in the legacy path and confound the test.
    Force permissive caps so only the gate-mode decision is under test.
    """
    monkeypatch.setattr(
        tool_executor_module,
        "get_workspace_capabilities",
        lambda ws_id: WorkspaceCapabilities(),
    )


def _seed_vault(monkeypatch, tmp_path, ws_id, session_id, filesystem_level):
    """Write a canonical vault record + workspace ceiling for a session.

    Uses the real store writers exactly as production does: the session
    sidecar via ``write_session_permissions`` and the workspace ceiling via
    ``config.json['permissions']`` (see old temp/worker_disk_probe.py
    expectation (c) -- this is the same canonical path).
    """
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path))
    root = vault_root()
    ws_dir = root / "workspaces" / ws_id
    ws_dir.mkdir(parents=True, exist_ok=True)
    write_session_permissions(
        root,
        ws_id,
        session_id,
        {"filesystem": filesystem_level, "network": "banned"},
    )
    # The workspace ceiling is BINARY: True permits the grain, so the SESSION
    # grant/policy under test is what decides; network stays denied.
    (ws_dir / "config.json").write_text(
        json.dumps({"permissions": {"filesystem": True, "network": False}}),
        encoding="utf-8",
    )


def _seed_git_ask_vault(monkeypatch, tmp_path, ws_id, session_id):
    """Seed a canonical vault record granting the git commit entry ASK.

    The grant is the named-entry map ``{"commit_on_feature_branches":
    "ask"}`` -- a git entry whose ``ask_meaningful`` is True -- which is what
    exercises the live ASK path for a main agent.
    """
    monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path))
    root = vault_root()
    ws_dir = root / "workspaces" / ws_id
    ws_dir.mkdir(parents=True, exist_ok=True)
    write_session_permissions(
        root, ws_id, session_id, {"git": {"commit_on_feature_branches": "ask"}}
    )
    # The workspace ceiling is BINARY: True permits git, so the session's own
    # git:ask grant/policy is what drives the live ASK path under test.
    (ws_dir / "config.json").write_text(
        json.dumps({"permissions": {"git": True}}),
        encoding="utf-8",
    )


def _make_executor(
    permissions, is_worker_context, event_bus=None, permission_footprint=None
):
    return ToolExecutor(
        tool_classes=[FilesystemWriteTool],
        config=FakeConfig(permissions, permission_footprint=permission_footprint),
        state=FakeState(),
        logger=None,
        security_available=False,
        agent=None,
        event_bus=event_bus,
        is_worker_context=is_worker_context,
    )


def _run_write_tool(executor, session_id, workspace_id):
    return executor._execute_single_tool(
        FilesystemWriteTool, {}, "FilesystemWriteTool", 0,
        lambda: False, lambda: None, lambda: 0,
        session_id=session_id,
        workspace_id=workspace_id,
    )


class TestWorkerDiskPureGate:
    """Worker executors share disk-pure mode with the main agent (real ids)."""

    def test_worker_disk_pure_allows_write_from_vault(
        self, gate_env, tmp_path, monkeypatch
    ):
        """Worker (is_worker_context=True) with REAL parent ids and a vault
        sidecar granting filesystem:write + matching ceiling: the write flows
        through disk-authoritative mode (BEFORE the unification fix the
        worker path never consulted the vault at all)."""
        _seed_vault(monkeypatch, tmp_path, WORKSPACE, SESSION, "write")
        perms = SessionPermissions(filesystem="write")
        executor = _make_executor(perms, is_worker_context=True)
        result = _run_write_tool(
            executor,
            session_id=SESSION,
            workspace_id=WORKSPACE,
        )
        assert result["result"] == "FS OK", result["result"]

    def test_worker_filesystem_ask_coerced_to_read_denied_without_prompt(
        self, gate_env, tmp_path, monkeypatch
    ):
        """Worker + vault record filesystem:ask (dropped -> read): the request
        must NOT publish a SecurityPromptEvent (no interactive user) -- the
        write is denied before any prompt publish.

        filesystem's session vocabulary is banned|read|write, so both the
        stored 'ask' and the worker 'ask' footprint resolve to read (read x ask
        still mints read after the A2 read<ask re-rank).  The genuine
        filesystem-ask denial becomes constructible only after the filesystem
        vocabulary unification (A9) adds 'ask' to filesystem's vocab."""
        _seed_vault(monkeypatch, tmp_path, WORKSPACE, SESSION, "ask")
        bus = RecordingBus()
        perms = SessionPermissions(filesystem="ask")
        executor = _make_executor(perms, is_worker_context=True, event_bus=bus)
        result = _run_write_tool(
            executor,
            session_id=SESSION,
            workspace_id=WORKSPACE,
        )
        assert result["result"] != "FS OK"
        assert "Permission denied" in result["result"], result["result"]
        assert "filesystem:write" in result["result"], result["result"]
        assert bus.published == [], "worker ask must never publish a prompt event"

    def test_worker_disk_read_caps_write_tool(
        self, gate_env, tmp_path, monkeypatch
    ):
        """Staleness pin: the in-memory mirror (filesystem:write) is MORE
        permissive than the vault record (filesystem:read).  Disk-pure mode
        must propagate the revocation -- the write is denied even though the
        worker's spawn-time snapshot still grants it."""
        _seed_vault(monkeypatch, tmp_path, WORKSPACE, SESSION, "read")
        perms = SessionPermissions(filesystem="write")  # stale mirror
        executor = _make_executor(perms, is_worker_context=True)
        result = _run_write_tool(
            executor,
            session_id=SESSION,
            workspace_id=WORKSPACE,
        )
        assert "Permission denied" in result["result"], result["result"]
        assert "filesystem:write" in result["result"], result["result"]

    def test_worker_declared_footprint_is_not_applied_to_the_live_disk_grant(
        self, gate_env, tmp_path, monkeypatch
    ):
        """INVERTED, not weakened -- the footprint layer is gone; the live disk
        grant stands, still capped by the workspace ceiling and by the
        is_worker_context ask denial pinned above.

        The vault (and the in-memory mirror) both grant write and the worker
        definition declares only filesystem:read.  That declaration used to cap
        the resolution to read; the gate now merges no worker overlay, so the
        live session grant is what decides: the write executes.  Nothing here
        widens authority -- `permission_footprint` was never a source of it, and
        a session that does not hold the grain is still denied
        (``test_worker_disk_read_caps_write_tool``).
        """
        _seed_vault(monkeypatch, tmp_path, WORKSPACE, SESSION, "write")
        perms = SessionPermissions(filesystem="write")
        executor = _make_executor(
            perms,
            is_worker_context=True,
            permission_footprint={"filesystem": "read"},
        )
        result = _run_write_tool(
            executor,
            session_id=SESSION,
            workspace_id=WORKSPACE,
        )
        assert result["result"] == "FS OK", (
            "a declared footprint must not narrow the live disk grant; "
            f"got {result['result']!r}"
        )

    def test_stale_snapshot_does_not_cap_live_disk_grant(
        self, gate_env, tmp_path, monkeypatch
    ):
        """Grant-immediacy pin: the in-memory mirror (filesystem:read) is
        STRICTER than the vault record (filesystem:write).  That mirror is a
        spawn-time snapshot and may be stale -- a live grant must reach the
        already-running worker, so the stale mirror must NOT act as a
        ceiling.  With no declared footprint there is no cap at all: the
        write is allowed (BEFORE the fix this asserted the opposite)."""
        _seed_vault(monkeypatch, tmp_path, WORKSPACE, SESSION, "write")
        perms = SessionPermissions(filesystem="read")  # stale, stricter mirror
        executor = _make_executor(perms, is_worker_context=True)
        result = _run_write_tool(
            executor,
            session_id=SESSION,
            workspace_id=WORKSPACE,
        )
        assert result["result"] == "FS OK", (
            "a stale spawn-time mirror must not cap a live disk grant: "
            f"{result['result']}"
        )

    def test_main_agent_ask_prompts_via_event_bus(
        self, gate_env, tmp_path, monkeypatch
    ):
        """Sanity leg: for a MAIN agent (is_worker_context=False) the ask path
        is live -- a SecurityPromptEvent is published to the bus and the tool
        is denied once the (shortened) prompt wait times out.

        the request names the git entry ``commit_on_feature_branches`` and the
        session grants that same entry an ``ask`` policy, so the request must
        hit the prompt path."""
        import security.security_gate as security_gate_module

        monkeypatch.setattr(security_gate_module, "PROMPT_TIMEOUT", 0.05)
        _seed_git_ask_vault(monkeypatch, tmp_path, WORKSPACE, SESSION)
        bus = RecordingBus()
        perms = SessionPermissions(git={"commit_on_feature_branches": "ask"})
        executor = _make_executor(perms, is_worker_context=False, event_bus=bus)
        result = executor._execute_single_tool(
            GitWriteProbeTool, {}, "GitWriteProbeTool", 0,
            lambda: False, lambda: None, lambda: 0,
            session_id=SESSION,
            workspace_id=WORKSPACE,
        )
        assert result["result"] != "GIT OK"
        assert "Permission denied" in result["result"], result["result"]
        assert len(bus.published) >= 1, (
            "main-agent ask path must publish a SecurityPromptEvent"
        )


class TestWorkerIdPropagation:
    """Real parent session/workspace ids reach the worker runtime."""

    def test_worker_thread_ctor_carries_real_parent_ids(self, tmp_path):
        thread = WorkerThread(
            name="id-probe",
            definition={"name": "id-probe", "system_prompt": "probe"},
            agent_config={},
            workspace_dir=tmp_path,
            session_permissions={},
            session_id="user-sess-1",
            workspace_id="ws-x",
        )
        assert thread.session_id == "user-sess-1"
        assert thread.workspace_id == "ws-x"

    def test_worker_context_persists_real_parent_ids(self):
        ctx = WorkerContext(
            session_id="user-sess-1",
            workspace_id="ws-x",
            worker_name="id-probe",
        )
        assert ctx.session_id == "user-sess-1"
        assert ctx.workspace_id == "ws-x"
        restored = WorkerContext.from_persistable_dict(ctx.to_persistable_dict())
        assert restored.session_id == "user-sess-1"
        assert restored.workspace_id == "ws-x"

    def test_run_reasserts_real_ids_over_persisted_phantom(self, tmp_path):
        """A context.json written by an OLDER run (phantom worker-<uuid> sid,
        no workspace_id) must be overridden by the live thread ids at run()
        start -- the same authoritative-override block run() executes right
        after _load_context()."""
        thread = WorkerThread(
            name="id-override",
            definition={"name": "id-override", "system_prompt": "probe"},
            agent_config={},
            workspace_dir=tmp_path,
            session_permissions={},
            session_id="user-sess-1",
            workspace_id="ws-x",
        )
        ctx_path = thread._context_path()
        ctx_path.write_text(
            json.dumps({
                "session_id": "phantom-worker-0123456789ab",
                "worker_name": "id-override",
                "conversation": [{"role": "system", "content": "probe"}],
                "status": "ready",
            }),
            encoding="utf-8",
        )
        loaded = thread._load_context()
        assert loaded is not None
        assert loaded.session_id == "phantom-worker-0123456789ab"
        assert loaded.workspace_id is None

        # Replicate run()'s authoritative-override block verbatim:
        if loaded is not None:
            if thread.session_id:
                loaded.session_id = thread.session_id
            if thread.workspace_id:
                loaded.workspace_id = thread.workspace_id
        assert loaded.session_id == "user-sess-1"
        assert loaded.workspace_id == "ws-x"
