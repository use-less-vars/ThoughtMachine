"""P1 step A — the GATE-DERIVED offered tool set is the BASE of the runtime list.

``security_gate.allowed_tool_names(effective, tool_classes)`` answers one
question: which tool classes would the security gate actually OFFER for this
session's effective profile?  A tool is offerable only when a params-less PROBE
of its requirements (``offer_probe_arguments()`` -> ``get_required_categories()``)
passes ``check_required_categories``.  Everything downstream can then only
NARROW that set.

G1. A category the effective profile DENIES -> the tool is not offered.
G2. A category the effective profile ALLOWS -> the tool is offered.
G3. A deny-all effective profile offers nothing that requires a category, while
    the category-free tools stay offered (control: the set is not trivially
    empty for a real profile).
G4. An ``ask``-gated category is refused WITHOUT prompting: nothing is
    published and no pending request is registered.
G5. A probe that RAISES is fail-soft: the tool is still offered and the count
    is reported in exactly ONE warning (never silent).
G6. ``get_filtered_tool_classes(gate_names=...)`` only NARROWS: it intersects
    with ``enabled_tools`` (and never grants), accepts the legacy name
    spellings, and ``gate_names=None`` keeps today's result byte-identical.
G7. A tool with SEVERAL requirement sets is offered when ANY ONE of them is
    grantable (``get_required_category_variants`` ORed) -- GitWriteTool under a
    ``write_on_feature_branch`` grant survives, whose params-less UNION fails.
G8. A gate wipe-out in ``get_filtered_tool_classes`` is LOGGED, never silent.

Hermetic: pure config filtering plus the real gate against a real effective
permission dict.  No event bus, no prompt, no container, no network.
"""

from __future__ import annotations

import pytest

import agent.config.models as models_mod
import security.security_gate as gate_mod
from agent.config.models import AgentConfig
from security.security_gate import allowed_tool_names, get_effective_permissions
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities
from tools import SIMPLIFIED_TOOL_CLASSES
from tools.git_info_tool import GitReadTool

_BY_NAME = {cls.__name__: cls for cls in SIMPLIFIED_TOOL_CLASSES}

FILE_EDITOR = _BY_NAME["FileEditor"]  # probe {} -> ["filesystem:write"]
GLOB_TOOL = _BY_NAME["GlobTool"]  # probe {} -> ["filesystem:read"]
CI_READ = _BY_NAME["CiReadTool"]  # probe {} -> ["ci:read"]
GIT_READ = _BY_NAME["GitReadTool"]  # probe {} -> ["git:read"]


def _eff(**session):
    """The REAL effective dict for a session profile (defaults: minimal)."""
    return get_effective_permissions(SessionPermissions(**session), WorkspaceCapabilities())


def _deny_all():
    return _eff(
        container=False,
        network="banned",
        filesystem="banned",
        git="banned",
        mcp="banned",
        host_bash="banned",
        ci="banned",
        credential="banned",
        visual="banned",
    )


# ---------------------------------------------------------------------------
# G1 / G2. The gate decides: denied is dropped, allowed is offered
# ---------------------------------------------------------------------------


def test_denied_category_is_not_offered():
    """Default profile: ``filesystem`` is read-only, so the write probe is out."""
    assert _eff()["filesystem"]["write"] == "deny"

    assert allowed_tool_names(_eff(), [FILE_EDITOR]) == frozenset()


def test_allowed_category_is_offered():
    assert _eff(filesystem="write")["filesystem"]["write"] == "allow"

    assert allowed_tool_names(_eff(filesystem="write"), [FILE_EDITOR]) == frozenset(
        {"FileEditor"}
    )


def test_offered_names_are_the_stable_tool_names():
    """The returned identifier is ``tool_name()``, not the class ``__name__``."""
    offered = allowed_tool_names(_eff(filesystem="write"), [FILE_EDITOR, GIT_READ])

    assert set(offered) == {"FileEditor", "git_read"}
    assert isinstance(offered, frozenset)


# ---------------------------------------------------------------------------
# G3. A deny-all profile offers nothing category-gated; the control is non-empty
# ---------------------------------------------------------------------------


def test_deny_all_profile_offers_no_category_gated_tool():
    deny_all = _deny_all()

    assert (
        allowed_tool_names(deny_all, [FILE_EDITOR, GLOB_TOOL, CI_READ, GIT_READ])
        == frozenset()
    )


def test_control_category_free_tools_stay_offered():
    """Control: the deny-all set is empty only because those tools NEED a grant.

    A category-free tool (``Respond`` with no ``report_body``) requires nothing,
    so it must survive even a deny-all profile -- and every real class must
    probe cleanly (no fail-soft warning).
    """
    deny_all = _deny_all()

    assert "Respond" in allowed_tool_names(deny_all, SIMPLIFIED_TOOL_CLASSES)
    assert "FileEditor" not in allowed_tool_names(deny_all, SIMPLIFIED_TOOL_CLASSES)

    # A real, non-degenerate profile offers a real tool set.
    offered = allowed_tool_names(_eff(), SIMPLIFIED_TOOL_CLASSES)
    assert len(offered) > 0
    assert "Respond" in offered


# ---------------------------------------------------------------------------
# G4. An ``ask``-gated category is refused without prompting
# ---------------------------------------------------------------------------


def test_ask_gated_category_is_refused_without_prompting(monkeypatch):
    """The probe never asks: nothing is published, nothing is left pending."""
    published = []
    monkeypatch.setattr(
        gate_mod, "SecurityPromptEvent", lambda **kwargs: published.append(kwargs)
    )
    before = dict(gate_mod._pending_security_requests or {})

    offered = allowed_tool_names(_eff(filesystem="ask"), [FILE_EDITOR])

    assert offered == frozenset()
    assert published == []
    assert dict(gate_mod._pending_security_requests or {}) == before


# ---------------------------------------------------------------------------
# G5. A broken probe is fail-soft and LOUD (one warning, naming the count)
# ---------------------------------------------------------------------------


def _warnings(monkeypatch):
    calls = []

    def _record(message, *args, **kwargs):
        calls.append(message % args if args else message)

    monkeypatch.setattr(gate_mod.logger, "warning", _record)
    return calls


class _BoomingProbe:
    @classmethod
    def tool_name(cls):
        return "booming_probe"

    @classmethod
    def offer_probe_arguments(cls):
        return {}

    @classmethod
    def get_required_categories(cls, params=None):
        raise RuntimeError("probe exploded")


class _BoomingArguments:
    @classmethod
    def tool_name(cls):
        return "booming_arguments"

    @classmethod
    def offer_probe_arguments(cls):
        raise RuntimeError("offer_probe_arguments exploded")

    @classmethod
    def get_required_categories(cls, params=None):
        return ["filesystem:write"]


@pytest.mark.parametrize("boom", [_BoomingProbe, _BoomingArguments])
def test_broken_probe_still_offers_the_tool_and_warns_once(monkeypatch, boom):
    calls = _warnings(monkeypatch)

    offered = allowed_tool_names(_deny_all(), [boom])

    assert offered == frozenset({boom.tool_name()})
    assert len(calls) == 1, calls
    assert "1 tool class" in calls[0]
    assert boom.tool_name() in calls[0]


def test_healthy_probe_warns_never(monkeypatch):
    calls = _warnings(monkeypatch)

    allowed_tool_names(_eff(), SIMPLIFIED_TOOL_CLASSES)

    assert calls == []


# ---------------------------------------------------------------------------
# G6. ``gate_names`` only NARROWS the runtime list
# ---------------------------------------------------------------------------


def _cfg(**kwargs):
    kwargs.setdefault("mode", "custom")
    return AgentConfig(**kwargs)


def test_gate_names_intersects_with_enabled_tools():
    cfg = _cfg(enabled_tools=["FileEditor", "GlobTool"])

    assert cfg.get_filtered_tool_classes(gate_names=["FileEditor"]) == [FILE_EDITOR]


def test_gate_names_accepts_any_iterable_of_names():
    cfg = _cfg(enabled_tools=["FileEditor", "GlobTool"])

    assert cfg.get_filtered_tool_classes(gate_names=frozenset({"GlobTool"})) == [GLOB_TOOL]


def test_gate_names_never_grants():
    """A gate name outside ``enabled_tools`` cannot resurrect a tool."""
    cfg = _cfg(enabled_tools=["FileEditor"])

    kept = cfg.get_filtered_tool_classes(
        gate_names=["FileEditor", "GlobTool", "DateTimeTool"]
    )

    assert kept == [FILE_EDITOR]


def test_gate_names_alone_does_not_grant_anything():
    """The gate-derived set is a BASE, not a grant list."""
    cfg = _cfg(enabled_tools=[])

    assert cfg.get_filtered_tool_classes(gate_names=["FileEditor"]) == []


def test_gate_names_aliases_legacy_class_names():
    """A legacy class name in the gate set still matches the stable tool name."""
    cfg = _cfg(enabled_tools=["git_read"])

    assert cfg.get_filtered_tool_classes(gate_names=["GitInfoTool"]) == [GitReadTool]


def test_gate_names_none_keeps_todays_result():
    """``gate_names=None`` is inert: exactly the pre-existing filtering."""
    cfg = _cfg(enabled_tools=["FileEditor", "GlobTool"])

    assert cfg.get_filtered_tool_classes() == [FILE_EDITOR, GLOB_TOOL]
    assert cfg.get_filtered_tool_classes(gate_names=None) == cfg.get_filtered_tool_classes()


def test_gate_derived_set_bounds_the_runtime_tool_list():
    """End to end: the gate outcome is an upper bound on what can be handed out."""
    offered = allowed_tool_names(_eff(), SIMPLIFIED_TOOL_CLASSES)
    cfg = _cfg(enabled_tools=[cls.tool_name() for cls in SIMPLIFIED_TOOL_CLASSES])

    kept = cfg.get_filtered_tool_classes(gate_names=offered)

    assert {cls.tool_name() for cls in kept} <= offered
    assert FILE_EDITOR not in kept  # filesystem:write is denied by this profile
    assert len(kept) > 0


# ---------------------------------------------------------------------------
# G7. A tool with several requirement sets is offered when ANY ONE is grantable
# ---------------------------------------------------------------------------

GIT_WRITE = _BY_NAME["GitWriteTool"]  # tool_name() == "git_write"


def test_git_write_is_offered_on_a_feature_branch_grant():
    """The params-less UNION is denied here; exactly one variant is granted."""
    eff = _eff(git="write_on_feature_branch", filesystem="write")
    assert eff["git"]["commit_on_feature_branches"] == "allow"
    assert eff["git"]["commit_all_branches"] == "deny"
    # The ANDed union probe would refuse GitWriteTool outright.
    assert "git:commit_all_branches" in GIT_WRITE.get_required_categories({})

    assert allowed_tool_names(eff, [GIT_WRITE]) == frozenset({"git_write"})


def test_git_write_is_not_offered_when_no_shape_is_grantable():
    """Default profile: every git write shape needs filesystem:write."""
    assert allowed_tool_names(_eff(), [GIT_WRITE]) == frozenset()


class _MultiVariant:
    """One grantable shape among two; the params-less UNION is denied."""

    @classmethod
    def tool_name(cls):
        return "multi_variant"

    @classmethod
    def get_required_categories(cls, params=None):
        return ["filesystem:read", "git:push"]

    @classmethod
    def get_required_category_variants(cls, params=None):
        return [["filesystem:read"], ["git:push"]]


def test_one_grantable_variant_offers_the_tool():
    """filesystem:read is allowed, git:push is not -> the tool is OFFERED."""
    assert allowed_tool_names(_eff(), [_MultiVariant]) == frozenset({"multi_variant"})


def test_every_variant_denied_is_not_offered():
    assert allowed_tool_names(_deny_all(), [_MultiVariant]) == frozenset()


# ---------------------------------------------------------------------------
# G8. A gate wipe-out is logged, never silent
# ---------------------------------------------------------------------------


def test_gate_wipe_out_logs_a_warning(monkeypatch):
    calls = []
    monkeypatch.setattr(
        models_mod, "log", lambda level, cat, msg: calls.append((level, msg))
    )
    cfg = _cfg(enabled_tools=[cls.tool_name() for cls in SIMPLIFIED_TOOL_CLASSES])

    assert cfg.get_filtered_tool_classes(gate_names=[]) == []
    assert len(calls) == 1, calls
    assert calls[0][0] == "WARNING"
    assert "EMPTY" in calls[0][1]
    assert "dropping " in calls[0][1]
    assert "tool(s)" in calls[0][1]
    assert "FileEditor" in calls[0][1]


def test_gate_kept_tools_log_nothing(monkeypatch):
    calls = []
    monkeypatch.setattr(
        models_mod, "log", lambda level, cat, msg: calls.append((level, msg))
    )
    cfg = _cfg(enabled_tools=[cls.tool_name() for cls in SIMPLIFIED_TOOL_CLASSES])

    assert cfg.get_filtered_tool_classes(gate_names=["FileEditor"]) == [FILE_EDITOR]
    assert calls == []
