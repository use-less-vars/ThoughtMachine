"""
Workspace ceilings never fabricate interactive 'ask' grants (prompt gating).

The workspace permission ceiling (``workspace_permissions``) is BINARY: it
either PERMITS a resource grain whole or DENIES it whole.  A ceiling
therefore never caps a grant to some lower rung of a scale -- and it may
never CREATE an effective ``ask`` value: interactive prompting is reserved
for genuine session-level ``ask`` grants, which a permitting ceiling passes
through unchanged.  The permit token for ``host_bash`` is ``allow`` (or the
boolean ``True``); ``ask`` is a session-level level and never a ceiling, so
an ``ask`` ceiling DENIES (``banned``).

Mechanism under test: ``apply_workspace_ceiling`` (ceiling × session merge)
and ``check_required_categories`` with a ``NullEventBus`` (worker context) --
an effective ``ask`` requirement must resolve to a hard worker-context
denial ("ask requires interactive approval; not available in worker
context"), never to a blocking interactive prompt inside tests.

NOTE: the requirement must use the spelling the host_bash tool itself
declares for its category: ``host_bash:allow`` (``HostBashTool.
required_categories``).  Under per-grain ordering ``host_bash`` has its own
ladder (banned < ask < allow), so an ``ask`` grant sits BELOW the ``allow``
requirement and is routed into the prompt flow -- which in worker context is
a hard denial.  ``host_bash:execute`` is no level of the host_bash ladder at
all, so it hard-denies as an unknown token BEFORE the ask branch is reached
(the denial names neither a prompt nor the session grant); it is therefore
not a spelling that can exercise the ask path.

Full battery (this file + the neighbouring ceiling suites) is green:

    python -m pytest -q tests/security/test_ceiling_prompt_gating.py \
        tests/security/test_ceiling_resource_denial_messages.py \
        tests/security/test_ceiling_denial_messages.py \
        tests/security/test_security_gate.py tests/test_security_gate_disk.py \
        tests/test_workspace_permissions.py tests/test_tool_executor.py \
        tests/test_worker_disk_mode_inheritance.py \
        tests/test_host_bash_tool.py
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

from agent.events import NullEventBus
from security.security_gate import (
    apply_workspace_ceiling,
    check_required_categories,
    get_effective_permissions,
)
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities

_PERMISSIVE_CAPS = WorkspaceCapabilities()  # fully permissive defaults


def _run_gate(required, effective, **kwargs):
    """Run a single-requirement gate check through the worker NullEventBus."""
    return check_required_categories(
        required,
        effective,
        tool_name="ProbeTool",
        tool_args={},
        description="probe",
        event_bus=NullEventBus(),
        **kwargs,
    )


# ──────────────────────────────────────────────────────────────────────────
# 1. Full-grant levels execute without any prompt
# ──────────────────────────────────────────────────────────────────────────
class TestAllowLevelExecutesWithoutPrompt:
    def test_host_bash_allow_grant_runs_without_prompt(self, monkeypatch):
        # A host-resource-enabled workspace is assumed: the orthogonal
        # allow_host_resources policy is stubbed True to isolate the
        # allow/ceiling mechanics under test.
        monkeypatch.setattr(
            "tools.host_resource_policy.workspace_allows_host_resources",
            lambda _ws: True,
        )
        # No ceiling -> plain dict on the common path. The requirement is
        # 'host_bash:allow' (exact match: host_bash has no ranked ladder, so
        # the display spelling 'host_bash:execute' would never be satisfied
        # by an allow grant -- the tool gates that spelling in-tool).
        eff = get_effective_permissions(
            SessionPermissions(host_bash="allow", network="write"),
            _PERMISSIVE_CAPS,
        )
        assert type(eff) is dict
        ok, msg = _run_gate(["host_bash:allow"], eff)
        assert ok is True
        assert msg == ""

    def test_network_write_grant_runs_without_prompt(self):
        eff = get_effective_permissions(
            SessionPermissions(host_bash="allow", network="write"),
            _PERMISSIVE_CAPS,
        )
        ok, msg = _run_gate(["network:write"], eff)
        assert ok is True
        assert msg == ""


# ──────────────────────────────────────────────────────────────────────────
# 2. Genuine session-level ask survives an equal ceiling, and worker context
#    denies it as a prompt-gated requirement (never blocks silently).
# ──────────────────────────────────────────────────────────────────────────
class TestGenuineAskPreservedAndWorkerDenied:
    def test_permitting_ceiling_passes_session_ask_through(self, monkeypatch):
        # Host-resource-enabled workspace assumed (stub the orthogonal
        # allow_host_resources policy) to isolate the ceiling mechanics.
        monkeypatch.setattr(
            "tools.host_resource_policy.workspace_allows_host_resources",
            lambda _ws: True,
        )
        # A BINARY ceiling permits the whole grain: the permitting ceiling
        # leaves the session's own ask grant untouched.
        assert apply_workspace_ceiling(
            {"host_bash": "allow"}, {"host_bash": "ask"}
        ) == {"host_bash": "ask"}

        eff = get_effective_permissions(
            SessionPermissions(host_bash="ask"),
            _PERMISSIVE_CAPS,
            {"host_bash": "allow"},
        )
        # The stored scalar ``ask`` migrates to the two-axis pair on the way
        # into SessionPermissions; the permitting ceiling permits the grain
        # whole, so the session's own ask LEVEL and POLICY survive.
        assert eff["host_bash"] == {"level": "ask", "policy": "ask"}
        # Permitting ceiling -> no restriction applied -> plain dict (no
        # _ceiling_annotations provenance to carry).
        assert type(eff) is dict

    def test_ask_grant_in_worker_context_denies_without_blocking(self, monkeypatch):
        # Host-resource-enabled workspace assumed (stub the orthogonal
        # allow_host_resources policy) to isolate the worker-context ask path.
        monkeypatch.setattr(
            "tools.host_resource_policy.workspace_allows_host_resources",
            lambda _ws: True,
        )
        # The ceiling PERMITS the grain (binary), so the session's own ask
        # grant is what the gate sees below.
        eff = get_effective_permissions(
            SessionPermissions(host_bash="ask"),
            _PERMISSIVE_CAPS,
            {"host_bash": "allow"},
        )
        # The requirement is the level the host_bash tool actually declares
        # (``host_bash:allow``): under per-grain ordering it sits ABOVE the
        # ``ask`` grant, so the gate routes into the prompt/ask branch.
        ok, msg = _run_gate(["host_bash:allow"], eff)
        assert ok is False
        assert (
            "ask requires interactive approval; not available in worker context"
            in msg
        )
        # The ask itself is legitimate: no hard "session allows banned" style
        # denial is fabricated by the ceiling merge.
        assert "session allows" not in msg


# ──────────────────────────────────────────────────────────────────────────
# 3. A banned ceiling denies outright, never routing into the prompt flow.
# ──────────────────────────────────────────────────────────────────────────
class TestBannedCeilingDeniesWithoutPrompt:
    def test_banned_ceiling_over_allow_grant_denies_directly(self):
        assert apply_workspace_ceiling(
            {"host_bash": "banned"}, {"host_bash": "allow"}
        ) == {"host_bash": "banned"}

        eff = get_effective_permissions(
            SessionPermissions(host_bash="allow"),
            _PERMISSIVE_CAPS,
            {"host_bash": "banned"},
        )
        assert eff["host_bash"] == "banned"

        ok, msg = _run_gate(["host_bash:allow"], eff)
        assert ok is False
        assert (
            "Session permission for host_bash is allow, but workspace ceiling "
            "is false." in msg
        )
        # Hard denial — the ask/prompt branch must never be reached.
        assert "ask requires interactive" not in msg


# ──────────────────────────────────────────────────────────────────────────
# 4. An ask ceiling is NOT a ceiling: 'ask' is a session-level level, so it
#    DENIES every grant (banned), whichever scale the resource sits on.
# ──────────────────────────────────────────────────────────────────────────
class TestAskCeilingIsNotACeilingAndDenies:
    def test_host_bash_ask_ceiling_denies_allow_grant(self):
        # 'ask' is a session-level level and never a ceiling, so an ask
        # ceiling DENIES: the binary ceiling drops the whole grain to
        # 'banned' -- never emitting 'ask' (which would route every
        # host_bash call into the interactive prompt flow and effectively
        # RAISE the operator's ceiling).
        assert apply_workspace_ceiling(
            {"host_bash": "ask"}, {"host_bash": "allow"}
        ) == {"host_bash": "banned"}

    def test_network_ask_ceiling_denies_write_grant(self):
        # The shared scale is no exception: an ask ceiling is not a ceiling,
        # so it DENIES the write grant outright instead of fabricating an
        # ask tier below it.
        assert apply_workspace_ceiling(
            {"network": "ask"}, {"network": "write"}
        ) == {"network": "banned"}

    def test_capped_allow_annotates_ceiling_deny_but_stays_banned(
        self, monkeypatch
    ):
        # Host-resource-enabled workspace assumed (stub the orthogonal
        # allow_host_resources policy) to isolate the ceiling mechanics.
        monkeypatch.setattr(
            "tools.host_resource_policy.workspace_allows_host_resources",
            lambda _ws: True,
        )
        eff = get_effective_permissions(
            SessionPermissions(host_bash="allow"),
            _PERMISSIVE_CAPS,
            {"host_bash": "ask"},
        )
        assert eff["host_bash"] == "banned"
        ann = getattr(eff, "_ceiling_annotations", None)
        assert ann is not None
        # Provenance says the pre-ceiling grant was allow and the restricting
        # ceiling's NORMALISED binary level is "false" -- the effective value
        # is banned, so no prompt can ever be fabricated from it.
        assert ann["host_bash"] == {"pre": "allow", "level": "false"}
        ok, msg = _run_gate(["host_bash:allow"], eff)
        assert ok is False
        assert "ask requires interactive" not in msg
        assert (
            "Session permission for host_bash is allow, but workspace ceiling "
            "is false." in msg
        )


# ──────────────────────────────────────────────────────────────────────────
# 5. A ceiling-caused denial message names the ceiling level.
# ──────────────────────────────────────────────────────────────────────────
class TestCeilingDenialMessageCarriesSuffix:
    def test_network_ceiling_caused_denial_names_ceiling(self):
        # EVERY denying ceiling denies identically: the normalised binary
        # ceiling level is "false", and the ceiling-caused denial text names
        # that value.
        eff = get_effective_permissions(
            SessionPermissions(network="write"),
            _PERMISSIVE_CAPS,
            {"network": "banned"},
        )
        assert eff["network"] == "banned"
        assert getattr(eff, "_ceiling_annotations", {}).get("network") == {
            "pre": "write",
            "level": "false",
        }

        ok, msg = _run_gate(["network:write"], eff)
        assert ok is False
        assert (
            "Session permission for network is write, but workspace ceiling "
            "is false." in msg
        )
        assert json.loads(json.dumps(msg)) == msg  # JSON-safe string
