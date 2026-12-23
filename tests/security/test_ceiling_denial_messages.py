"""
Ceiling-caused gate denials name the ceiling and the requirement.

Entry-policy era (slice N+1): every effective profile value is an ENTRY MAP
``{resource: {entry: policy}}`` and the requirement spelling is
``<resource>:<entry>``.  When a ``check_required_categories`` denial is CAUSED
by the workspace-permission ceiling (the ``workspace_permissions`` layer), the
returned message names the ceiling and carries a ``(workspace ceiling: <label>)``
suffix so the user understands the session grant alone would have allowed the
tool.  All other denials keep the entry-policy session text.

Mechanism under test: ``get_effective_permissions`` returns a plain-dict
subclass (``_CeilingAnnotatedDict``) carrying ``_ceiling_annotations``
{resource: {"pre": <pre-ceiling ENTRY MAP>, "level": <label>}} for exactly the
resources the ceiling restricted; ``check_required_categories`` attributes the
denial to the ceiling only when the pre-ceiling entry map would have satisfied
the requirement.

The ceiling is BINARY: it either permits the whole grain or DENIES it.  The
annotation ``level`` label is therefore the normalised binary ceiling value
(``"false"`` when the grain is denied), never the stored legacy token, and a
denied grain is every entry of that resource set to ``deny``.

There is no worker-permission-footprint layer any more: a worker inherits the
SESSION grant, which the ceiling has already capped inside ``effective``, so
the ceiling is the only layer that can be named here.
"""

from __future__ import annotations

import json

# sys.path is prepared by tests/security/conftest.py: it derives the repo root
# from its own __file__, drops the pytest-injected ``tests/`` directory and puts
# the sandbox /tmp/stubs fake agent package first when that directory exists.
# Never insert a literal container path here: "/workspace" resolves to the
# PARENT checkout when the suite runs from a git worktree, so the module
# imported another tree's security/tools/agent and still went green.
# Pinned by tests/test_import_provenance.py.

from security.security_gate import (
    _CeilingAnnotatedDict,
    ceiling_contradictions,
    check_required_categories,
    get_effective_permissions,
)
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities

_PERMISSIVE_CAPS = WorkspaceCapabilities()  # fully permissive defaults


def _deny(required, effective, **kwargs):
    """Run a single-requirement gate check that must hit the deny branch."""
    ok, message = check_required_categories(
        required,
        effective,
        tool_name="ProbeTool",
        tool_args={},
        description="probe",
        **kwargs,
    )
    assert ok is False, "expected denial"
    return message


# ────────────────────────────────────────────────────────────────────────
# 1. Ceiling-caused filesystem denial carries the phrase + level
# ────────────────────────────────────────────────────────────────────────
class TestCeilingCausedFilesystemDenial:
    def test_write_denied_by_read_ceiling_names_ceiling(self):
        eff = get_effective_permissions(
            SessionPermissions(filesystem="write"),
            _PERMISSIVE_CAPS,
            {"filesystem": "read"},
        )
        # The ceiling is BINARY: a legacy bound token ("read") is never a
        # permit, so it DENIES the whole grain -- every filesystem entry is
        # the canonical deny policy.
        assert type(eff) is _CeilingAnnotatedDict
        assert eff["filesystem"] == {"read": "deny", "write": "deny"}
        assert eff == {
            "ci": {"read": "deny"},
            "container": {"use": "deny"},
            "credential": {"use": "deny"},
            "ee_solver": {"use": "deny"},
            "filesystem": {"read": "deny", "write": "deny"},
            "git": {
                "commit_all_branches": "deny",
                "commit_on_feature_branches": "deny",
                "push": "deny",
                "read": "allow",
            },
            "host_bash": {"use": "deny"},
            "mcp": {"call": "deny", "connect": "deny"},
            "network": {"use": "deny"},
            "visual": {"view": "deny"},
        }
        assert json.loads(json.dumps(eff)) == dict(eff)  # JSON-safe subclass
        # … and it carries ceiling provenance for the denied resource; the
        # level label is the normalised binary ceiling value, not the stored
        # legacy token, and ``pre`` is the pre-ceiling ENTRY MAP.
        ann = getattr(eff, "_ceiling_annotations", None)
        assert ann is not None
        assert ann["filesystem"] == {
            "pre": {"read": "allow", "write": "allow"},
            "level": "false",
        }

        msg = _deny(["filesystem:write"], eff)
        assert msg == (
            "Permission denied: Tool requires filesystem:write, "
            "filesystem:write refused by the workspace ceiling "
            "(filesystem is not allowed in this workspace). "
            "(workspace ceiling: false)"
        )
        # The reason is first-class (structured), not a string match: the same
        # provenance yields the canonical reason payload.
        # SUPERSEDED PIN: ``session_value`` used to be the raw pre-ceiling
        # ENTRY MAP.  A mapping is not operator vocabulary, so the payload now
        # carries the grant's readable GRANT-LEVEL LABEL -- this session grant
        # (read+write allow) IS the legacy ``filesystem: write`` level.  The
        # annotation ``pre`` above stays the entry map.
        assert ceiling_contradictions(eff) == [
            {
                "resource": "filesystem",
                "session_value": "write",
                "workspace_value": "false",
                "reason": "session_exceeds_workspace_ceiling",
                "guidance": "Correct either the workspace ceiling or the session grant.",
            }
        ]

    def test_ask_ceiling_is_never_a_ceiling_and_denies(self):
        # ``ask`` is a SESSION-level policy and never a ceiling: the ceiling is
        # BINARY, so an ``ask`` ceiling DENIES the grain outright rather than
        # fabricating an interactive approval tier (a ceiling may never raise
        # the operator's cap into a prompt).
        eff = get_effective_permissions(
            SessionPermissions(filesystem="write"),
            _PERMISSIVE_CAPS,
            {"filesystem": "ask"},
        )
        assert type(eff) is _CeilingAnnotatedDict
        assert eff["filesystem"] == {"read": "deny", "write": "deny"}
        assert getattr(eff, "_ceiling_annotations", {}).get("filesystem") == {
            "pre": {"read": "allow", "write": "allow"},
            "level": "false",
        }
        # SUPERSEDED PIN: ``session_value`` is the readable GRANT-LEVEL LABEL
        # of the pre-ceiling entry map (see the sibling test above); the
        # annotation ``pre`` stays the entry map.
        assert ceiling_contradictions(eff) == [
            {
                "resource": "filesystem",
                "session_value": "write",
                "workspace_value": "false",
                "reason": "session_exceeds_workspace_ceiling",
                "guidance": "Correct either the workspace ceiling or the session grant.",
            }
        ]
        msg = _deny(["filesystem:write"], eff)
        assert msg == (
            "Permission denied: Tool requires filesystem:write, "
            "filesystem:write refused by the workspace ceiling "
            "(filesystem is not allowed in this workspace). "
            "(workspace ceiling: false)"
        )
        assert "ask requires interactive approval" not in msg


# ────────────────────────────────────────────────────────────────────────
# 2. Non-ceiling denials keep the session entry-policy text
# ────────────────────────────────────────────────────────────────────────
class TestNonCeilingDenialsByteIdentical:
    def test_session_grant_denial_without_ceiling_is_unchanged(self):
        eff = get_effective_permissions(
            SessionPermissions(filesystem="read"), _PERMISSIVE_CAPS
        )
        assert type(eff) is dict, "no ceiling -> plain dict on the common path"
        assert eff["filesystem"] == {"read": "allow", "write": "deny"}
        msg = _deny(["filesystem:write"], eff)
        assert msg == (
            "Permission denied: Tool requires filesystem:write, "
            "filesystem:write is denied by the session entry policy."
        )
        assert "workspace ceiling" not in msg

    def test_capability_cap_denial_is_not_attributed_to_ceiling(self):
        # filesystem_write=False caps the session grant; the workspace
        # ceiling (here: none) is NOT the binder, so no ceiling phrase appears.
        caps = WorkspaceCapabilities(filesystem_write=False)
        eff = get_effective_permissions(
            SessionPermissions(filesystem="write"), caps
        )
        assert type(eff) is dict
        assert eff["filesystem"] == {"read": "allow", "write": "deny"}
        msg = _deny(["filesystem:write"], eff)
        assert msg == (
            "Permission denied: Tool requires filesystem:write, "
            "filesystem:write is denied by the session entry policy."
        )

    def test_capability_capped_grant_denied_by_ceiling_is_not_attributed(self):
        # Ceiling read + filesystem_write=False: the capability already caps
        # the pre-ceiling merge to {"read": allow, "write": deny}.
        #
        # SUPERSEDED PIN: this test used to assert `"workspace ceiling" not in
        # msg` because the pre-ceiling scalar value ("read") alone failed the
        # old `filesystem:write` requirement, so the ceiling could not be
        # blamed.  Under the ruled layer order
        # (vocab -> ceiling -> host_switch -> entry_policy) the ceiling layer
        # is evaluated BEFORE the entry policy, so the denial IS attributed to
        # the ceiling -- still fail-closed, and the pre-ceiling entry map is
        # still recorded verbatim so the operator can see what the session had.
        caps = WorkspaceCapabilities(filesystem_write=False)
        eff = get_effective_permissions(
            SessionPermissions(filesystem="write"), caps, {"filesystem": "read"}
        )
        assert type(eff) is _CeilingAnnotatedDict
        assert eff["filesystem"] == {"read": "deny", "write": "deny"}
        assert getattr(eff, "_ceiling_annotations", None) == {
            "filesystem": {
                "pre": {"read": "allow", "write": "deny"},
                "level": "false",
            }
        }
        msg = _deny(["filesystem:write"], eff)
        assert msg == (
            "Permission denied: Tool requires filesystem:write, "
            "filesystem:write refused by the workspace ceiling "
            "(filesystem is not allowed in this workspace). "
            "(workspace ceiling: false)"
        )

    def test_ceiling_equal_to_session_grant_changes_nothing(self):
        eff = get_effective_permissions(
            SessionPermissions(filesystem="write"),
            _PERMISSIVE_CAPS,
            {"filesystem": "write"},
        )
        assert type(eff) is dict
        assert eff["filesystem"] == {"read": "allow", "write": "allow"}
        # The ceiling permits the whole grain, so the requirement passes.
        ok, message = check_required_categories(
            ["filesystem:write"],
            eff,
            tool_name="ProbeTool",
            tool_args={},
            description="probe",
        )
        assert (ok, message) == (True, "")


# ────────────────────────────────────────────────────────────────────────
# 3. Container boolean ceiling
# ────────────────────────────────────────────────────────────────────────
class TestContainerCeilingDenial:
    def test_container_true_denied_by_false_ceiling_names_ceiling(self):
        eff = get_effective_permissions(
            SessionPermissions(container=True),
            _PERMISSIVE_CAPS,
            {"container": False},
        )
        assert type(eff) is _CeilingAnnotatedDict
        assert eff["container"] == {"use": "deny"}
        assert getattr(eff, "_ceiling_annotations", {}).get("container") == {
            "pre": {"use": "allow"},
            "level": "false",
        }
        # SUPERSEDED PIN: the requirement used to be the legacy `container:true`
        # spelling, which is now an unknown entry for `container` (valid
        # entries: use).  Entry-policy equivalent: `container:use`.
        msg = _deny(["container:use"], eff)
        assert msg == (
            "Permission denied: Tool requires container:use, "
            "container:use refused by the workspace ceiling "
            "(container is not allowed in this workspace). "
            "(workspace ceiling: false)"
        )

    def test_legacy_docker_ceiling_alias_annotates_container(self):
        eff = get_effective_permissions(
            SessionPermissions(container=True),
            _PERMISSIVE_CAPS,
            {"docker": "read"},  # legacy alias normalised onto container
        )
        assert type(eff) is _CeilingAnnotatedDict
        assert eff["container"] == {"use": "deny"}
        assert getattr(eff, "_ceiling_annotations", {}).get("container") == {
            "pre": {"use": "allow"},
            "level": "false",
        }
        # SUPERSEDED PIN: `container:true` -> `container:use` (see above).
        msg = _deny(["container:use"], eff)
        assert msg == (
            "Permission denied: Tool requires container:use, "
            "container:use refused by the workspace ceiling "
            "(container is not allowed in this workspace). "
            "(workspace ceiling: false)"
        )


# ────────────────────────────────────────────────────────────────────────
# 4. Ceiling attribution in a worker context (no footprint layer left)
# ────────────────────────────────────────────────────────────────────────
class TestCeilingAttributionInWorkerContext:
    """
    INVERTED, not weakened.

    This class used to pin how a worker-declared ``permission_footprint``
    interacted with ceiling attribution: one test asserted that the footprint
    took the blame INSTEAD of the ceiling, the other that a permissive
    footprint left the ceiling to take it.  The footprint layer is DELETED,
    so there is no longer a second layer anything can be attributed to: in a
    worker context the ceiling still gets the blame whenever removing it would
    allow the call.
    """

    def test_ceiling_takes_the_blame_in_a_worker_context(self):
        # Disk mode shape: session grant 'write' (disk record), ceiling
        # 'read' -- a legacy bound, which the BINARY ceiling turns into an
        # outright denial.  With no footprint layer left the ceiling is the
        # ONLY thing that can have narrowed the grant -- and it must be named
        # even though the call originates from a worker.
        eff = get_effective_permissions(
            SessionPermissions(filesystem="write"),
            _PERMISSIVE_CAPS,
            {"filesystem": "read"},
        )
        assert getattr(eff, "_ceiling_annotations", {}).get("filesystem") == {
            "pre": {"read": "allow", "write": "allow"},
            "level": "false",
        }
        msg = _deny(["filesystem:write"], eff, is_worker_context=True)
        assert msg == (
            "Permission denied: Tool requires filesystem:write, "
            "filesystem:write refused by the workspace ceiling "
            "(filesystem is not allowed in this workspace). "
            "(workspace ceiling: false)"
        )
        # No worker-permission layer may be blamed for this denial.
        assert "footprint" not in msg.lower()
        assert "worker permission" not in msg.lower()


# ────────────────────────────────────────────────────────────────────────
# 5. Git ceiling denials
# ────────────────────────────────────────────────────────────────────────
class TestGitCeilingDenials:
    def test_git_write_denial_by_read_ceiling_annotates_category(self):
        eff = get_effective_permissions(
            SessionPermissions(git="write"),
            _PERMISSIVE_CAPS,
            {"git": "read"},
        )
        # A legacy bound ('read') is never a permit: the binary ceiling DENIES
        # the whole grain -- every git entry becomes deny.
        assert type(eff) is _CeilingAnnotatedDict
        assert eff["git"] == {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }
        ann = getattr(eff, "_ceiling_annotations", {})
        # The single canonical ``git`` resource is annotated when the
        # ceiling restricts it; the legacy git_read/git_write split grains are
        # no longer emitted, so the git commit requirement is what the
        # ceiling binds.
        assert ann.get("git") == {
            "pre": {
                "read": "allow",
                "commit_on_feature_branches": "allow",
                "commit_all_branches": "allow",
                "push": "deny",
            },
            "level": "false",
        }
        assert ceiling_contradictions(eff) == [
            {
                "resource": "git",
                # SUPERSEDED PIN: ``session_value`` used to be the raw
                # pre-ceiling ENTRY MAP; it is now that grant's readable
                # GRANT-LEVEL LABEL -- read + both commit entries allow with
                # push DENY IS the legacy ``git: write`` level.  The
                # annotation ``pre`` above stays the entry map.
                "session_value": "write",
                "workspace_value": "false",
                "reason": "session_exceeds_workspace_ceiling",
                "guidance": "Correct either the workspace ceiling or the session grant.",
            }
        ]
        # SUPERSEDED PIN: the requirement used to be the legacy `git:write`
        # spelling, which is now an unknown entry for `git` (valid entries:
        # read, commit_on_feature_branches, commit_all_branches, push).
        # Entry-policy equivalent of a write grant: `git:commit_on_feature_branches`.
        msg = _deny(["git:commit_on_feature_branches"], eff)
        assert msg == (
            "Permission denied: Tool requires git:commit_on_feature_branches, "
            "git:commit_on_feature_branches refused by the workspace ceiling "
            "(git is not allowed in this workspace). (workspace ceiling: false)"
        )

    def test_git_write_denial_by_banned_ceiling(self):
        """A ``banned`` git ceiling denies the write grant and is named in the
        denial message (git_write ceiling grains were removed in the
        permission-schema unification).  The label is the normalised binary
        ceiling value, so ``banned`` and ``read`` deny identically."""
        eff = get_effective_permissions(
            SessionPermissions(git="write"),
            _PERMISSIVE_CAPS,
            {"git": "banned"},
        )
        assert type(eff) is _CeilingAnnotatedDict
        assert eff["git"] == {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        }
        assert getattr(eff, "_ceiling_annotations", {}).get("git") == {
            "pre": {
                "read": "allow",
                "commit_on_feature_branches": "allow",
                "commit_all_branches": "allow",
                "push": "deny",
            },
            "level": "false",
        }
        # SUPERSEDED PIN: `git:write` -> `git:commit_all_branches` (see above).
        msg = _deny(["git:commit_all_branches"], eff)
        assert msg == (
            "Permission denied: Tool requires git:commit_all_branches, "
            "git:commit_all_branches refused by the workspace ceiling "
            "(git is not allowed in this workspace). (workspace ceiling: false)"
        )

    def test_plain_git_write_denial_by_read_ceiling(self):
        eff = get_effective_permissions(
            SessionPermissions(git="write"),
            _PERMISSIVE_CAPS,
            {"git": "read"},
        )
        # SUPERSEDED PIN: `git:write` -> `git:push` (see above).
        msg = _deny(["git:push"], eff)
        assert msg == (
            "Permission denied: Tool requires git:push, "
            "git:push refused by the workspace ceiling "
            "(git is not allowed in this workspace). (workspace ceiling: false)"
        )


# ────────────────────────────────────────────────────────────────────────
# 6. Subclass survives an in-place mutation by a consumer
# ────────────────────────────────────────────────────────────────────────
class TestAnnotationSurvival:
    def test_in_place_mutation_keeps_annotations_and_type(self):
        eff = get_effective_permissions(
            SessionPermissions(filesystem="write", network="write"),
            _PERMISSIVE_CAPS,
            {"filesystem": "read"},
        )
        assert type(eff) is _CeilingAnnotatedDict
        assert eff["network"] == {"use": "allow"}
        # The deleted worker-footprint loop used to narrow this dict in place;
        # any consumer doing the same to an UNRELATED resource (network) still
        # must not disturb filesystem provenance.
        eff["network"] = {"use": "deny"}
        assert type(eff) is _CeilingAnnotatedDict
        assert eff["filesystem"] == {"read": "deny", "write": "deny"}
        assert getattr(eff, "_ceiling_annotations", {}).get("filesystem") == {
            "pre": {"read": "allow", "write": "allow"},
            "level": "false",
        }
