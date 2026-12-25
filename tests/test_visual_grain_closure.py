"""Closure tests for the ``visual`` session-permission grain.

``visual`` is the sixth-turned-ninth canonical session grain
(``banned | ask | view``): it gates the visual/render artifact tool.  This
module pins the whole chain that a new grain must join, because every hop in
it is a *hand-maintained* mirror of ``security.resource_catalog``:

1. the canonical catalog (``RESOURCE_CATALOG``) and the two derived rank
   projections (``GRANT_LEVEL_RANKS`` (the deleted ceiling RANK table is gone));
2. the workspace-ceiling vocabulary (``WORKSPACE_CEILING_VOCAB``);
3. the session model + defaults (``SessionPermissions`` / ``SAFE_DEFAULTS``);
4. the effective-permission merge (``get_effective_permissions``);
5. the workspace-ceiling application (``apply_workspace_ceiling``).

Hop 5 is the one that silently no-ops: ``_WORKSPACE_RESOURCE_MAP`` in
``security/security_gate.py`` is hand-written, while ``_WORKSPACE_CEILING_KEYS``
is DERIVED from ``RESOURCE_CATALOG``.  A catalog key missing from the map is
therefore *accepted* as a ceiling name and then skipped, so a workspace ceiling
of ``banned`` on that grain never caps the session grant.  The assertion in
``test_workspace_ceiling_caps_visual_grant`` is what catches that.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from security.resource_catalog import (  # noqa: E402
    GRANT_LEVEL_RANKS,
    GRANT_LEVEL_TIERS,
    RESOURCE_CATALOG,
    WORKSPACE_CEILING_ALLOW_TOKENS,
    WORKSPACE_CEILING_VOCAB,
    tier_rank,
)
from security.security_gate import (  # noqa: E402
    _WORKSPACE_RESOURCE_MAP,
    apply_workspace_ceiling,
    get_effective_permissions,
)
from thoughtmachine.security import (  # noqa: E402
    SAFE_DEFAULTS,
    SessionPermissions,
)
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities  # noqa: E402


# ---------------------------------------------------------------------------
# (a) the visual grain is present in every hand-maintained mirror
# ---------------------------------------------------------------------------


def test_visual_in_canonical_catalog():
    assert RESOURCE_CATALOG["visual"] == ["banned", "ask", "view"]


def test_visual_view_ranks_above_the_ask_tier():
    # ``view`` is NOT the read tier (it ranked there until FINDING 1 was fixed):
    # at the read tier an ``ask`` grant would be silently satisfied by it and
    # the interactive-ask branch would be unreachable for the grain.  It must
    # therefore rank strictly ABOVE ``ask`` on the visual grain's own tier
    # ladder, and the ceiling projection must keep the same visual ordering.
    assert GRANT_LEVEL_TIERS["visual"] == (("banned",), ("ask",), ("view",))
    assert tier_rank("visual", "view") > tier_rank("visual", "ask")
    # The legacy flat grant projection is untouched.  The BINARY ceiling has
    # no rank ladder left at all: ``view`` is the visual grain's ALLOW token,
    # and the deleted ``WORKSPACE_CEILING_LEVELS_RANKS`` table is gone.
    assert GRANT_LEVEL_RANKS["view"] > GRANT_LEVEL_RANKS["ask"]
    assert GRANT_LEVEL_RANKS["view"] == 2.5
    assert WORKSPACE_CEILING_ALLOW_TOKENS["visual"] == ("view",)


def test_visual_in_workspace_ceiling_vocab():
    assert WORKSPACE_CEILING_VOCAB["visual"] == ("banned", "ask", "view")


def test_visual_in_session_model_and_safe_defaults():
    assert set(SAFE_DEFAULTS) == set(RESOURCE_CATALOG)
    # ``SAFE_DEFAULTS`` is in entry-map shape: the visual grain's single
    # ``view`` entry defaults to ``deny``.
    assert SAFE_DEFAULTS["visual"] == {"view": "deny"}
    assert SessionPermissions().visual == "banned"


def test_visual_in_workspace_resource_map():
    assert _WORKSPACE_RESOURCE_MAP["visual"] == "visual"


def test_effective_permissions_expose_visual():
    eff = get_effective_permissions(
        SessionPermissions(visual="view"), WorkspaceCapabilities()
    )
    assert eff["visual"] == {"view": "allow"}


# ---------------------------------------------------------------------------
# (b) the workspace ceiling actually caps the visual grain
# ---------------------------------------------------------------------------


def test_workspace_ceiling_caps_visual_grant():
    """A ``banned`` workspace ceiling must cap a ``view`` session grant.

    This is the regression guard for the ``_WORKSPACE_RESOURCE_MAP`` gap: with
    no ``visual`` entry the resource is silently skipped and the grant survives
    the ceiling (fail-OPEN) -- which is exactly what this assertion denies.
    """
    capped = apply_workspace_ceiling({"visual": "banned"}, {"visual": "view"})
    assert capped["visual"] == "banned"


def test_workspace_ceiling_at_view_allows_view():
    capped = apply_workspace_ceiling({"visual": "view"}, {"visual": "view"})
    assert capped["visual"] == "view"


def test_workspace_ceiling_at_ask_denies_the_visual_grain():
    """An ``ask`` workspace ceiling DENIES the grain.

    ``ask`` is a SESSION level and never a ceiling: the ceiling is BINARY
    (permit/deny), so a stored ``ask`` cannot be expressed, is refused by
    name and the grain is DENIED -- never promoted to a permit (that would
    widen a session) and never the ASK sentinel it used to be capped to.
    """
    capped = apply_workspace_ceiling({"visual": "ask"}, {"visual": "view"})
    assert capped["visual"] == "banned"

    from security.permission_axis import (
        DISPOSITION_DENY,
        level_satisfies,
        needs_prompt,
    )
    from security.security_gate import check_required_categories
    from tools.visual_tool import VisualTool

    # The denied value cannot satisfy a ``view`` requirement, and it carries
    # no prompt path either.
    assert level_satisfies("visual", "view", capped["visual"]) is False
    assert needs_prompt("visual:view", capped["visual"], "allow") == DISPOSITION_DENY

    allowed, _message = check_required_categories(
        VisualTool.required_categories,
        {**capped, "container": True, "filesystem": "write"},
        "VisualTool",
        {},
        "d",
        is_worker_context=True,
    )
    assert allowed is False


# ---------------------------------------------------------------------------
# (c) FINDING 1: ``ask`` must not be silently satisfied by the ``view`` rank
# ---------------------------------------------------------------------------


def test_ask_is_not_silently_satisfied_by_the_view_rank():
    """Unit pin: ``level_satisfies("visual", "view", "ask")`` is NOT ``True``.

    ``view`` used to rank at the read tier (1), so an ``ask`` allowed value
    satisfied a ``view`` requirement SILENTLY: the interactive-ask branch in
    ``security/security_gate.py`` was unreachable for this grain and
    ``visual: ask`` behaved exactly like ``visual: view``.  On the visual
    grain's own tier ladder ``view`` is the TOP tier, strictly above ``ask``,
    so the comparison returns its ``"ASK"`` sentinel -- the sentinel, not
    ``False``: the gate turns ``"ASK"`` into a prompt, or into an immediate
    deny when no interactive user exists.  Pinning the tier ORDER (rather than
    a literal) is what stops a future reorder quietly restoring the no-op.
    """
    from security.permission_axis import (
        DISPOSITION_DENY,
        DISPOSITION_PROMPT,
        POLICY_ALLOW,
        POLICY_ASK,
        level_satisfies,
        needs_prompt,
    )

    assert tier_rank("visual", "view") > tier_rank("visual", "ask")
    # ``level_satisfies`` is a PURE level comparison now (no "ASK" sentinel):
    # the bare ``ask`` level does not reach ``view``, so it returns False, and
    # the tri-state disposition is what decides prompt-versus-deny.
    assert level_satisfies("visual", "view", "ask") is False
    assert level_satisfies("visual", "view", "ask") is not True
    assert needs_prompt("visual:view", "ask", POLICY_ASK) == DISPOSITION_PROMPT
    assert needs_prompt("visual:view", "ask", POLICY_ALLOW) == DISPOSITION_DENY

    # The rest of the visual scale is unchanged.
    assert level_satisfies("visual", "view", "view") is True
    assert level_satisfies("visual", "view", "banned") is False


# ---------------------------------------------------------------------------
# (d) ViewImageTool is on the SAME grain: it inherits both refusals
# ---------------------------------------------------------------------------


def test_view_image_tool_declares_visual_view_and_filesystem_read():
    """The grain entry the gate is asked about, spelled as ``resource:entry``."""
    from tools.view_image_tool import ViewImageTool

    assert ViewImageTool.required_categories == ["visual:view", "filesystem:read"]


def test_banned_visual_ceiling_denies_view_image_tool():
    """A ``banned`` workspace ceiling caps the visual grain ViewImageTool needs."""
    capped = apply_workspace_ceiling({"visual": "banned"}, {"visual": "view"})
    assert capped["visual"] == "banned"

    from security.security_gate import check_required_categories
    from tools.view_image_tool import ViewImageTool

    allowed, _message = check_required_categories(
        ViewImageTool.required_categories,
        {**capped, "container": True, "filesystem": "write"},
        "ViewImageTool",
        {},
        "d",
        is_worker_context=True,
    )
    assert allowed is False


def test_ask_visual_grant_denies_view_image_tool_in_a_worker():
    """``visual: ask`` has no interactive user inside a worker: it DENIES."""
    from security.security_gate import check_required_categories
    from tools.view_image_tool import ViewImageTool

    allowed, _message = check_required_categories(
        ViewImageTool.required_categories,
        {"visual": "ask", "container": True, "filesystem": "write"},
        "ViewImageTool",
        {},
        "d",
        is_worker_context=True,
    )
    assert allowed is False


def test_view_grant_allows_view_image_tool():
    """The positive control: the same call with ``view`` grants it."""
    from security.security_gate import check_required_categories
    from tools.view_image_tool import ViewImageTool

    allowed, message = check_required_categories(
        ViewImageTool.required_categories,
        {"visual": "view", "container": True, "filesystem": "write"},
        "ViewImageTool",
        {},
        "d",
        is_worker_context=True,
    )
    assert allowed is True, message
