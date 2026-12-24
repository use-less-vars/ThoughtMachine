"""Entry-map session grants through the git / filesystem / KB / credential gates.

The canonical session-grant shape is an ENTRY MAP (``{"read": "allow",
"write": "deny"}``).  ``level_satisfies`` / ``parse_permission`` are
SCALAR-ONLY and answer False for every mapping, so every gate that read a
grant with the legacy scalar reader over-refused a grant the entry policy
granted.  These tests pin the FIXED behaviour: an entry-map grant is decided
per ENTRY by ``evaluate_entry_policy``, an ``ask`` entry defers to the outer
ToolExecutor gate (never a hard deny), and the denial messages name the
GRANT-TYPED entry (``git:push``) and render an entry map as its readable
label (never a raw mapping).
"""

from pathlib import Path

import pytest

from tools.git_info_tool import GitReadTool
from tools.git_write_tool import GitWriteTool


class _RecordingManager:
    """Records every manager.exec() call; always succeeds."""

    def __init__(self):
        self.calls = []

    def exec(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        return {"status": "ok", "exit_code": 0, "stdout": "ok\n", "stderr": ""}


def _read_tool(effective, workspace_path=None, operation="status"):
    tool = GitReadTool(
        operation=operation,
        session_id="s",
        workspace_id="w",
        session_permissions={},  # non-None -> in-tool atomic gate active
    )
    tool.effective_permissions = effective
    if workspace_path is not None:
        tool._resolved_workspace_path = str(workspace_path)
    return tool


def _write_tool(effective, **kwargs):
    params = {"operation": "commit", "message": "agent commit"}
    params.update(kwargs)
    tool = GitWriteTool(**params)
    tool.session_permissions = {}
    tool.effective_permissions = effective
    return tool


# ─────────────────────────────────────────────────────────────────────────────
# 1. GitReadTool container gate: entry-map grants
# ─────────────────────────────────────────────────────────────────────────────
class TestGitReadContainerGateEntryMap:
    def test_git_read_entry_allow_passes_and_reaches_manager(self, tmp_path):
        # Was FAIL-CLOSED-WRONG: level_satisfies(git, read, {mapping}) is
        # False, so this granted read was refused.
        manager = _RecordingManager()
        tool = _read_tool({"git": {"read": "allow", "push": "deny"}}, tmp_path)
        exit_code, stdout, _stderr = tool._exec_container_raw(
            tmp_path, ["status"], manager=manager
        )
        assert exit_code == 0
        assert stdout.startswith("ok")
        assert len(manager.calls) == 1
        assert manager.calls[0][0][0] == "git"

    def test_git_read_entry_deny_raises_naming_the_entry(self):
        tool = _read_tool({"git": {"read": "deny", "push": "allow"}})
        with pytest.raises(PermissionError) as excinfo:
            tool._exec_container_raw(Path("."), ["status"], manager=_RecordingManager())
        assert str(excinfo.value) == (
            "Permission denied: git:read required for this operation"
        )

    def test_git_read_entry_ask_defers_to_the_outer_gate(self, tmp_path):
        # 'ask' must NOT be hard-denied in-tool: the prompt belongs to the
        # outer ToolExecutor gate.  No PermissionError, the exec is reached.
        manager = _RecordingManager()
        tool = _read_tool({"git": {"read": "ask", "push": "deny"}}, tmp_path)
        exit_code, _stdout, _stderr = tool._exec_container_raw(
            tmp_path, ["status"], manager=manager
        )
        assert exit_code == 0
        assert len(manager.calls) == 1

    def test_git_requirement_names_the_entry_not_the_scalar_level(self):
        assert _read_tool({"git": {"read": "allow"}})._git_requirement() == "git:read"
        # Legacy scalar spelling is preserved byte-identically.
        assert _read_tool({"git": "write"})._git_requirement() == "git:read"
        assert _read_tool({"git": "ask"})._git_requirement() is None
        assert _read_tool({"git": {"read": "ask"}})._git_requirement() is None


# ─────────────────────────────────────────────────────────────────────────────
# 2. GitWriteTool: the write verbs spend their OWN entry
# ─────────────────────────────────────────────────────────────────────────────
class TestGitWriteRequiredEntry:
    def test_push_spends_push(self):
        tool = _write_tool({"git": {"push": "allow"}}, operation="push")
        assert tool._git_requirement() == "git:push"

    def test_commit_spends_commit_on_feature_branches(self):
        # OP-SPECIFIC gate: a plain commit declares the NARROWER entry -- the
        # branch-type decision is made tool-side at execute() time, so the
        # outer gate must not demand the any-branch entry (that would deny a
        # ``write_on_feature_branch`` session the commit it WAS granted).
        tool = _write_tool({"git": {"commit_on_feature_branches": "allow"}})
        assert tool._git_requirement() == "git:commit_on_feature_branches"

    @pytest.mark.parametrize("op", ["branch_delete", "worktree_remove"])
    def test_destructive_ops_spend_commit_all_branches(self, op):
        # Deleting a ref / removing a worktree destroys state a feature-branch
        # commit grant does not cover: these ops spend the STRONGER entry.
        tool = _write_tool({"git": {"commit_all_branches": "allow"}}, operation=op)
        assert tool._git_requirement() == "git:commit_all_branches"

    def test_commit_with_expected_branch_spends_the_feature_branch_entry(self):
        tool = _write_tool(
            {"git": {"commit_on_feature_branches": "allow"}},
            expected_branch="feat/x",
        )
        assert tool._git_requirement() == "git:commit_on_feature_branches"

    def test_push_denied_when_only_commit_entries_are_granted(self):
        # Was FAIL-CLOSED-WRONG: the retired scalar ``git:write`` entry name
        # pinned EVERY write verb to commit_on_feature_branches, so a push
        # authorised by a commit entry it never grants.
        tool = _write_tool(
            {
                "git": {
                    "read": "allow",
                    "commit_on_feature_branches": "allow",
                    "push": "deny",
                }
            },
            operation="push",
        )
        with pytest.raises(PermissionError) as excinfo:
            tool._exec_container_raw(
                Path("."), ["push", "origin", "dev"], manager=_RecordingManager()
            )
        assert str(excinfo.value) == (
            "Permission denied: git:push required for this operation"
        )

    def test_push_allowed_when_push_entry_is_granted(self, tmp_path):
        manager = _RecordingManager()
        tool = _write_tool(
            {"git": {"push": "allow", "commit_on_feature_branches": "deny"}},
            operation="push",
        )
        tool._resolved_workspace_path = str(tmp_path)
        exit_code, _stdout, _stderr = tool._exec_container_raw(
            tmp_path, ["push", "origin", "dev"], manager=manager
        )
        assert exit_code == 0
        assert manager.calls[0][0][-3:] == ["push", "origin", "dev"]

    def test_push_entry_ask_defers(self):
        tool = _write_tool({"git": {"push": "ask"}}, operation="push")
        assert tool._git_requirement() is None


# ─────────────────────────────────────────────────────────────────────────────
# 3. filesystem entry-map gate (git read binding)
# ─────────────────────────────────────────────────────────────────────────────
class TestFilesystemEntryMapGate:
    def test_entry_map_read_allow_is_read_capable(self):
        tool = _read_tool({"filesystem": {"read": "allow", "write": "allow"}})
        assert tool._filesystem_read_allowed() is True

    def test_entry_map_read_deny_refuses_with_a_readable_label(self):
        tool = _read_tool({"filesystem": {"read": "deny", "write": "allow"}})
        assert tool._filesystem_read_allowed() is False
        assert tool._filesystem_read_gate_error() == (
            "Error: git:read requires filesystem:read; "
            "this session has filesystem:read:deny, write:allow"
        )

    def test_entry_map_read_ask_is_read_capable(self):
        tool = _read_tool({"filesystem": {"read": "ask", "write": "deny"}})
        assert tool._filesystem_read_allowed() is True

    def test_scalar_labels_are_unchanged(self):
        tool = _read_tool({"filesystem": "banned"})
        assert tool._filesystem_read_allowed() is False
        assert tool._filesystem_read_gate_error() == (
            "Error: git:read requires filesystem:read; this session has filesystem:banned"
        )

    def test_entry_map_granted_read_reaches_the_manager(self, tmp_path):
        manager = _RecordingManager()
        tool = _read_tool(
            {
                "git": {"read": "allow"},
                "filesystem": {"read": "allow", "write": "deny"},
            },
            tmp_path,
        )
        exit_code, _stdout, _stderr = tool._exec_container_raw(
            tmp_path, ["status"], manager=manager
        )
        assert exit_code == 0
        assert len(manager.calls) == 1


# ─────────────────────────────────────────────────────────────────────────────
# 4. KnowledgeBaseTool workspace-scope filesystem gate (entry maps)
# ─────────────────────────────────────────────────────────────────────────────
class TestKnowledgeBaseWorkspaceGateEntryMap:
    """The workspace-scope KB gate reads an entry-map `filesystem` grant.

    Was FAIL-CLOSED-WRONG: ``level_satisfies(filesystem, read, {mapping})``
    answers False for every mapping, so an entry-map session could neither
    read nor write its own workspace knowledge base.
    """

    DOMAIN = "test_notes"
    REL_PATH = "personal/test_notes.md"

    def _write_domain(self, tmp_path):
        path = (
            tmp_path / ".thoughtmachine" / "knowledge" / self.REL_PATH
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "# Notes\n\n## Alpha\n\nalpha body\n", encoding="utf-8"
        )
        return path

    def _run(self, tmp_path, filesystem, **kwargs):
        from tools.knowledge_base import KnowledgeBaseTool

        params = {
            "workspace_path": str(tmp_path),
            "effective_permissions": {"filesystem": filesystem},
            "domain": self.DOMAIN,
            "scope": "workspace",
        }
        params.update(kwargs)
        return KnowledgeBaseTool(**params).execute()

    def test_entry_map_read_allow_is_not_refused(self, tmp_path):
        self._write_domain(tmp_path)
        result = self._run(
            tmp_path, {"read": "allow", "write": "deny"}, mode="read"
        )
        assert "requires filesystem:" not in result
        assert "alpha body" in result

    def test_entry_map_write_deny_names_the_entry_policy(self, tmp_path):
        self._write_domain(tmp_path)
        import json

        result = self._run(
            tmp_path,
            {"read": "deny", "write": "deny"},
            mode="append",
            entry=self.REL_PATH,
            section="Beta",
            new_content="beta body",
        )
        # The label is the LEVEL the entry map spells (both entries denied ->
        # ``banned``), never a raw mapping.
        assert json.loads(result) == {
            "error": (
                "Error: workspace KB requires filesystem:write; "
                "this session has filesystem:banned"
            )
        }

    def test_entry_map_write_allow_passes(self, tmp_path):
        # create_domain is a write mode: with write allowed the gate lets the
        # write through and the domain file really lands on disk.
        result = self._run(
            tmp_path, {"read": "deny", "write": "allow"}, mode="create_domain",
            domain="fresh_notes",
        )
        assert "requires filesystem:" not in result
        created = (
            tmp_path / ".thoughtmachine" / "knowledge" / "personal"
            / "fresh_notes.md"
        )
        assert created.exists(), result

    def test_scalar_denial_message_is_unchanged(self, tmp_path):
        self._write_domain(tmp_path)
        import json

        result = self._run(
            tmp_path,
            "read",
            mode="append",
            entry=self.REL_PATH,
            section="Beta",
            new_content="x",
        )
        assert json.loads(result) == {
            "error": (
                "Error: workspace KB requires filesystem:write; "
                "this session has filesystem:read"
            )
        }


# ─────────────────────────────────────────────────────────────────────────────
# 5. host_port credential_ref: the credential grain's `use` entry
# ─────────────────────────────────────────────────────────────────────────────
class TestCredentialRefEntryMap:
    @pytest.fixture(autouse=True)
    def _host_ready(self, tmp_path, monkeypatch):
        """Seed a workspace that allows host resources (vault root -> tmp)."""
        import json

        monkeypatch.setenv("THOUGHTMACHINE_VAULT_ROOT", str(tmp_path))
        cfg = tmp_path / "workspaces" / "w" / "config.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(
            json.dumps({"allow_host_resources": True, "root": str(tmp_path)}),
            encoding="utf-8",
        )
        # A REAL vault credential entry, so the only thing under test is the
        # credential GRAIN check (the port resolves the ref AFTER it passes).
        cred = tmp_path / "credentials" / "w" / "MY_API_TOKEN"
        cred.parent.mkdir(parents=True, exist_ok=True)
        cred.write_text("credential_value_do_not_leak\n", encoding="utf-8")

    def _preflight(self, tmp_path, credential_grant):
        from thoughtmachine.host_port import _preflight

        return _preflight(
            ["echo", "x"],
            workspace_id="w",
            session_id="s",
            grain="host_bash",
            shell=False,
            timeout=5.0,
            cwd=tmp_path,
            env={},
            credential_inject=False,
            client_type="agent",
            effective_permissions={
                "host_bash": "allow",
                "credential": credential_grant,
            },
            audit_dir=tmp_path,
            credential_ref="MY_API_TOKEN",
        )

    def test_entry_map_use_allow_is_accepted(self, tmp_path):
        prepared = self._preflight(tmp_path, {"use": "allow"})
        assert prepared is not None

    @pytest.mark.parametrize(
        "grant, label",
        [
            ({"use": "deny"}, "banned"),
            # An entry map renders as the LEVEL it spells; an entry whose policy
            # is 'ask' has no scalar level spelling, so it renders as
            # ``entry:policy`` -- ``use:ask`` -- never as a bare "ask" and never
            # as a raw mapping.
            ({"use": "ask"}, "use:ask"),
        ],
    )
    def test_entry_map_without_use_allow_is_refused_with_a_label(
        self, tmp_path, grant, label
    ):
        with pytest.raises(PermissionError) as excinfo:
            self._preflight(tmp_path, grant)
        assert str(excinfo.value) == (
            f"credential_ref 'MY_API_TOKEN' is refused: the effective grant for "
            f"grain 'credential' is {label!r} but this port requires 'use' "
            "(an 'ask' policy has nowhere to go: the port cannot prompt)"
        )


    def test_legacy_scalar_use_allow_is_accepted(self, tmp_path):
        prepared = self._preflight(tmp_path, "use")
        assert prepared is not None

    def test_missing_credential_key_refuses_as_banned(self, tmp_path):
        from thoughtmachine.host_port import _preflight

        with pytest.raises(PermissionError) as excinfo:
            _preflight(
                ["echo", "x"],
                workspace_id="w",
                session_id="s",
                grain="host_bash",
                shell=False,
                timeout=5.0,
                cwd=tmp_path,
                env={},
                credential_inject=False,
                client_type="agent",
                effective_permissions={"host_bash": "allow"},
                audit_dir=tmp_path,
                credential_ref="MY_API_TOKEN",
            )
        assert str(excinfo.value) == (
            "credential_ref 'MY_API_TOKEN' is refused: the effective grant for "
            "grain 'credential' is 'banned' but this port requires 'use' "
            "(an 'ask' policy has nowhere to go: the port cannot prompt)"
        )
