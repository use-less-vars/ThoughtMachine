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
        # No ceiling -> plain dict on the common path.  Old pin: the
        # requirement was the legacy level spelling 'host_bash:allow'.  In the
        # ENTRY-POLICY model every requirement is a declared resource:entry and
        # host_bash declares the single entry ``use``.
        eff = get_effective_permissions(
            SessionPermissions(host_bash="allow", network="write"),
            _PERMISSIVE_CAPS,
        )
        assert type(eff) is dict
        assert eff["host_bash"] == {"use": "allow"}
        ok, msg = _run_gate(["host_bash:use"], eff)
        assert ok is True
        assert msg == ""

    def test_network_write_grant_runs_without_prompt(self):
        eff = get_effective_permissions(
            SessionPermissions(host_bash="allow", network="write"),
            _PERMISSIVE_CAPS,
        )
        # Old pin: requirement "network:write" (legacy level spelling).
        assert eff["network"] == {"use": "allow"}
        ok, msg = _run_gate(["network:use"], eff)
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
        # Old pin: eff["host_bash"] == {"level": "ask", "policy": "ask"}.
        # The stored scalar ``ask`` migrates to the entry MAP on the way into
        # SessionPermissions; the permitting ceiling permits the grain whole,
        # so the session's own ask POLICY survives on the ``use`` entry.
        assert eff["host_bash"] == {"use": "ask"}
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
        # Old pin: requirement "host_bash:allow" routed into the prompt flow.
        # In the ENTRY-POLICY model the requirement is the DECLARED entry and
        # ``ask`` is NOT a meaningful policy for ``host_bash:use``
        # (ENTRY_VOCAB["host_bash"]["use"]["ask_meaningful"] is False), so the
        # gate refuses it outright -- no prompt can be shown for it.  That is
        # still a hard, non-blocking denial.
        ok, msg = _run_gate(["host_bash:use"], eff)
        assert ok is False
        assert msg == (
            "Permission denied: Tool requires host_bash:use, host_bash:use is "
            "set to 'ask' but ask is not meaningful for this entry "
            "(ask_meaningful:false) \u2014 no prompt can be shown for it; "
            "refused."
        )
        # The ask itself is legitimate: no hard "session allows banned" style
        # denial is fabricated by the ceiling merge.
        assert "session allows" not in msg

    def test_ask_grant_in_worker_context_denies_without_blocking_network(self):
        # The genuinely ask-MEANINGFUL entry: ``network:use``
        # (ENTRY_VOCAB["network"]["use"]["ask_meaningful"] is True).  A session
        # ``ask`` grant reaches the prompt branch and worker context
        # (NullEventBus) turns it into a hard, non-blocking denial.
        eff = get_effective_permissions(
            SessionPermissions(network="ask"),
            _PERMISSIVE_CAPS,
        )
        assert eff["network"] == {"use": "ask"}
        ok, msg = _run_gate(["network:use"], eff)
        assert ok is False
        assert msg == (
            "Permission denied: network:use required by 'ProbeTool' \u2014 ask "
            "requires interactive approval; not available in worker context."
        )


# ──────────────────────────────────────────────────────────────────────────
# 3. A banned ceiling denies outright, never routing into the prompt flow.
# ──────────────────────────────────────────────────────────────────────────
class TestBannedCeilingDeniesWithoutPrompt:
    def test_banned_ceiling_over_allow_grant_denies_directly(self, monkeypatch):
        # Host-resource-enabled workspace assumed (stub the orthogonal
        # allow_host_resources policy) so the CEILING layer is the denier.
        monkeypatch.setattr(
            "tools.host_resource_policy.workspace_allows_host_resources",
            lambda _ws: True,
        )
        assert apply_workspace_ceiling(
            {"host_bash": "banned"}, {"host_bash": "allow"}
        ) == {"host_bash": "banned"}

        eff = get_effective_permissions(
            SessionPermissions(host_bash="allow"),
            _PERMISSIVE_CAPS,
            {"host_bash": "banned"},
        )
        # Old pin: eff["host_bash"] == "banned" (legacy scalar).
        assert eff["host_bash"] == {"use": "deny"}

        ok, msg = _run_gate(["host_bash:use"], eff)
        assert ok is False
        # Old pin: "Session permission for host_bash is allow, but workspace
        # ceiling is false."  The entry-policy gate names the ceiling layer and
        # the normalised binary ceiling level instead.
        assert msg == (
            "Permission denied: Tool requires host_bash:use, host_bash:use "
            "refused by the workspace ceiling (host_bash is not allowed in "
            "this workspace). (workspace ceiling: false)"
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
        # Old pin: eff["host_bash"] == "banned" (legacy scalar).
        assert eff["host_bash"] == {"use": "deny"}
        ann = getattr(eff, "_ceiling_annotations", None)
        assert ann is not None
        # Old pin: {"pre": "allow", "level": "false"}.  Provenance says the
        # pre-ceiling grant was allow (now an entry MAP) and the restricting
        # ceiling's NORMALISED binary level is "false" -- the effective value
        # is deny, so no prompt can ever be fabricated from it.
        assert ann["host_bash"] == {"pre": {"use": "allow"}, "level": "false"}
        ok, msg = _run_gate(["host_bash:use"], eff)
        assert ok is False
        assert "ask requires interactive" not in msg
        assert msg == (
            "Permission denied: Tool requires host_bash:use, host_bash:use "
            "refused by the workspace ceiling (host_bash is not allowed in "
            "this workspace). (workspace ceiling: false)"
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
        # Old pin: eff["network"] == "banned" (legacy scalar).
        assert eff["network"] == {"use": "deny"}
        # Old pin: {"pre": "write", "level": "false"}.
        assert getattr(eff, "_ceiling_annotations", {}).get("network") == {
            "pre": {"use": "allow"},
            "level": "false",
        }

        ok, msg = _run_gate(["network:use"], eff)
        assert ok is False
        # Old pin: "Session permission for network is write, but workspace
        # ceiling is false."
        assert msg == (
            "Permission denied: Tool requires network:use, network:use "
            "refused by the workspace ceiling (network is not allowed in "
            "this workspace). (workspace ceiling: false)"
        )
        assert json.loads(json.dumps(msg)) == msg  # JSON-safe string
