"""RED-first tests for the ``credential`` session-permission resource grain.

These pin the full contract of the ``credential`` resource *before* it exists.
Nothing here is implementation-coupled beyond the seams the rest of the
permission system already exposes (``SessionPermissions`` -> ``RESOURCE_CATALOG``
-> ``get_effective_permissions`` -> ``check_required_categories``), so each
failure below is a missing-feature failure, never a collection error.

The contract:

1. ``credential`` is a canonical session resource on ``SessionPermissions``,
   defaulting to ``banned`` (deny-by-default, like every other grain).
2. ``credential: use`` permits a tool that injects credential *values*.
3. The retired ``credential: read`` level (list credential NAMES) is FOLDED to
   ``banned``, never refused and never widened: no tool ever gated on it, so
   the level was deleted from the catalog.  The denial uses the standard
   ``check_required_categories`` wording so operators see ONE message format.
4. An unreadable on-disk permission store fails CLOSED to ``banned`` for
   ``credential``, exactly like the other resources (both sentinels:
   ``_DISK_FAIL_CLOSED_SESSION`` and ``_DISK_FAIL_CLOSED_CEILING``).
5. Driving the REAL executor path (``ToolExecutor._execute_single_tool`` with a
   ``{{credential:<name>}}`` placeholder in the tool args) emits exactly ONE
   ``CREDENTIAL_USE`` audit event carrying the credential NAME (never the
   value), the tool name and the session id -- the serialized payload must not
   contain the raw secret string.
6. The workspace ``credential`` ceiling is NOT inert: a workspace ceiling below
   the session grant actually caps it, and a ceiling above the session grant
   never widens it (regression for the ``_WORKSPACE_RESOURCE_MAP`` omission,
   which makes ``apply_workspace_ceiling`` silently skip the key).
7. The frontend vocab mirror (``web_ui/frontend/src/data/permissionVocab.js``)
   declares ``credential`` as a session resource and knows the ``use`` level, so
   the UI can render and set it.
8. ``use`` is the credential grain's own ladder rung on the grant side
   (``GRANT_LEVEL_TIERS["credential"]``, ranked by ``tier_rank``) AND the
   credential grain's ALLOW token on the BINARY workspace-ceiling side
   (``WORKSPACE_CEILING_ALLOW_TOKENS``) -- a session grant and a workspace
   ceiling must both know the level, or the ceiling would deny the grain.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# Pytest prepends the test directory to ``sys.path``; make the repo root win so
# ``import security`` resolves to ``<repo>/security`` (not ``tests/security``).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# 1. The grain exists and is deny-by-default
# ---------------------------------------------------------------------------


def test_credential_grain_defaults_to_banned():
    """``credential`` is declared on ``SessionPermissions`` and defaults banned.

    Deny-by-default is the invariant every other grain obeys; a session that
    never mentions credentials must not be able to inject one.
    """
    from thoughtmachine.security import SessionPermissions

    perms = SessionPermissions()
    assert perms.credential == "banned"
    assert "credential" in type(perms).model_fields


# ---------------------------------------------------------------------------
# 2./3. ``use`` vs ``read`` -- the two-level split
# ---------------------------------------------------------------------------


def test_credential_use_allows_injection():
    """``credential: use`` grants a tool that injects credential values."""
    from thoughtmachine.security import SessionPermissions
    from thoughtmachine.workspace_capabilities import WorkspaceCapabilities
    from security.security_gate import (
        check_required_categories,
        get_effective_permissions,
    )

    assert "credential" in SessionPermissions.model_fields

    eff = get_effective_permissions(
        SessionPermissions(credential="use"), WorkspaceCapabilities()
    )
    # Entry-policy shape: the effective grant is a per-entry policy map.
    # Old pin: the flat level scalar ``eff["credential"] == "use"``.
    assert eff["credential"] == {"use": "allow"}

    ok, msg = check_required_categories(
        ["credential:use"],
        eff,
        "DummyCredentialInjectTool",
        {},
        "inject credential",
        event_bus=None,
    )
    assert (ok, msg) == (True, "")


def test_retired_credential_read_level_is_folded_to_banned():
    """``credential: read`` is gone from the catalog and coerces to ``banned``.

    ``read`` (list credential NAMES) was a DEAD level: no tool ever gated on
    it and it granted strictly less than ``use``.  Deleting it must not break
    a stored record -- both hydration seams (``coerce_resource_permissions``
    and the ``SessionPermissions`` field validator) fold it onto the deny
    token, and it never widens to ``use``.
    """
    from thoughtmachine.security import SessionPermissions
    from thoughtmachine.workspace_capabilities import WorkspaceCapabilities
    from security.resource_catalog import (
        RESOURCE_CATALOG,
        WORKSPACE_CEILING_VOCAB,
        coerce_resource_permissions,
    )
    from security.security_gate import (
        check_required_categories,
        get_effective_permissions,
    )

    assert RESOURCE_CATALOG["credential"] == ["banned", "use"]
    assert WORKSPACE_CEILING_VOCAB["credential"] == ("banned", "use")

    assert SessionPermissions(credential="read").credential == "banned"
    # Entry-policy shape: the retired level folds to an explicit per-entry
    # deny map.  Old pin: the flat deny token ``{"credential": "banned"}``.
    assert coerce_resource_permissions({"credential": "read"}) == {
        "credential": {"use": "deny"}
    }

    eff = get_effective_permissions(
        SessionPermissions(credential="read"), WorkspaceCapabilities()
    )
    # Old pin: the flat deny token ``eff["credential"] == "banned"``.
    assert eff["credential"] == {"use": "deny"}

    ok, msg = check_required_categories(
        ["credential:use"],
        eff,
        "DummyCredentialInjectTool",
        {},
        "use credential value",
        event_bus=None,
    )
    assert ok is False
    assert "Tool requires credential:use" in msg


def test_stored_credential_read_is_folded_to_banned_by_the_loader(tmp_path):
    """The REAL session-grant loader folds a stored ``credential: read``.

    A legacy ``permissions.json`` sidecar still carrying the retired level
    must read back as ``banned`` (not raise, not be dropped, not widen), so a
    pre-existing session keeps working with its access denied.
    """
    from thoughtmachine.permission_store import (
        read_session_permissions,
        session_grants_path,
    )

    vault = tmp_path / "vault"
    sidecar = session_grants_path(vault, "ws-legacy", "sess-legacy")
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    sidecar.write_text(
        json.dumps({"credential": "read", "git": "read"}), encoding="utf-8"
    )

    grants = read_session_permissions(vault, "ws-legacy", "sess-legacy")
    # Old pins: the flat scalars ``grants["credential"] == "banned"`` and
    # ``grants["git"] == "read"``; the loader now yields entry maps.
    assert grants["credential"] == {"use": "deny"}
    assert grants["git"] == {"read": "allow"}


# ---------------------------------------------------------------------------
# 4. Disk-read failure fails CLOSED to ``banned``
# ---------------------------------------------------------------------------


def test_credential_disk_read_failure_fails_closed_to_banned():
    """Both fail-closed sentinels ban ``credential``.

    An unreadable session/workspace permission store must resolve to the
    most-restrictive value for ``credential`` too -- otherwise a corrupt vault
    silently *grants* credential access, which is the worst possible direction
    for this resource.
    """
    from security import security_gate as sg
    from security.security_gate import apply_workspace_ceiling

    session_sentinel = sg._DISK_FAIL_CLOSED_SESSION.model_dump()
    assert "credential" in session_sentinel
    assert session_sentinel["credential"] == "banned"

    # The ceiling is BINARY: its fail-closed sentinel is False (deny).
    assert sg._DISK_FAIL_CLOSED_CEILING["credential"] is False

    # Behavioural: as a ceiling over a permissive grant it must cap to banned.
    capped = apply_workspace_ceiling(
        sg._DISK_FAIL_CLOSED_CEILING, {"credential": "use"}
    )
    assert capped["credential"] == "banned"


# ---------------------------------------------------------------------------
# 5. Audit event: name + tool + session, never the value
# ---------------------------------------------------------------------------


def _pin_credential_grain(monkeypatch, level):
    """Pin the executor's ``credential`` resolution to *level*.

    Without this the disk-authoritative branch reads a real vault permission
    store and the grain (``banned`` by default) is only incidental -- the seam
    under test must be exercised both refused (``banned``) and granted
    (``use``).
    """
    from agent.core import tool_executor as executor_mod
    from thoughtmachine.workspace_capabilities import WorkspaceCapabilities

    monkeypatch.setattr(
        executor_mod,
        "get_workspace_capabilities",
        lambda _ws_id: WorkspaceCapabilities(),
    )
    monkeypatch.setattr(
        executor_mod,
        "get_effective_permissions",
        lambda *a, **k: {"credential": level},
    )


def test_credential_placeholder_denied_without_grant(tmp_path, monkeypatch):
    """A ``banned`` grain refuses the placeholder -- and emits NO event.

    This is the D1 seam: the executor resolves ``{{credential:<name>}}``
    after the declaration-based category gate, so a tool that declares no
    ``credential:use`` requirement used to receive the secret despite an
    all-banned ``credential`` grain.  The refusal must use the gate's own
    wording, must not run the injector, and must not report a use that never
    happened.
    """
    from typing import ClassVar, List

    import agent.credentials.injector as injector_mod
    from agent.core.tool_executor import ToolExecutor
    from agent.events import EventBus, EventType
    from tools.base import ToolBase

    assert hasattr(
        EventType, "CREDENTIAL_USE"
    ), "agent.events.EventType has no CREDENTIAL_USE member"

    # Hermetic vault: the injector resolves through ``vault_root()``.
    monkeypatch.setattr(injector_mod, "vault_root", lambda: tmp_path)
    scope = tmp_path / "credentials" / "ws-audit"
    scope.mkdir(parents=True)
    raw_value = "planted-value-must-not-be-logged"
    (scope / "DEMO_KEY").write_text(raw_value + "\n", encoding="utf-8")
    _pin_credential_grain(monkeypatch, "banned")

    class CredentialEchoTool(ToolBase):
        """Minimal tool that declares the args the injector rewrites."""

        tool: str = "CredentialEchoTool"
        required_categories: ClassVar[List[str]] = []
        workspace_id: str = ""
        api_key: str = ""

        def execute(self) -> str:
            # The value reaching the tool proves the injection ran for real.
            return "injected" if self.api_key == raw_value else "unresolved"

    class FakeConfig:
        workspace_path = None
        tool_output_token_limit = None
        session_permissions = None

    class FakeState:
        security_config = None

    bus = EventBus()
    captured = []
    bus.subscribe(None, lambda event: captured.append(event))

    executor = ToolExecutor(
        tool_classes=[CredentialEchoTool],
        config=FakeConfig(),
        state=FakeState(),
        logger=None,
        security_available=False,
        agent=None,
        event_bus=bus,
    )
    result = executor._execute_single_tool(
        CredentialEchoTool,
        {"workspace_id": "ws-audit", "api_key": "{{credential:DEMO_KEY}}"},
        "CredentialEchoTool",
        0,
        lambda: False,
        lambda: None,
        lambda: 0,
        session_id="sess-audit-1",
        workspace_id="ws-audit",
    )

    # Refused, in the single house denial format, before the injector runs.
    assert result["success"] is False
    assert "credential:use" in result["result"]
    assert raw_value not in json.dumps(result, default=str)

    events = [
        event
        for event in captured
        if getattr(event, "type", None) == EventType.CREDENTIAL_USE
    ]
    assert events == []


def test_credential_use_emits_event_with_name_only(tmp_path, monkeypatch):
    """``_execute_single_tool`` emits exactly ONE ``CREDENTIAL_USE`` event.

    The real injection seam is the executor: it resolves the placeholders and
    then must report WHAT was used (credential name), WHO used it (tool name)
    and in WHICH session -- and must never carry the secret itself.  Note
    ``Secret`` only redacts ``repr``/``str``/``format``, so ``json.dumps`` of a
    payload holding the raw value (or a pydantic-coerced plain ``str`` copy of
    it) would leak the secret.

    The ``credential: use`` grant is pinned via the gate seam: the audit-event
    contract only applies to a call the grain actually permits.
    """
    from typing import ClassVar, List

    import agent.credentials.injector as injector_mod
    from agent.core.tool_executor import ToolExecutor
    from agent.events import EventBus, EventType
    from tools.base import ToolBase

    monkeypatch.setattr(injector_mod, "vault_root", lambda: tmp_path)
    scope = tmp_path / "credentials" / "ws-audit"
    scope.mkdir(parents=True)
    raw_value = "planted-value-must-not-be-logged"
    (scope / "DEMO_KEY").write_text(raw_value + "\n", encoding="utf-8")
    _pin_credential_grain(monkeypatch, "use")

    class CredentialEchoTool(ToolBase):
        """Minimal tool that declares the args the injector rewrites."""

        tool: str = "CredentialEchoTool"
        required_categories: ClassVar[List[str]] = []
        workspace_id: str = ""
        api_key: str = ""

        def execute(self) -> str:
            return "injected" if self.api_key == raw_value else "unresolved"

    class FakeConfig:
        workspace_path = None
        tool_output_token_limit = None
        session_permissions = None

    class FakeState:
        security_config = None

    bus = EventBus()
    captured = []
    bus.subscribe(None, lambda event: captured.append(event))

    executor = ToolExecutor(
        tool_classes=[CredentialEchoTool],
        config=FakeConfig(),
        state=FakeState(),
        logger=None,
        security_available=True,
        agent=None,
        event_bus=bus,
    )
    result = executor._execute_single_tool(
        CredentialEchoTool,
        {"workspace_id": "ws-audit", "api_key": "{{credential:DEMO_KEY}}"},
        "CredentialEchoTool",
        0,
        lambda: False,
        lambda: None,
        lambda: 0,
        session_id="sess-audit-1",
        workspace_id="ws-audit",
    )

    # Injection still worked (the placeholder was resolved before dispatch).
    assert result["result"] == "injected"

    events = [
        event
        for event in captured
        if getattr(event, "type", None) == EventType.CREDENTIAL_USE
    ]
    assert len(events) == 1

    data = events[0].data
    assert data["credential_name"] == "DEMO_KEY"
    assert data["tool_name"] == "CredentialEchoTool"
    assert data["session_id"] == "sess-audit-1"

    serialized = json.dumps(data, default=str)
    assert raw_value not in serialized


# ---------------------------------------------------------------------------
# 6. The workspace ceiling is not inert
# ---------------------------------------------------------------------------


def test_credential_workspace_ceiling_is_not_inert():
    """A workspace ``credential`` ceiling actually caps the session grant.

    ``apply_workspace_ceiling`` silently ``continue``s for a resource missing
    from ``_WORKSPACE_RESOURCE_MAP`` -- i.e. the ceiling is inert and a
    workspace-restricted session keeps a wider grant than its workspace allows.
    """
    from security import security_gate as sg
    from security.security_gate import apply_workspace_ceiling

    assert "credential" in sg._WORKSPACE_RESOURCE_MAP

    # Ceiling BELOW the session grant: the cap must bite (an unregistered
    # resource would leave ``use`` untouched here -- that is the regression).
    capped = apply_workspace_ceiling({"credential": "banned"}, {"credential": "use"})
    assert capped["credential"] == "banned"

    # Ceiling ABOVE the session grant: a ceiling may never widen a grant.
    not_widened = apply_workspace_ceiling(
        {"credential": "use"}, {"credential": "banned"}
    )
    assert not_widened["credential"] == "banned"

    # A stale ``credential: read`` ceiling is no longer a level at all, so it
    # fails CLOSED (banned) -- never translated into a wider grant.
    stale = apply_workspace_ceiling({"credential": "read"}, {"credential": "use"})
    assert stale["credential"] == "banned"


# ---------------------------------------------------------------------------
# 7./8. Vocabulary parity across the tier ladder, the ceiling rank table and the
# frontend mirror
# ---------------------------------------------------------------------------


def test_permission_vocab_includes_credential():
    """The frontend vocab mirror declares ``credential`` and the ``use`` level,
    and declares NO rank table: the rank fact is SERVED by the one owner
    (security/resource_catalog.py::GRANT_LEVEL_RANKS) over
    /api/permission_vocab, never mirrored in the client."""
    from security.resource_catalog import GRANT_LEVEL_RANKS

    vocab = (
        REPO_ROOT / "web_ui" / "frontend" / "src" / "data" / "permissionVocab.js"
    ).read_text(encoding="utf-8")

    session_start = vocab.index("export const SESSION_RESOURCE_VOCAB")
    session_block = vocab[session_start : vocab.index("};", session_start)]
    assert "credential" in session_block
    assert "use" in session_block

    # The deleted client mirror: a rank table in the client is the drift bug.
    assert "PERMISSION_RANK_ORDER" not in vocab
    assert "use" in GRANT_LEVEL_RANKS


def test_credential_use_rank_agrees_across_paths():
    """``use`` is known on BOTH paths: the credential grain's top tier on the
    grant side (the per-grain ladder the comparator reads) and an ALLOW token
    of the BINARY workspace ceiling (the only legacy ceiling strings that
    still mean PERMITTED) -- so neither side can silently drop it."""
    from security.resource_catalog import (
        GRANT_LEVEL_TIERS,
        WORKSPACE_CEILING_ALLOW_TOKENS,
        tier_rank,
    )

    assert tier_rank("credential", "use") is not None
    assert tier_rank("credential", "use") == len(GRANT_LEVEL_TIERS["credential"]) - 1
    assert tier_rank("credential", "use") > tier_rank("credential", "banned")
    # LITERAL: ``use`` is the credential grain's ceiling ALLOW token, and the
    # deleted ceiling RANK table is gone (no ceiling rank ladder remains).
    assert WORKSPACE_CEILING_ALLOW_TOKENS["credential"] == ("use",)
