"""test_ceiling_binary_slice3.py -- the BINARY workspace ceiling, slice-3 pins.

Design 4: the workspace ceiling is BINARY.  ``True`` permits the grain,
``False`` denies it; the ceiling can NEVER express a level bound.  Every
stored ceiling value -- including the legacy level strings still present in
older workspaces -- is read by ONE reader,
:func:`security.permission_axis.normalize_ceiling`, so the runtime gate, the
write-path validator and vault repair can never disagree.

What this file pins:

1. the ``normalize_ceiling`` token table: honest permits -> ``(True, None)``,
   honest denials -> ``(False, None)``, and EVERY other token fails CLOSED
   (``False``) with a NAMED report line (legacy bound / ``ask`` / unknown /
   nested / wrong type);
2. the sweep invariant: across the whole ceiling vocabulary, only the grain's
   own top token permits -- a legacy intermediate bound is never promoted to
   a plain permit (that would WIDEN a session the bound was capping);
3. ``clamp_to_ceiling`` over a binary ceiling;
4. the ``apply_workspace_ceiling`` matrix: a denying ceiling forces the
   grain's deny token (``banned``, or ``False`` for the boolean ``container``
   grain), a permitting ceiling never widens, unknown ceiling keys deny the
   whole set, and neither argument is mutated;
5. the ceiling provenance readers: the annotation level label is the string
   ``"false"``, ``ceiling_levels``/``ceiling_contradictions`` are derived from
   it, and the contradiction sentence names the PRE-ceiling session grant and
   the ``false`` ceiling;
6. the end-to-end gate path (``get_effective_permissions``) with a denying and
   with a permitting ceiling.
"""
from __future__ import annotations

import copy

import pytest

from security import permission_axis as pa
from security import security_gate as sg
from security.security_gate import (
    SessionPermissions,
    WorkspaceCapabilities,
    ceiling_contradictions,
    ceiling_levels,
    get_effective_permissions,
)

REASON = "session_exceeds_workspace_ceiling"
GUIDANCE = "Correct either the workspace ceiling or the session grant."


@pytest.fixture(autouse=True)
def _allow_host_resources(monkeypatch):
    """The gate's top-level host-resource policy is out of scope here: keep it
    from reading a vault (there is none in this process)."""
    monkeypatch.setattr(
        "tools.host_resource_policy.workspace_allows_host_resources",
        lambda workspace_id: True,
    )


# ---------------------------------------------------------------------------
# 1. normalize_ceiling -- the single binary-ceiling reader
# ---------------------------------------------------------------------------

PERMITTING = [
    ("git", True),
    ("git", "write"),
    ("git", "full"),
    ("git", " WRITE"),  # stripped + case-folded
    ("filesystem", "write"),
    ("filesystem", "full"),
    ("network", "outbound"),
    ("mcp", "full"),
    ("host_bash", "allow"),
    ("ci", "read"),
    ("credential", "use"),
    ("visual", "view"),
    ("container", "write"),
    ("container", "full"),
    ("container", True),
]


@pytest.mark.parametrize("resource,value", PERMITTING)
def test_normalize_ceiling_honest_permits_are_silent_permits(resource, value):
    assert pa.normalize_ceiling(resource, value) == (True, None)


DENYING = [
    ("git", False),
    ("git", "banned"),
    ("git", "deny"),
    ("git", "none"),
    ("git", "FALSE"),
    ("container", False),
    ("container", "banned"),
    ("network", "banned"),
    ("mcp", "none"),
    ("host_bash", False),
]


@pytest.mark.parametrize("resource,value", DENYING)
def test_normalize_ceiling_honest_denials_are_silent_denials(resource, value):
    assert pa.normalize_ceiling(resource, value) == (False, None)


LEGACY_BOUNDS = [
    ("git", "read"),
    ("git", "write_on_feature_branch"),
    ("git", "write_feature_branches"),  # legacy VALUE alias, resolved then denied
    ("filesystem", "read"),
    ("network", "write"),
    ("mcp", "connect"),
]


@pytest.mark.parametrize("resource,value", LEGACY_BOUNDS)
def test_normalize_ceiling_legacy_bound_is_denied_with_a_named_report(
    resource, value
):
    permitted, report = pa.normalize_ceiling(resource, value)
    assert permitted is False
    assert report == pa.CEILING_BOUND_REFUSAL.format(resource=resource, value=value)
    assert "DENIED" in report


@pytest.mark.parametrize(
    "resource,value",
    [("git", "ask"), ("filesystem", "ask"), ("network", "ask"), ("host_bash", "ask"), ("visual", "ask")],
)
def test_normalize_ceiling_ask_ceiling_is_denied_with_a_named_report(resource, value):
    permitted, report = pa.normalize_ceiling(resource, value)
    assert permitted is False
    assert report == pa.CEILING_ASK_REFUSAL.format(resource=resource, value=value)
    assert "BINARY" in report


@pytest.mark.parametrize(
    "resource,value",
    [
        ("git", "gibberish"),
        ("git", "true"),  # the STRING "true" is not a bool
        ("git", None),
        ("git", 1),
        ("container", "read"),  # container has no vocab entry: unknown, not a bound
        ("docker", "write"),  # "docker" is a workspace ALIAS, not a reader resource
        ("unknown_grain", "write"),
    ],
)
def test_normalize_ceiling_unknown_token_is_denied_with_a_named_report(
    resource, value
):
    permitted, report = pa.normalize_ceiling(resource, value)
    assert permitted is False
    assert report == pa.CEILING_UNKNOWN_REFUSAL.format(resource=resource, value=value)


def test_normalize_ceiling_nested_permission_is_refused_as_binary():
    """A nested (policy-bearing) ceiling can never be expressed: refused as
    binary and DENIED."""
    value = {"level": "write", "policy": "allow"}
    permitted, report = pa.normalize_ceiling("git", value)
    assert permitted is False
    assert report == (
        "workspace ceiling git = %r: %s"
        % (value, pa.CEILING_BINARY_REFUSAL.format(value=value))
    )


def test_only_the_top_token_of_each_grain_permits():
    """Sweep the whole vocabulary: every vocabulary token is either the grain's
    own top token (permit, silent) or an honest deny (deny, silent); everything
    in between is DENIED with a named report -- never promoted to a permit."""
    for resource, vocab in pa.WORKSPACE_CEILING_VOCAB.items():
        allow_tokens = pa.WORKSPACE_CEILING_ALLOW_TOKENS.get(resource, ())
        for token in vocab:
            permitted, report = pa.normalize_ceiling(resource, token)
            if token in allow_tokens:
                assert (permitted, report) == (True, None), (resource, token)
            elif token in pa.CEILING_DENY_TOKENS:
                assert (permitted, report) == (False, None), (resource, token)
            else:
                assert permitted is False, (resource, token)
                assert report, (resource, token)
                assert resource in report and repr(token) in report


def test_every_allow_token_of_every_grain_permits():
    assert pa.WORKSPACE_CEILING_ALLOW_TOKENS
    for resource, tokens in pa.WORKSPACE_CEILING_ALLOW_TOKENS.items():
        for token in tokens:
            assert pa.normalize_ceiling(resource, token) == (True, None), (
                resource,
                token,
            )


def test_docker_alias_is_mapped_by_the_gate_not_by_the_reader():
    """``docker`` is a legacy workspace-grain alias the GATE maps onto the
    boolean ``container`` grain; the reader itself does not know it."""
    assert pa.normalize_ceiling("docker", "write")[0] is False
    assert sg._WORKSPACE_RESOURCE_MAP["docker"] == "container"
    assert sg.apply_workspace_ceiling({"docker": True}, {"container": True}) == {
        "container": True
    }
    assert sg.apply_workspace_ceiling({"docker": False}, {"container": True}) == {
        "container": False
    }


# ---------------------------------------------------------------------------
# 2. clamp_to_ceiling over a binary ceiling
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "session_value,permitted,expected",
    [
        ("write", True, ("write", "allow")),
        ("write", False, ("banned", "deny")),
        ({"level": "write", "policy": "deny"}, True, ("write", "deny")),
        ({"level": "write", "policy": "ask"}, False, ("banned", "deny")),
        ("banned", True, ("banned", "allow")),
        ({"level": "banned", "policy": "ask"}, True, ("banned", "ask")),
    ],
)
def test_clamp_to_ceiling_is_binary(session_value, permitted, expected):
    assert pa.clamp_to_ceiling(session_value, permitted) == expected


def test_to_wire_collapses_a_policy_on_a_denied_level_to_the_flat_deny_token():
    assert pa.to_wire("banned", "allow") == "banned"
    assert pa.to_wire("write", "ask") == {"level": "write", "policy": "ask"}
    assert pa.to_wire("write", "allow") == "write"


# ---------------------------------------------------------------------------
# 3. apply_workspace_ceiling -- the binary matrix
# ---------------------------------------------------------------------------

MATRIX = [
    # a DENYING ceiling forces the grain's deny token
    ({"git": False}, {"git": "write"}, {"git": "banned"}),
    ({"git": "banned"}, {"git": "write"}, {"git": "banned"}),
    ({"git": False}, {"git": {"level": "write", "policy": "deny"}}, {"git": "banned"}),
    ({"filesystem": "read"}, {"filesystem": "write"}, {"filesystem": "banned"}),
    ({"network": False}, {"network": "outbound"}, {"network": "banned"}),
    ({"mcp": False}, {"mcp": "full"}, {"mcp": "banned"}),
    ({"host_bash": False}, {"host_bash": "allow"}, {"host_bash": "banned"}),
    ({"ci": False}, {"ci": "read"}, {"ci": "banned"}),
    ({"credential": False}, {"credential": "use"}, {"credential": "banned"}),
    ({"visual": False}, {"visual": "view"}, {"visual": "banned"}),
    ({"container": False}, {"container": True}, {"container": False}),
    # a PERMITTING ceiling never widens -- the session value stands untouched
    ({"git": True}, {"git": "write"}, {"git": "write"}),
    ({"git": "write"}, {"git": "write"}, {"git": "write"}),
    ({"git": "full"}, {"git": "write"}, {"git": "write"}),
    (
        {"git": True},
        {"git": {"level": "write", "policy": "ask"}},
        {"git": {"level": "write", "policy": "ask"}},
    ),
    ({"git": True}, {"git": "banned"}, {"git": "banned"}),
    ({"ci": True}, {"ci": "read"}, {"ci": "read"}),
    ({"mcp": True}, {"mcp": "full"}, {"mcp": "full"}),
    ({"container": True}, {"container": True}, {"container": True}),
    ({"docker": "write"}, {"container": True}, {"container": True}),
    # only a literal True session grant survives a permitting container ceiling
    ({"container": True}, {"container": {"level": "write", "policy": "ask"}}, {"container": False}),
    ({"container": True}, {"container": {"level": "write", "policy": "deny"}}, {"container": False}),
    # a ceiling for a grain the session does not carry is a no-op for it
    ({"git": False}, {"filesystem": "write", "git": "write"}, {"filesystem": "write", "git": "banned"}),
    # an unusable ceiling value fails CLOSED (never a permit)
    ({"git": None}, {"git": "write"}, {"git": "banned"}),
    ({"git": {"level": "write"}}, {"git": "write"}, {"git": "banned"}),
    # an unreadable nested SESSION value fails CLOSED
    ({"git": True}, {"git": {"level": "nonsense"}}, {"git": "banned"}),
    # an empty ceiling is a plain copy
    ({}, {"git": "write"}, {"git": "write"}),
]


@pytest.mark.parametrize("ceiling,session,expected", MATRIX)
def test_apply_workspace_ceiling_matrix(ceiling, session, expected):
    snapshot = copy.deepcopy(session)
    result = sg.apply_workspace_ceiling(ceiling, session)
    assert result == expected
    assert session == snapshot  # the session argument is never mutated


def test_apply_workspace_ceiling_returns_a_new_dict():
    session = {"git": "write"}
    result = sg.apply_workspace_ceiling({}, session)
    assert result == session
    assert result is not session
    assert sg.apply_workspace_ceiling({}, session) is not session


def test_unknown_ceiling_resource_key_denies_the_whole_effective_set():
    """A ceiling key that cannot be interpreted means the ceiling cannot be
    EVALUATED for that key: every grain is denied, spelled per axis."""
    result = sg.apply_workspace_ceiling(
        {"bogus_key": True},
        {"git": "write", "filesystem": "write", "container": True},
    )
    assert result == {"git": "banned", "filesystem": "banned", "container": False}


# ---------------------------------------------------------------------------
# 4. ceiling provenance: levels, contradictions, message
# ---------------------------------------------------------------------------


def test_annotation_level_label_of_a_denying_ceiling_is_false():
    annotated = sg._annotate_ceiling_changes(
        {"git": "write"}, {"git": "banned"}, {"git": False}
    )
    assert sg._ceiling_annotations_of(annotated) == {
        "git": {"pre": "write", "level": "false"}
    }
    assert ceiling_levels(annotated) == {"git": "false"}


def test_annotation_level_label_of_a_permitting_ceiling_is_never_recorded():
    """A permitting ceiling restricts nothing, so there is no annotation."""
    assert (
        sg._annotate_ceiling_changes(
            {"git": "write"}, {"git": "write"}, {"git": True}
        )
        is None
    )
    assert (
        sg._annotate_ceiling_changes(
            {"git": "banned"}, {"git": "banned"}, {"git": False}
        )
        is None
    )


def test_contradiction_names_the_false_ceiling_and_the_session_grant():
    annotated = sg._annotate_ceiling_changes(
        {"git": "write"}, {"git": "banned"}, {"git": False}
    )
    assert ceiling_contradictions(annotated) == [
        {
            "resource": "git",
            "session_value": "write",
            "workspace_value": "false",
            "reason": REASON,
            "guidance": GUIDANCE,
        }
    ]
    assert sg._session_exceeds_ceiling_message("git", annotated) == (
        "Session permission for git is write, but workspace ceiling is false. "
        "The session exceeds the ceiling. " + GUIDANCE
    )


def test_contradiction_for_the_boolean_container_grain():
    annotated = sg._annotate_ceiling_changes(
        {"container": True}, {"container": False}, {"container": False}
    )
    assert ceiling_levels(annotated) == {"container": "false"}
    assert ceiling_contradictions(annotated) == [
        {
            "resource": "container",
            "session_value": True,
            "workspace_value": "false",
            "reason": REASON,
            "guidance": GUIDANCE,
        }
    ]
    assert sg._session_exceeds_ceiling_message("container", annotated) == (
        "Session permission for container is True, but workspace ceiling is "
        "false. The session exceeds the ceiling. " + GUIDANCE
    )


@pytest.mark.parametrize("level", ["true", True, "false-but-not"])
def test_a_non_denying_annotation_is_never_a_contradiction(level):
    """Only a DENYING ceiling can contradict a session grant."""
    assert (
        sg._ceiling_contradiction_for("git", {"pre": "write", "level": level})
        is None
    )


def test_a_session_that_already_refuses_contradicts_nothing():
    assert (
        sg._ceiling_contradiction_for("git", {"pre": "banned", "level": "false"})
        is None
    )
    assert (
        sg._ceiling_contradiction_for("container", {"pre": False, "level": "false"})
        is None
    )
    assert sg._ceiling_contradiction_for("git", None) is None
    assert sg._ceiling_contradiction_for("git", {}) is None


def test_ceiling_denial_note_is_the_false_level_label():
    annotated = sg._annotate_ceiling_changes(
        {"git": "write"}, {"git": "banned"}, {"git": False}
    )
    assert sg._ceiling_denial_note("git", "write", annotated) == "false"
    # the pre-ceiling grant does not satisfy a higher requirement: the ceiling
    # is not what blocks this call, so no note is produced
    assert sg._ceiling_denial_note("git", "full", annotated) == ""
    assert sg._ceiling_denial_note("git", "write", {"git": "banned"}) == ""


# ---------------------------------------------------------------------------
# 5. end to end through get_effective_permissions
# ---------------------------------------------------------------------------


def test_gate_with_a_denying_binary_ceiling_annotates_and_denies():
    session = SessionPermissions(
        git="write",
        filesystem="write",
        network="outbound",
        container=True,
        host_bash="allow",
    )
    effective = get_effective_permissions(
        session, WorkspaceCapabilities(), {"git": False, "container": False}
    )
    # SUPERSEDES the legacy scalar profile: the gate's effective profile is the
    # ENTRY MAP ``{resource: {entry: policy}}`` -- a denied grain spells its
    # deny across every declared entry, a granted one its expansion.
    assert effective == {
        "filesystem": {"read": "allow", "write": "allow"},
        "network": {"use": "allow"},
        "container": {"use": "deny"},
        "git": {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        },
        "mcp": {"connect": "deny", "call": "deny"},
        "host_bash": {"use": "allow"},
        "ci": {"read": "deny"},
        "credential": {"use": "deny"},
        "visual": {"view": "deny"},
        "ee_solver": {"use": "deny"},
    }
    assert ceiling_levels(effective) == {"container": "false", "git": "false"}
    assert {
        (c["resource"], c["session_value"], c["workspace_value"], c["reason"])
        for c in ceiling_contradictions(effective)
    } == {
        ("container", True, "false", REASON),
        ("git", "write", "false", REASON),
    }


def test_gate_with_a_permitting_binary_ceiling_restricts_nothing():
    session = SessionPermissions(git="write", filesystem="write", container=True)
    effective = get_effective_permissions(
        session, WorkspaceCapabilities(), {"git": True, "container": True}
    )
    # SUPERSEDES the legacy scalar profile: the entry map the grant expands to.
    assert effective["git"] == {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
        "push": "deny",
    }
    assert effective["container"] == {"use": "allow"}
    assert ceiling_levels(effective) == {}
    assert ceiling_contradictions(effective) == []
    assert sg._ceiling_annotations_of(effective) == {}
