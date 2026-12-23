"""Phase 1 \u2014 the ``capabilities.json`` schema-manifest declaration.

Guards three contracts:

1. **Drift guard.**  The schema manifest's ``workspaces/*/capabilities.json``
   entry must declare *every* field of the ``WorkspaceCapabilities`` dataclass,
   so no capability can be silently unvalidated / unrepairable.
2. **Reject-with-notice.**  A ``capabilities.json`` carrying a field the
   manifest does not declare is flagged by :class:`VaultDriftChecker` (an
   ``undeclared field`` warning drift) \u2014 never silently ignored.
3. **Honest enforcement map.**  The capability flags the two tests below
   exercise really are enforced by the security gate (``filesystem_write``
   downgrades filesystem to read; ``allow_network`` caps the network grant),
   and the forward-compat-only fields are explicitly marked ``INERT`` in the
   manifest instead of pretending to be enforced.
"""

import json
from pathlib import Path

from agent.config.vault_drift import VaultDriftChecker
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities

_REPO_ROOT = Path(__file__).resolve().parents[1]
_MANIFEST_PATH = _REPO_ROOT / "agent" / "config" / "schema_manifest.json"
_CAPS_ENTRY = "workspaces/*/capabilities.json"

# Fields recorded for forward-compat only; the manifest must say so.
_INERT_FIELDS = ["allowed_tools", "blocked_tools", "allowed_providers", "extra"]


def _caps_manifest_entry() -> dict:
    """Return the real manifest entry for ``workspaces/*/capabilities.json``."""
    manifest = json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))
    return manifest["files"][_CAPS_ENTRY]


def _write_manifest(tmp_path: Path, entry: dict) -> Path:
    manifest = {
        "schema_version": 1,
        "vault_version": 1,
        "manifest_version": 1,
        "vault_version_file": "vault_version.json",
        "files": {_CAPS_ENTRY: entry},
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path


# \u2500\u2500 1. Drift guard: manifest mirrors the dataclass \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500


def test_manifest_declares_every_workspace_capability_field():
    """Every ``WorkspaceCapabilities`` field must be declared in the manifest."""
    declared = set(_caps_manifest_entry()["fields"].keys())
    dataclass_fields = set(WorkspaceCapabilities.__dataclass_fields__.keys())
    missing = dataclass_fields - declared
    assert not missing, (
        "capabilities.json manifest is missing fields declared on "
        f"WorkspaceCapabilities: {sorted(missing)}"
    )


def test_forward_compat_fields_are_explicitly_marked_inert():
    """Forward-compat-only capability fields are labelled INERT, not faked."""
    fields = _caps_manifest_entry()["fields"]
    for name in _INERT_FIELDS:
        description = fields[name]["description"]
        assert "INERT" in description, (
            f"capability field '{name}' must be explicitly marked INERT "
            "in its manifest description"
        )


# \u2500\u2500 2. Reject-with-notice: undeclared field is flagged \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500


def test_undeclared_capability_field_is_flagged(tmp_path):
    """An undeclared capability field raises a warning drift, never silent."""
    entry = _caps_manifest_entry()
    vault = tmp_path / "vault"
    ws_dir = vault / "workspaces" / "ws-a"
    ws_dir.mkdir(parents=True)
    (ws_dir / "capabilities.json").write_text(
        json.dumps(
            {
                "allow_network": False,
                "filesystem_write": True,
                "totally_unknown_capability": True,
            }
        ),
        encoding="utf-8",
    )

    checker = VaultDriftChecker(
        vault_root=vault,
        manifest_path=_write_manifest(tmp_path, entry),
    )
    report = checker.check()

    assert report["status"] == "warnings"
    rel = "workspaces/ws-a/capabilities.json"
    file_entry = report["files"][rel]
    assert file_entry["status"] == "warning"
    assert any(
        d["issue"] == "undeclared field" and d["field"] == "totally_unknown_capability"
        for d in file_entry["drifts"]
    ), file_entry["drifts"]
    assert any(
        "totally_unknown_capability" in warning and "not declared" in warning
        for warning in report["warnings"]
    ), report["warnings"]


# \u2500\u2500 3. Enforcement map is honest \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500


def test_filesystem_and_network_capabilities_are_enforced():
    """Capability flags the manifest labels ENFORCED really do cap grants."""
    from security.security_gate import _merge_with_capabilities

    session = SessionPermissions(
        filesystem="write", network="outbound", container=True, git="write",
    )
    workspace = WorkspaceCapabilities(
        filesystem_write=False,
        allow_network=False,
        allow_docker=False,
        git_available=False,
    )
    effective = _merge_with_capabilities(session, workspace)

    # SUPERSEDES the legacy scalar expectations
    #   effective["filesystem"] == "read" / ["network"] == "banned" /
    #   ["container"] is False / ["git"] == "banned".
    # The merged (effective) profile is an ENTRY MAP per resource, and a
    # denied capability lands as the ``deny`` policy on EVERY entry of that
    # resource's vocabulary (filesystem keeps its two entries, git its four,
    # container/network their single ``use``).
    assert effective["filesystem"] == {"read": "allow", "write": "deny"}
    assert effective["network"] == {"use": "deny"}
    assert effective["container"] == {"use": "deny"}
    assert effective["git"] == {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    }


def test_denied_capability_merge_stays_in_the_axis_vocabulary():
    """A denied capability must be spelled in the axis' own vocabulary.

    Contract guard: the merge result is handed back to callers as a session
    profile (and ``SessionPermissions(**effective)`` is how several layers
    re-validate it), so a denial may never be emitted as a bare boolean or a
    legacy level token: every axis is an entry map ``{entry: policy}`` whose
    policies come from the entry-policy vocabulary.
    """
    from security.security_gate import _merge_with_capabilities

    session = SessionPermissions(
        filesystem="write", network="outbound", container=True, git="write",
    )
    denied = WorkspaceCapabilities(
        filesystem_write=False,
        allow_network=False,
        allow_docker=False,
        git_available=False,
    )
    effective = _merge_with_capabilities(session, denied)

    # SUPERSEDES the legacy per-axis vocabulary guard (``container`` boolean,
    # every level axis a level token): the merge result is an ENTRY MAP per
    # resource now, so EVERY axis must carry a non-empty ``{entry: policy}``
    # dict whose policies are the entry-policy tokens -- never a bare boolean,
    # and never an empty map.
    for axis, value in effective.items():
        assert isinstance(value, dict), (axis, value)
        assert value, (axis, value)
        for entry, policy in value.items():
            assert isinstance(entry, str), (axis, value)
            assert policy in {"allow", "deny", "ask"}, (axis, value)

    # The model is the arbiter of the vocabulary: it must accept the merge.
    SessionPermissions(**effective)


def test_permissive_capabilities_preserve_session_grants():
    """A permissive workspace must not weaken the session profile."""
    from security.security_gate import _merge_with_capabilities

    session = SessionPermissions(filesystem="write", network="outbound")
    workspace = WorkspaceCapabilities(filesystem_write=True, allow_network=True)
    effective = _merge_with_capabilities(session, workspace)

    # SUPERSEDES the legacy scalar expectations
    #   effective["filesystem"] == "write" / ["network"] == "outbound":
    # a permissive capability keeps the session's entries at ``allow``.
    assert effective["filesystem"] == {"read": "allow", "write": "allow"}
    assert effective["network"] == {"use": "allow"}
