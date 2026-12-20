"""N+1 chunk 2a: the pure entry-policy gate function, pinned LITERALLY.

Every expected verdict below is HAND-WRITTEN.  Nothing here is derived from
``thoughtmachine.security.evaluate_entry_policy``, from ``ENTRY_VOCAB`` or from
``normalize_session_grant``: the input row and the expected verdict are two
independent statements, so a change to the implementation cannot silently
change the expectation with it.

The gate has four layers, FIRST refusal wins and is NAMED (design §4, ruled
2026-12-20):

1. ``vocab``        unknown resource OR unknown entry -> refuse, never prompts
2. ``ceiling``      workspace ceiling is not ``True``  -> refuse, never prompts
3. ``host_switch``  ``host_bash`` (or caller-marked host placement) with the
                    workspace switch off -> refuse, never prompts, NO ask path
4. ``entry_policy`` the entry's own policy: ``allow`` permits, ``deny``
                    refuses, ``ask`` prompts on an operator channel and
                    refuses in worker context; absent entry/resource = deny

Pins:

G1  the ordered refusal table (layer name + allowed + prompt for each row)
G2  a prompt is only ever produced by layer 4, on a non-worker channel
G3  no cross-entry implication, in either direction
"""

import sys
from pathlib import Path

# Add project root so that imports work (same pattern as sibling tests).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from thoughtmachine.security import EntryPolicyDecision, evaluate_entry_policy


# ── G1: the literal verdict table ────────────────────────────────────────────
# Row = (case id, resource, entry, session_grant, ceiling,
#        is_worker, host_switch_ok, host_gate_required,
#        expected=(allowed, prompt, layer))
GATE_CASES = [
    # ── layer 1: vocab ──────────────────────────────────────────────────────
    (
        "unknown_resource_refuses_at_vocab",
        "nosuch", "use", {"nosuch": {"use": "allow"}}, {"nosuch": True},
        False, True, False,
        (False, False, "vocab"),
    ),
    (
        "unknown_entry_refuses_at_vocab",
        "git", "delete", {"git": {"delete": "allow", "read": "allow"}},
        {"git": True},
        False, True, False,
        (False, False, "vocab"),
    ),
    (
        "vocab_beats_a_false_ceiling",
        "git", "delete", {"git": {"delete": "allow"}}, {"git": False},
        False, True, False,
        (False, False, "vocab"),
    ),
    (
        "empty_resource_name_refuses_at_vocab",
        "", "use", {"": {"use": "allow"}}, {"": True},
        False, True, False,
        (False, False, "vocab"),
    ),

    # ── layer 2: ceiling ────────────────────────────────────────────────────
    (
        "ceiling_false_with_allow_policy_refuses_without_prompt",
        "git", "read", {"git": {"read": "allow"}}, {"git": False},
        False, True, False,
        (False, False, "ceiling"),
    ),
    (
        "ceiling_false_with_ask_policy_refuses_without_prompt",
        "git", "read", {"git": {"read": "ask"}}, {"git": False},
        False, True, False,
        (False, False, "ceiling"),
    ),
    (
        "ceiling_absent_for_resource_refuses",
        "git", "read", {"git": {"read": "allow"}}, {},
        False, True, False,
        (False, False, "ceiling"),
    ),
    (
        "ceiling_non_bool_level_is_not_true_and_refuses",
        "git", "read", {"git": {"read": "allow"}}, {"git": "write"},
        False, True, False,
        (False, False, "ceiling"),
    ),
    (
        "ceiling_beats_the_host_switch",
        "host_bash", "use", {"host_bash": {"use": "allow"}}, {"host_bash": False},
        False, False, False,
        (False, False, "ceiling"),
    ),

    # ── layer 3: host switch ────────────────────────────────────────────────
    (
        "host_switch_false_with_allow_policy_refuses_without_prompt",
        "host_bash", "use", {"host_bash": {"use": "allow"}}, {"host_bash": True},
        False, False, False,
        (False, False, "host_switch"),
    ),
    (
        "host_switch_false_with_ask_policy_refuses_never_asks",
        "host_bash", "use", {"host_bash": {"use": "ask"}}, {"host_bash": True},
        False, False, False,
        (False, False, "host_switch"),
    ),
    (
        "host_switch_true_lets_host_bash_reach_its_own_policy",
        "host_bash", "use", {"host_bash": {"use": "allow"}}, {"host_bash": True},
        False, True, False,
        (True, False, "entry_policy"),
    ),
    (
        "host_gate_required_marks_a_host_placed_resource",
        "ee_solver", "use", {"ee_solver": {"use": "allow"}},
        {"ee_solver": True},
        False, False, True,
        (False, False, "host_switch"),
    ),
    (
        "host_gate_not_required_leaves_the_resource_to_its_policy",
        "ee_solver", "use", {"ee_solver": {"use": "allow"}},
        {"ee_solver": True},
        False, False, False,
        (True, False, "entry_policy"),
    ),
    (
        "host_switch_is_not_consulted_for_a_non_host_resource",
        "filesystem", "read", {"filesystem": {"read": "allow"}},
        {"filesystem": True},
        False, False, False,
        (True, False, "entry_policy"),
    ),

    # ── layer 4: entry policy ───────────────────────────────────────────────
    (
        "allow_permits",
        "filesystem", "write", {"filesystem": {"write": "allow"}},
        {"filesystem": True},
        False, True, False,
        (True, False, "entry_policy"),
    ),
    (
        "deny_refuses",
        "git", "push", {"git": {"push": "deny"}}, {"git": True},
        False, True, False,
        (False, False, "entry_policy"),
    ),
    (
        "ask_on_the_operator_channel_prompts",
        "git", "push", {"git": {"push": "ask"}}, {"git": True},
        False, True, False,
        (False, True, "entry_policy"),
    ),
    (
        "ask_on_the_worker_channel_refuses",
        "git", "push", {"git": {"push": "ask"}}, {"git": True},
        True, True, False,
        (False, False, "entry_policy"),
    ),
    (
        "absent_entry_denies",
        "git", "push",
        {"git": {"read": "allow", "commit_on_feature_branches": "allow",
                 "commit_all_branches": "allow"}},
        {"git": True},
        False, True, False,
        (False, False, "entry_policy"),
    ),
    (
        "absent_resource_denies",
        "git", "read", {"filesystem": {"read": "allow"}}, {"git": True},
        False, True, False,
        (False, False, "entry_policy"),
    ),
    (
        "absent_whole_grant_denies",
        "git", "read", {}, {"git": True},
        False, True, False,
        (False, False, "entry_policy"),
    ),
    (
        "unknown_policy_token_in_the_grant_fails_closed_as_deny",
        "git", "read", {"git": {"read": "maybe"}}, {"git": True},
        False, True, False,
        (False, False, "entry_policy"),
    ),
    (
        "unknown_entry_in_the_stored_grant_grants_nothing",
        "git", "read", {"git": {"read_all": "allow"}}, {"git": True},
        False, True, False,
        (False, False, "entry_policy"),
    ),
    (
        "single_entry_resource_container_use_allowed",
        "container", "use", {"container": {"use": "allow"}}, {"container": True},
        False, True, False,
        (True, False, "entry_policy"),
    ),

    # ── no cross-entry implication, EITHER direction (G3) ───────────────────
    (
        "commit_all_branches_allow_does_not_permit_commit_on_feature_branches",
        "git", "commit_on_feature_branches",
        {"git": {"read": "allow", "commit_all_branches": "allow"}},
        {"git": True},
        False, True, False,
        (False, False, "entry_policy"),
    ),
    (
        "commit_on_feature_branches_allow_does_not_permit_commit_all_branches",
        "git", "commit_all_branches",
        {"git": {"read": "allow", "commit_on_feature_branches": "allow"}},
        {"git": True},
        False, True, False,
        (False, False, "entry_policy"),
    ),

    # ── RULING (design §10.4): a stored 'ask' where ask_meaningful is false
    #    (host_bash, container, ee_solver) REFUSES — no prompt is ever shown ──
    (
        "ask_on_host_bash_refuses_ask_meaningful_false",
        "host_bash", "use", {"host_bash": {"use": "ask"}}, {"host_bash": True},
        False, True, False,
        (False, False, "entry_policy"),
    ),
    (
        "ask_on_container_refuses_ask_meaningful_false",
        "container", "use", {"container": {"use": "ask"}}, {"container": True},
        False, True, False,
        (False, False, "entry_policy"),
    ),
    (
        "ask_on_ee_solver_refuses_ask_meaningful_false",
        "ee_solver", "use", {"ee_solver": {"use": "ask"}}, {"ee_solver": True},
        False, True, True,
        (False, False, "entry_policy"),
    ),
]


@pytest.mark.parametrize(
    "resource,entry,session_grant,ceiling,is_worker,host_switch_ok,"
    "host_gate_required,expected",
    [row[1:] for row in GATE_CASES],
    ids=[row[0] for row in GATE_CASES],
)
def test_entry_policy_verdict(
    resource, entry, session_grant, ceiling, is_worker, host_switch_ok,
    host_gate_required, expected,
):
    decision = evaluate_entry_policy(
        resource,
        entry,
        session_grant,
        ceiling,
        is_worker=is_worker,
        host_switch_ok=host_switch_ok,
        host_gate_required=host_gate_required,
    )
    assert isinstance(decision, EntryPolicyDecision)
    assert (decision.allowed, decision.prompt, decision.layer) == expected


# ── G2: only layer 4 ever prompts, and only on an operator channel ───────────
def test_only_the_entry_policy_layer_can_prompt():
    prompting_rows = [row for row in GATE_CASES if row[8][1] is True]
    assert prompting_rows, "the table must contain at least one prompting row"
    for row in prompting_rows:
        assert row[8][2] == "entry_policy", row[0]
        assert row[5] is False, f"{row[0]}: a worker channel must never prompt"


def test_a_prompt_is_never_reported_as_allowed():
    for row in GATE_CASES:
        if row[8][1] is True:
            assert row[8][0] is False, row[0]


# ── RULING (design §10.4): a stored ask on an ask_meaningful:false entry ──
@pytest.mark.parametrize(
    "resource,entry,ceiling,host_gate_required",
    [
        ("host_bash", "use", {"host_bash": True}, False),
        ("container", "use", {"container": True}, False),
        ("ee_solver", "use", {"ee_solver": True}, True),
    ],
)
def test_ask_on_a_non_promptable_entry_refuses_naming_ask_meaningful_false(
    resource, entry, ceiling, host_gate_required,
):
    decision = evaluate_entry_policy(
        resource,
        entry,
        {resource: {entry: "ask"}},
        ceiling,
        is_worker=False,
        host_switch_ok=True,
        host_gate_required=host_gate_required,
    )
    assert (decision.allowed, decision.prompt, decision.layer) == (
        False, False, "entry_policy"
    )
    assert "ask_meaningful:false" in decision.reason


# ── G3: the cross-entry case, asserted on its own ────────────────────────────
def test_no_cross_entry_implication():
    grant = {"git": {"read": "allow", "commit_all_branches": "allow"}}
    ceiling = {"git": True}

    denied = evaluate_entry_policy(
        "git", "commit_on_feature_branches", grant, ceiling,
        is_worker=False, host_switch_ok=True,
    )
    assert (denied.allowed, denied.prompt, denied.layer) == (
        False, False, "entry_policy"
    )

    permitted = evaluate_entry_policy(
        "git", "commit_all_branches", grant, ceiling,
        is_worker=False, host_switch_ok=True,
    )
    assert (permitted.allowed, permitted.prompt, permitted.layer) == (
        True, False, "entry_policy"
    )
