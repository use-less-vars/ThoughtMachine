"""Pin the VALUE-direction fail policy of ``apply_workspace_ceiling``.

The workspace ceiling is BINARY (design §4): ``True`` permits a grain,
``False`` denies it.  Any stored ceiling value that is not a real bool, the
grain's own top/unrestricted token or an honest deny token FAILS CLOSED
(DENIED) and produces a NAMED report -- a typo, a legacy level bound or an
``ask`` ceiling must never silently mean "no restriction", and a legacy bound
must never be promoted to a plain permit (that would WIDEN the session it was
capping).

An unknown ceiling *resource* key has a broader fail policy: the ceiling
cannot be evaluated at all, so the WHOLE effective set is denied (see
``test_unknown_resource_fails_closed_denying_every_grain``).

These tests are narrow on purpose: they pin only the value-direction policy
(plus the two no-op cases), not the whole ceiling matrix that
``tests/test_workspace_permissions.py`` covers.
"""

from __future__ import annotations

import logging

from security.security_gate import apply_workspace_ceiling


def test_unknown_level_fails_closed_and_warns(caplog):
    """``filesystem: mega`` denies filesystem and says so at WARNING."""
    with caplog.at_level(logging.WARNING):
        result = apply_workspace_ceiling(
            {"filesystem": "mega"}, {"filesystem": "write"}
        )
    assert result == {"filesystem": "banned"}
    assert any(
        "unknown ceiling token" in r.getMessage() and "filesystem" in r.getMessage()
        for r in caplog.records
    ), [r.message for r in caplog.records]


def test_unknown_level_on_network_denies_instead_of_leaving_grant(caplog):
    """``network: super_allow`` is on no scale (network: banned/ask/write/outbound),
    so the permissive session grant is DENIED rather than left standing."""
    with caplog.at_level(logging.WARNING):
        result = apply_workspace_ceiling(
            {"network": "super_allow"}, {"network": "write"}
        )
    assert result == {"network": "banned"}
    assert "write" not in result.values()


def test_unknown_resource_fails_closed_denying_every_grain(caplog):
    """An unknown ceiling RESOURCE denies EVERY grain -- not just its own key.

    New policy (resource-KEY direction): the ceiling cannot be evaluated, so
    the WHOLE effective set is denied -- ``banned`` on every level-string axis
    and ``False`` on the boolean ``container`` axis -- and the refusal is
    logged at ERROR naming the offending key.  Scope note: this denies MORE
    than the value-direction policy above, which denies only the one grain.

    Previously fail-OPEN for forward compatibility: a ceiling key from a
    newer/older build was logged and ignored so session resolution never
    broke.  Reversed because the price of ignoring was a ceiling that
    silently stopped applying, and the loader/PUT path already prevents
    unknown keys from arriving legitimately.
    """
    session = {"filesystem": "write", "container": True}
    with caplog.at_level(logging.ERROR):
        result = apply_workspace_ceiling({"not_a_resource": "banned"}, session)
    assert result == {"filesystem": "banned", "container": False}
    assert result is not session
    assert session == {"filesystem": "write", "container": True}
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("not_a_resource" in r.getMessage() for r in errors), [
        r.message for r in caplog.records
    ]


def test_empty_ceiling_map_leaves_session_untouched(caplog):
    """No ceilings at all: a defensive copy of the session, no WARNINGs."""
    session = {"filesystem": "write", "git": "write"}
    with caplog.at_level(logging.WARNING):
        result = apply_workspace_ceiling({}, session)
    assert result == session
    assert result is not session
    assert caplog.records == []


def test_legacy_write_feature_branches_alias_denies_on_git_and_elsewhere():
    """The retired ``write_feature_branches`` spelling is a LEVEL BOUND.

    Its canonical target (``write_on_feature_branch``) is a legal ``git``
    level but NOT the grain's top/unrestricted token, so under the BINARY
    ceiling it is DENIED (a bound is never promoted to a plain permit -- that
    would widen the session it was capping), exactly as it is on a grain where
    the target is not even a level.
    """
    assert apply_workspace_ceiling(
        {"git": "write_feature_branches"}, {"git": "write"}
    ) == {"git": "banned"}
    assert apply_workspace_ceiling(
        {"filesystem": "write_feature_branches"}, {"filesystem": "write"}
    ) == {"filesystem": "banned"}


def test_stray_full_ceiling_permits_where_full_is_the_grain_top_token(caplog):
    """The legacy ``full`` spelling means ALLOW where its alias target IS the
    grain's top/unrestricted token, and DENIES where it is not.

    ``WORKSPACE_CEILING_LEGACY_VALUE_ALIASES`` folds ``full`` onto ``write``.
    ``write`` is the top/unrestricted token of ``git`` and ``filesystem``
    (see ``WORKSPACE_CEILING_ALLOW_TOKENS``), so those two ceilings PERMIT
    silently -- no report line, no WARNING, the session grant stands.
    ``network``'s top token is ``outbound``: there the folded ``write`` is an
    intermediate BOUND, so the network grain is DENIED with a named report.
    """
    with caplog.at_level(logging.WARNING):
        assert apply_workspace_ceiling({"git": "full"}, {"git": "write"}) == {
            "git": "write"
        }
        assert apply_workspace_ceiling(
            {"filesystem": "full"}, {"filesystem": "write"}
        ) == {"filesystem": "write"}
        assert caplog.records == [], [r.message for r in caplog.records]

    with caplog.at_level(logging.WARNING):
        assert apply_workspace_ceiling(
            {"network": "full"}, {"network": "outbound"}
        ) == {"network": "banned"}
    assert any(
        "workspace ceiling network" in r.getMessage()
        and "legacy bound" in r.getMessage()
        for r in caplog.records
    ), [r.message for r in caplog.records]


def test_full_ceiling_is_untouched_where_full_is_a_legal_level(caplog):
    """``full`` IS the top/unrestricted token of ``mcp``, so it PERMITS.

    ``full`` is in ``WORKSPACE_CEILING_ALLOW_TOKENS["mcp"]``, so the ceiling
    is an honest permit: it needs no alias, produces no report line, and
    leaves the session's own level standing -- including the lower
    ``connect`` grant (a permitting ceiling never widens, and never reduces).
    """
    with caplog.at_level(logging.WARNING):
        assert apply_workspace_ceiling({"mcp": "full"}, {"mcp": "full"}) == {"mcp": "full"}
        assert apply_workspace_ceiling({"mcp": "full"}, {"mcp": "connect"}) == {
            "mcp": "connect"
        }
    assert caplog.records == [], [r.message for r in caplog.records]

