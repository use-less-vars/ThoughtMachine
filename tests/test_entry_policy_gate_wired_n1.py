"""Slice N+1 / chunk 2b — the ORDERED entry-policy decision IS the gate's.

These tests call the REAL ``security.security_gate.check_required_categories``
(never the pure helper), so they pin that the wired gate:

* refuses an unknown ENTRY at the ``vocab`` layer (never prompts),
* refuses a ``false`` workspace ceiling (never prompts),
* refuses a workspace with host execution switched OFF (never prompts),
* PERMITS an ``allow`` entry and REFUSES a ``deny`` entry,
* turns ``ask`` into ONE ``SecurityPromptEvent`` for the operator and REFUSES
  it in worker context,
* refuses a stored ``ask`` on an entry whose ``ask_meaningful`` is false
  (``host_bash`` / ``container`` / ``ee_solver``) with NO prompt (design §10.4),
* never lets one entry imply another: an ``allow`` on
  ``git:commit_all_branches`` does NOT permit ``git:commit_on_feature_branches``.
"""

from __future__ import annotations

import json

import pytest

from security.security_gate import (
    _CeilingAnnotatedDict,
    _mark_host_resource_veto,
    check_required_categories,
    resolve_prompt,
)

TOOL = "WiredProbeTool"


# ── helpers ────────────────────────────────────────────────────────────────

def _eff(grants, annotations=None, host_switch_off=False):
    """Build an effective-permission mapping the gate reads.

    *annotations* is the gate's own ceiling provenance
    (``{resource: {"pre": <session value>, "level": <ceiling bool>}}``).
    *host_switch_off* wraps the mapping in the host-resource-veto carrier the
    gate builds when ``allow_host_resources`` is false.
    """
    effective = _CeilingAnnotatedDict(grants)
    if annotations:
        effective._ceiling_annotations = annotations
    if host_switch_off:
        vetoed = _mark_host_resource_veto(effective)
        vetoed["host_bash"] = "banned"
        return vetoed
    return effective


class _RecordingBus:
    """Event bus that records every published event and auto-resolves it."""

    def __init__(self, approved=False):
        self.events = []
        self.approved = approved

    def publish(self, event):
        self.events.append(event)
        resolve_prompt(event.data["request_id"], self.approved)


def _check(required, effective, *, bus=None, is_worker=False):
    return check_required_categories(
        required,
        effective,
        TOOL,
        {"probe": True},
        "wired probe",
        event_bus=bus,
        agent_id="agent-1",
        session_id="session-1",
        is_worker_context=is_worker,
    )


# ── 1. vocabulary layer ────────────────────────────────────────────────────

def test_unknown_entry_refuses_and_never_prompts():
    bus = _RecordingBus(approved=True)
    ok, msg = _check(["git:teleport"], _eff({"git": {"read": "allow"}}), bus=bus)
    assert ok is False
    assert "Unknown entry 'teleport'" in msg
    assert bus.events == []


def test_unknown_resource_refuses_and_never_prompts():
    bus = _RecordingBus(approved=True)
    ok, msg = _check(["wormhole:use"], _eff({"git": {"read": "allow"}}), bus=bus)
    assert ok is False
    assert "Unknown category 'wormhole'" in msg
    assert bus.events == []


def test_malformed_requirement_without_a_colon_refuses():
    # A requirement with no ``:`` is a malformed declaration: it used to be
    # SKIPPED; the ordered decision now refuses it at the vocab layer.
    ok, msg = _check(["filesystem"], _eff({"filesystem": {"read": "allow"}}))
    assert ok is False
    assert "Unknown entry" in msg


# ── 2. ceiling layer ───────────────────────────────────────────────────────

def test_ceiling_false_refuses_without_prompt():
    bus = _RecordingBus(approved=True)
    effective = _eff(
        {"git": {"read": "allow"}},
        annotations={"git": {"pre": {"read": "allow"}, "level": False}},
    )
    ok, msg = _check(["git:read"], effective, bus=bus)
    assert ok is False
    assert "workspace ceiling" in msg
    assert bus.events == []


def test_ceiling_false_refuses_even_for_an_ask_entry():
    bus = _RecordingBus(approved=True)
    effective = _eff(
        {"git": {"read": "ask"}},
        annotations={"git": {"pre": {"read": "ask"}, "level": False}},
    )
    ok, msg = _check(["git:read"], effective, bus=bus)
    assert ok is False
    assert "workspace ceiling" in msg
    assert bus.events == []


# ── 3. host-execution switch ───────────────────────────────────────────────

def test_host_switch_off_refuses_without_prompt():
    bus = _RecordingBus(approved=True)
    effective = _eff({"host_bash": {"use": "allow"}}, host_switch_off=True)
    ok, msg = _check(["host_bash:use"], effective, bus=bus)
    assert ok is False
    # The gate names the layer that refused: the workspace host-resource
    # policy (the veto carrier overwrote the grant with ``banned``).
    assert "workspace host-resource policy" in msg
    assert bus.events == []


def test_host_switch_off_refuses_the_ee_solver_too():
    bus = _RecordingBus(approved=True)
    effective = _eff({"ee_solver": {"use": "allow"}}, host_switch_off=True)
    ok, msg = _check(["ee_solver:use"], effective, bus=bus)
    assert ok is False
    assert "allow_host_resources" in msg
    assert bus.events == []


# ── 4. session entry policy: allow / deny ──────────────────────────────────

def test_allow_permits():
    bus = _RecordingBus(approved=False)
    ok, msg = _check(
        ["git:read", "filesystem:write"],
        _eff({"git": {"read": "allow"}, "filesystem": {"write": "allow"}}),
        bus=bus,
    )
    assert (ok, msg) == (True, "")
    assert bus.events == []


def test_deny_refuses():
    bus = _RecordingBus(approved=True)
    ok, msg = _check(["git:read"], _eff({"git": {"read": "deny"}}), bus=bus)
    assert ok is False
    assert "git:read is denied by the session entry policy" in msg
    assert bus.events == []


def test_absent_entry_is_deny():
    ok, msg = _check(["filesystem:write"], _eff({"filesystem": {"read": "allow"}}))
    assert ok is False
    assert "filesystem:write is denied by the session entry policy" in msg


# ── 5. ask: operator prompt vs worker refusal ──────────────────────────────

def test_ask_operator_publishes_one_prompt_event_and_permits_on_approval():
    bus = _RecordingBus(approved=True)
    ok, msg = _check(["git:push"], _eff({"git": {"push": "ask"}}), bus=bus)
    assert (ok, msg) == (True, "")
    assert len(bus.events) == 1
    assert bus.events[0].data["capabilities"] == ["git:push"]
    assert bus.events[0].data["tool_name"] == TOOL


def test_ask_operator_denial_refuses():
    bus = _RecordingBus(approved=False)
    ok, msg = _check(["git:push"], _eff({"git": {"push": "ask"}}), bus=bus)
    assert ok is False
    assert "git:push" in msg
    assert len(bus.events) == 1


def test_ask_in_worker_context_refuses_without_prompt():
    bus = _RecordingBus(approved=True)
    ok, msg = _check(
        ["git:push"], _eff({"git": {"push": "ask"}}), bus=bus, is_worker=True
    )
    assert ok is False
    assert "worker context" in msg
    assert bus.events == []


# ── 6. stored ask on an entry whose ask_meaningful is false (§10.4) ────────

@pytest.mark.parametrize(
    "requirement, grant",
    [
        ("host_bash:use", {"host_bash": {"use": "ask"}}),
        ("container:use", {"container": {"use": "ask"}}),
        ("ee_solver:use", {"ee_solver": {"use": "ask"}}),
    ],
)
def test_ask_on_a_non_promptable_entry_refuses_with_no_prompt(requirement, grant):
    bus = _RecordingBus(approved=True)
    ok, msg = _check([requirement], _eff(grant), bus=bus)
    assert ok is False
    assert "ask_meaningful:false" in msg
    assert bus.events == []


# ── 7. no entry implies another ────────────────────────────────────────────

def test_commit_all_branches_allow_does_not_permit_commit_on_feature_branches():
    effective = _eff({"git": {"read": "allow", "commit_all_branches": "allow"}})
    ok, msg = _check(["git:commit_on_feature_branches"], effective)
    assert ok is False
    assert "git:commit_on_feature_branches is denied by the session entry policy" in msg


def test_commit_on_feature_branches_allow_does_not_permit_commit_all_branches():
    effective = _eff(
        {"git": {"read": "allow", "commit_on_feature_branches": "allow"}}
    )
    ok, msg = _check(["git:commit_all_branches"], effective)
    assert ok is False
    assert "git:commit_all_branches is denied by the session entry policy" in msg


# ── 8. the decision is the ordered one (first refusing layer wins) ─────────

def test_ceiling_layer_is_named_before_the_session_entry_policy():
    effective = _eff(
        {"git": {"read": "deny"}},
        annotations={"git": {"pre": {"read": "deny"}, "level": False}},
    )
    ok, msg = _check(["git:read"], effective)
    assert ok is False
    assert "workspace ceiling" in msg
    assert "denied by the session entry policy" not in msg


def test_requirement_list_is_checked_in_declaration_order():
    effective = _eff({"git": {"read": "allow"}, "filesystem": {"write": "deny"}})
    ok, msg = _check(["git:read", "filesystem:write"], effective)
    assert ok is False
    assert "filesystem:write" in msg


# ── 9. the gate never widens an entry map through JSON round-trip ──────────

def test_effective_mapping_is_read_not_mutated():
    effective = _eff({"git": {"read": "allow"}})
    before = json.dumps(dict(effective), sort_keys=True)
    assert _check(["git:read"], effective) == (True, "")
    assert json.dumps(dict(effective), sort_keys=True) == before
