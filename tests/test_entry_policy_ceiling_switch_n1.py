"""Slice N+1 / chunk 2c — ceiling, host switch and contradiction for ENTRY MAPS.

Three literal pins, all against the REAL code:

1. ``apply_workspace_ceiling`` caps an ENTRY-MAP session grant PER RESOURCE
   ONLY: a permitting (or unannotated) ceiling passes the entries through
   UNCHANGED (no entry widened, none dropped), a denying ceiling denies every
   entry of that resource.  The mapping is never pushed through the level axis
   (``parse_permission`` cannot read it and used to fail the WHOLE resource
   closed into all-banned).
2. The workspace host-execution switch is READ from its single owner
   (``tools.host_resource_policy.workspace_allows_host_resources``), never
   inferred from the veto carrier -- a session whose ``host_bash`` was already
   refused carries no carrier while the switch is still OFF.
3. Entry-map refusals name the ceiling at the ``ceiling`` layer (and say the
   SESSION granted the entry), and carry no ceiling note at any other layer.
"""

from __future__ import annotations

import pytest

import tools.host_resource_policy as host_resource_policy
from security.resource_catalog import ENTRY_VOCAB
from security.security_gate import (
    _CeilingAnnotatedDict,
    _mark_host_resource_veto,
    apply_workspace_ceiling,
    check_required_categories,
    resolve_prompt,
)
from thoughtmachine.security import evaluate_entry_policy

TOOL = "CeilingProbeTool"


def _eff(grants, annotations=None, host_switch_off=False):
    effective = _CeilingAnnotatedDict(grants)
    if annotations:
        effective._ceiling_annotations = annotations
    if host_switch_off:
        vetoed = _mark_host_resource_veto(effective)
        vetoed["host_bash"] = "banned"
        return vetoed
    return effective


class _RecordingBus:
    def __init__(self, approved=True):
        self.events = []
        self.approved = approved

    def publish(self, event):
        self.events.append(event)
        resolve_prompt(event.data["request_id"], self.approved)


def _check(required, effective, *, bus=None, workspace_id=""):
    return check_required_categories(
        required,
        effective,
        TOOL,
        {"probe": True},
        "ceiling probe",
        event_bus=bus,
        agent_id="agent-1",
        session_id="session-1",
        workspace_id=workspace_id,
    )


# ── 1. apply_workspace_ceiling: per-RESOURCE cap for entry maps ──────────────

def test_permitting_ceiling_keeps_every_entry_of_the_map():
    session = {"git": {"read": "allow", "push": "allow"}}
    capped = apply_workspace_ceiling({"git": True}, session)
    assert capped["git"] == {"read": "allow", "push": "allow"}


def test_denying_ceiling_denies_every_entry_of_the_map():
    session = {"git": {"read": "allow", "push": "allow"}}
    capped = apply_workspace_ceiling({"git": False}, session)
    assert set(capped["git"]) == set(ENTRY_VOCAB["git"])
    assert all(policy == "deny" for policy in capped["git"].values())
    assert capped["git"]["read"] == "deny"
    assert capped["git"]["push"] == "deny"


def test_unannotated_resource_survives_untouched():
    session = {"filesystem": {"read": "allow"}, "git": {"read": "allow"}}
    capped = apply_workspace_ceiling({"git": True}, session)
    assert capped["filesystem"] == {"read": "allow"}
    assert capped["git"] == {"read": "allow"}


def test_ceiling_never_widens_nor_drops_an_entry():
    session = {"git": {"read": "ask"}}
    capped = apply_workspace_ceiling({"git": True}, session)
    assert capped["git"] == {"read": "ask"}
    assert "push" not in capped["git"]


def test_entry_map_ceiling_does_not_mutate_the_session_argument():
    session = {"git": {"read": "allow", "push": "allow"}}
    capped = apply_workspace_ceiling({"git": True}, session)
    capped["git"]["read"] = "deny"
    assert session["git"]["read"] == "allow"


def test_denying_ceiling_denies_a_container_entry_map():
    session = {"container": {"use": "allow"}}
    capped = apply_workspace_ceiling({"container": False}, session)
    assert capped["container"] == {"use": "deny"}


# ── 2. the host-execution switch is READ, never inferred from the carrier ────

def test_evaluate_entry_policy_defaults_the_switch_to_refuse():
    """``host_switch_ok`` omitted == no reading supplied == fail closed."""
    decision = evaluate_entry_policy(
        "host_bash",
        "use",
        {"host_bash": {"use": "allow"}},
        {"host_bash": True},
        is_worker=False,
    )
    assert decision.allowed is False
    assert decision.prompt is False
    assert decision.layer == "host_switch"
    assert "allow_host_resources=false" in decision.reason


def test_gate_reads_the_switch_even_without_the_veto_carrier(monkeypatch):
    """host_bash:use allow, NO veto carrier, switch OFF -> refused, no prompt."""
    monkeypatch.setattr(
        host_resource_policy, "workspace_allows_host_resources", lambda wid: False
    )
    bus = _RecordingBus(approved=True)
    effective = _eff({"host_bash": {"use": "allow"}})  # no veto carrier
    ok, msg = _check(["host_bash:use"], effective, bus=bus, workspace_id="ws-off")
    assert ok is False
    assert "allow_host_resources" in msg
    assert "host execution is disabled" in msg
    assert bus.events == []


def test_gate_allows_host_bash_when_the_switch_is_on(monkeypatch):
    monkeypatch.setattr(
        host_resource_policy, "workspace_allows_host_resources", lambda wid: True
    )
    ok, msg = _check(
        ["host_bash:use"],
        _eff({"host_bash": {"use": "allow"}}),
        workspace_id="ws-on",
    )
    assert (ok, msg) == (True, "")


def test_gate_switch_off_also_gates_ee_solver(monkeypatch):
    monkeypatch.setattr(
        host_resource_policy, "workspace_allows_host_resources", lambda wid: False
    )
    bus = _RecordingBus(approved=True)
    ok, msg = _check(
        ["ee_solver:use"],
        _eff({"ee_solver": {"use": "allow"}}),
        bus=bus,
        workspace_id="ws-off",
    )
    assert ok is False
    assert "allow_host_resources" in msg
    assert bus.events == []


def test_switch_reader_that_denies_wins_over_an_absent_workspace_id():
    """An explicit host_switch_ok verdict is never second-guessed."""
    ok, msg = check_required_categories(
        ["host_bash:use"],
        _eff({"host_bash": {"use": "allow"}}),
        TOOL,
        {},
        "probe",
        host_switch_ok=False,
    )
    assert ok is False
    assert "allow_host_resources" in msg


# ── 3. ceiling notes and the session-exceeds-ceiling contradiction ───────────

def test_ceiling_layer_refusal_names_the_ceiling_and_the_session_grant():
    effective = _eff(
        {"git": {"read": "allow"}},
        annotations={"git": {"pre": {"read": "allow"}, "level": False}},
    )
    ok, msg = _check(["git:read"], effective)
    assert ok is False
    assert "(workspace ceiling: false)" in msg
    assert "the session grants git:read" in msg


def test_non_ceiling_layer_refusal_carries_no_ceiling_note():
    effective = _eff(
        {"git": {"read": "allow", "push": "deny"}},
        annotations={"git": {"pre": {"read": "allow"}, "level": True}},
    )
    ok, msg = _check(["git:push"], effective)
    assert ok is False
    assert "workspace ceiling" not in msg
    assert "denied by the session entry policy" in msg


@pytest.mark.parametrize("entry", ["read", "push"])
def test_ceiling_contradiction_is_reported_for_any_denied_entry(entry):
    effective = _eff(
        {"git": {"read": "allow", "push": "allow"}},
        annotations={"git": {"pre": {"read": "allow"}, "level": False}},
    )
    ok, msg = _check([f"git:{entry}"], effective)
    assert ok is False
    assert f"the session grants git:{entry}" in msg
