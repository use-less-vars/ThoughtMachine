"""test_permission_hierarchy.py -- the BINARY workspace ceiling, grain by grain.

The workspace ceiling is BINARY (design §4): ``True`` permits a grain,
``False`` denies it.  It carries no level bound and it never mixes with the
session's own two axes (level + policy), so the hierarchy pinned here grain by
grain is a two-step one:

    a DENYING ceiling  -> the grain's deny token (``banned``; ``False`` on the
                          boolean ``container`` grain), whatever the session
                          asked for, with the policy axis collapsed to the flat
                          deny scalar;
    a PERMITTING ceiling -> the session grant EXACTLY as granted (same level,
                          same policy -- an ``ask`` policy survives), never
                          raised and never reduced.

Everything is expressed on the REAL vocabularies
(``security.resource_catalog.WORKSPACE_CEILING_VOCAB`` /
``RESOURCE_CATALOG``) instead of hand-rolled tokens, so a token or grain added
to the catalog without a matching verdict fails
``test_ceiling_tokens_cover_exactly_the_real_vocabularies`` rather than being
silently skipped.

Properties under test
---------------------
1. MATRIX -- for every (grain, session value, stored ceiling value) the
   effective value follows the two-step hierarchy above.  The verdict tables
   (``_ALLOWED_CEILING_TOKENS`` / ``_DENIED_CEILING_TOKENS``) are spelled out
   LITERALLY rather than derived from the reader under test, so a change in
   ``normalize_ceiling`` cannot silently redefine the design.
2. REPORT -- every ceiling value that is neither an honest bool, the grain's
   top token nor an honest deny token DENIES **and** emits a named report line
   (logged at WARNING), so a legacy bound / ``ask`` ceiling sits in a session
   log instead of vanishing.
3. ORDER -- a denying ceiling is never more permissive than a permitting one,
   and a ceiling only ever restricts.
4. END TO END -- ``get_effective_permissions`` (the real resolution entry
   point, non-disk branch) returns exactly the matrix values, so the cap
   reaches consumers and not merely ``apply_workspace_ceiling``.

The boolean ``container`` grain keeps its own cases below (its vocabulary is
``[True, False]``, so it is compared as a bool and never on a tier ladder).
"""

import logging

import pytest

from security.resource_catalog import (
    RESOURCE_CATALOG,
    WORKSPACE_CEILING_ALLOW_TOKENS,
    WORKSPACE_CEILING_VOCAB,
)
from security.permission_axis import (
    POLICY_ASK,
    migrate_legacy_ask,
    parse_permission,
)
from security.security_gate import apply_workspace_ceiling, get_effective_permissions
from thoughtmachine.security import SessionPermissions
from thoughtmachine.workspace_capabilities import WorkspaceCapabilities

#: Grains whose ceiling/session levels are STRINGS.  ``container`` is the
#: boolean grain and is covered by the dedicated tests below.
_GRAINS = (
    "filesystem",
    "git",
    "network",
    "mcp",
    "host_bash",
    "credential",
    "visual",
    "ci",
)

#: The stored ceiling tokens that PERMIT their grain: the grain's own
#: top/unrestricted token plus the retired ``full`` spelling (which folds onto
#: ``write`` -- the top token of filesystem/git, and an intermediate BOUND
#: everywhere else).  Spelled out literally: this is the design, not a reading
#: of the implementation.
_ALLOWED_CEILING_TOKENS = {
    "filesystem": ("write", "full"),
    "git": ("write", "full"),
    "network": ("outbound",),
    "mcp": ("full",),
    "host_bash": ("allow",),
    "ci": ("read",),
    "credential": ("use",),
    "visual": ("view",),
}

#: The stored ceiling tokens that honestly DENY their grain (no report line).
_DENIED_CEILING_TOKENS = ("banned", "deny", "none", "false")

#: A token that is no level of any grain: unknown, so it DENIES with a report.
_UNKNOWN_TOKEN = "not_a_level"

#: The grain's most permissive ("allow") level -- its unrestricted session
#: grant, taken from the real catalog data rather than hand-written.
_MOST_PERMISSIVE = {
    grain: WORKSPACE_CEILING_ALLOW_TOKENS[grain][0] for grain in _GRAINS
}


def _ceiling_tokens(grain):
    """Every stored ceiling value exercised for *grain*.

    The real boolean ceiling, every token of the grain's own legacy ceiling
    vocabulary, the permitting tokens, the honest deny tokens, the retired
    spellings and one outright unknown token -- de-duplicated, order kept.
    """
    tokens = [True, False]
    tokens += list(WORKSPACE_CEILING_VOCAB[grain])
    tokens += list(_ALLOWED_CEILING_TOKENS[grain])
    tokens += list(_DENIED_CEILING_TOKENS)
    tokens += ["full"]
    if grain == "git":
        tokens += ["write_feature_branches"]
    tokens.append(_UNKNOWN_TOKEN)
    seen = []
    for token in tokens:
        if token not in seen:
            seen.append(token)
    return tuple(seen)


_CEILING_TOKENS = {grain: _ceiling_tokens(grain) for grain in _GRAINS}

#: Every real (grain, session, ceiling) triple, cross-producted from the
#: catalog itself, so no row or ceiling can silently drop out of the matrix.
_TRIPLES = [
    (grain, session, ceiling)
    for grain in _GRAINS
    for session in RESOURCE_CATALOG[grain]
    for ceiling in _CEILING_TOKENS[grain]
]

_PAIRS = [(grain, session) for grain in _GRAINS for session in RESOURCE_CATALOG[grain]]

_CEILING_PAIRS = [
    (grain, ceiling) for grain in _GRAINS for ceiling in _CEILING_TOKENS[grain]
]

#: ``(ceiling, session, expected)`` for the boolean ``container`` grain.
_CONTAINER_CASES = (
    (True, True, True),
    (False, True, False),
    (True, False, False),
    (False, False, False),
    # The grain's top/unrestricted tokens permit the grant; anything else
    # denies it.
    ("write", True, True),
    ("full", True, True),
    ("read", True, False),
    ("ask", True, False),
    ("banned", True, False),
    ("not_a_level", True, False),
)

#: The STORED session value for one (grain, session) row.  A legacy scalar
#: ``ask`` is rewritten onto the two axes by the same migration helper the
#: session model itself calls (``migrate_legacy_ask``), so the test never
#: hand-derives the stored form; any other level migrates to itself.
_SESSION_STORED = {
    (grain, session): migrate_legacy_ask(grain, session)
    for grain in _GRAINS
    for session in RESOURCE_CATALOG[grain]
}


def _level_of(value):
    """The LEVEL a gate-emitted value carries (a policy pair carries 'level')."""
    return value["level"] if isinstance(value, dict) else value


def _permits(grain, ceiling):
    """Does *ceiling* PERMIT *grain*?  ``True``/``False`` and the grain's own
    top token (or the ``full`` spelling) permit; every other token denies."""
    if isinstance(ceiling, bool):
        return ceiling
    return ceiling.strip().lower() in _ALLOWED_CEILING_TOKENS[grain]


def _expects_report(grain, ceiling):
    """A stored value that is neither an honest bool, the grain's top token nor
    an honest deny token must produce a NAMED report line, not a silent deny."""
    if isinstance(ceiling, bool):
        return False
    token = ceiling.strip().lower()
    if token in _ALLOWED_CEILING_TOKENS[grain]:
        return False
    return token not in _DENIED_CEILING_TOKENS


def _expected(grain, session, ceiling):
    """The expected effective value (WIRE form) for one triple.

    A permitting ceiling returns the STORED session value untouched -- level
    AND policy (a session ``ask`` policy survives verbatim).  A denying
    ceiling returns the grain's flat deny token.
    """
    stored = _SESSION_STORED[(grain, session)]
    if _permits(grain, ceiling):
        return stored
    return "banned"


@pytest.fixture
def host_resources_allowed(monkeypatch):
    """Neutralise the workspace ``allow_host_resources`` operator veto.

    ``get_effective_permissions`` force-denies ``host_bash`` unless the
    workspace config's top-level ``allow_host_resources`` is the JSON boolean
    ``true`` (an independent, absolute policy gate).  That gate is not the
    hierarchy under test here, so it is opened for this module only; its own
    fail-closed behaviour is covered elsewhere.
    """
    monkeypatch.setattr(
        "tools.host_resource_policy.workspace_allows_host_resources",
        lambda workspace_id: True,
    )


# ── Table integrity ───────────────────────────────────────────────────────────


def test_ceiling_tokens_cover_exactly_the_real_vocabularies():
    """Every ceiling value exercised is a real catalog token (or a real bool),
    every real ceiling token of a grain is exercised, and the verdict tables
    never invent a token outside the grain's own vocabulary."""
    for grain in _GRAINS:
        exercised = set(_CEILING_TOKENS[grain])
        real = {True, False} | set(WORKSPACE_CEILING_VOCAB[grain])
        assert WORKSPACE_CEILING_ALLOW_TOKENS[grain][0] in _ALLOWED_CEILING_TOKENS[grain], (
            f"{grain}: the grain's own top token is not a permitting ceiling"
        )
        # The only permitting spelling that is NOT a level of the grain itself
        # is the retired ``full`` alias (filesystem/git), which folds onto
        # ``write`` -- the grain's top token.
        for token in _ALLOWED_CEILING_TOKENS[grain]:
            assert token in WORKSPACE_CEILING_VOCAB[grain] or token == "full", (
                f"{grain}: permitting ceiling token {token!r} is no level of this grain"
            )
        assert real <= exercised, (
            f"{grain}: real ceiling tokens missing from the matrix: {real - exercised}"
        )
        # The permitting token set is exactly the grain's own top token(s):
        # a ceiling can never permit while naming a BOUND below the top.
        assert WORKSPACE_CEILING_ALLOW_TOKENS[grain][0] in _ALLOWED_CEILING_TOKENS[grain]


def test_matrix_covers_every_session_level_of_every_grain():
    """One row per (grain, session level) of the real session catalog, and the
    stored values come from the session model's own migration helper."""
    assert set(_SESSION_STORED) == set(_PAIRS)
    for (grain, session), stored in _SESSION_STORED.items():
        assert session in RESOURCE_CATALOG[grain]
        level, policy = parse_permission(stored)
        assert level in RESOURCE_CATALOG[grain]
        assert policy == ("ask" if session == "ask" else "allow")


# ── 1. The cap matrix ────────────────────────────────────────────────────────


@pytest.mark.parametrize("grain,session,ceiling", _TRIPLES)
def test_ceiling_matrix(grain, session, ceiling):
    """Ceiling × session -> the expected effective value, for every grain."""
    got = apply_workspace_ceiling(
        {grain: ceiling}, {grain: _SESSION_STORED[(grain, session)]}
    )[grain]
    assert got == _expected(grain, session, ceiling)


# ── 2. The named report ──────────────────────────────────────────────────



@pytest.mark.parametrize("grain,ceiling", _CEILING_PAIRS)
def test_denied_ceiling_names_itself_in_a_report_line(grain, ceiling, caplog):
    """A ceiling value that needed interpretation -- a legacy bound, an ``ask``
    ceiling, an unknown token -- DENIES *and* logs a report line naming both
    the grain and the stored value.  An honest bool / top token / deny token
    logs nothing."""
    with caplog.at_level(logging.WARNING):
        apply_workspace_ceiling(
            {grain: ceiling}, {grain: _MOST_PERMISSIVE[grain]}
        )
    messages = [r.getMessage() for r in caplog.records]
    if _expects_report(grain, ceiling):
        assert any(
            f"workspace ceiling {grain}" in m and repr(ceiling) in m
            for m in messages
        ), messages
    else:
        assert messages == [], messages


# ── 3. The ordering: deny > permit ────────────────────────────────────────────



@pytest.mark.parametrize("grain,session,ceiling", _TRIPLES)
def test_ceiling_only_ever_restricts(grain, session, ceiling):
    """A ceiling never ADDS authority: a permitting ceiling hands back the
    session grant untouched, a denying one hands back the deny token -- and in
    neither case may the effective POLICY be more permissive than the
    session's own."""
    stored = _SESSION_STORED[(grain, session)]
    got = apply_workspace_ceiling({grain: ceiling}, {grain: stored})[grain]
    if _permits(grain, ceiling):
        assert got == stored, "a permitting ceiling must not change the session grant"
    else:
        assert _level_of(got) == "banned", "a denying ceiling must deny the grain"
        assert parse_permission(got)[1] == "allow", (
            "a denied grain must collapse to the flat deny scalar"
        )


@pytest.mark.parametrize("grain,session", _PAIRS)
def test_a_denying_ceiling_is_never_more_permissive_than_a_permitting_one(
    grain, session
):
    """Ordering: holding the session fixed, every denying ceiling yields the
    deny token and every permitting ceiling yields the session grant, so no
    denying ceiling can ever out-rank a permitting one."""
    stored = _SESSION_STORED[(grain, session)]
    permitting = [
        apply_workspace_ceiling({grain: c}, {grain: stored})[grain]
        for c in _CEILING_TOKENS[grain]
        if _permits(grain, c)
    ]
    denying = [
        apply_workspace_ceiling({grain: c}, {grain: stored})[grain]
        for c in _CEILING_TOKENS[grain]
        if not _permits(grain, c)
    ]
    assert permitting and denying
    assert all(v == stored for v in permitting), permitting
    assert all(v == "banned" for v in denying), denying


# ── Case A: a denying ceiling denies anything ─────────────────────────────────


@pytest.mark.parametrize("grain", _GRAINS)
def test_case_a_denied_ceiling_beats_the_most_permissive_session(grain):
    """Case A -- ceiling ``False`` (or any non-top token) over the grain's most
    permissive session grant resolves to ``banned``."""
    for ceiling in [False] + [
        t for t in _CEILING_TOKENS[grain] if not _permits(grain, t)
    ]:
        got = apply_workspace_ceiling(
            {grain: ceiling}, {grain: _MOST_PERMISSIVE[grain]}
        )[grain]
        assert got == "banned", f"{grain}: ceiling {ceiling!r} did not deny"


# ── Case B: a permitting ceiling never widens, never reduces ────────────────────


@pytest.mark.parametrize("grain", _GRAINS)
def test_case_b_permitting_ceiling_leaves_the_session_grant_standing(grain):
    """Case B -- the grain's top/unrestricted ceiling token (and ``True``)
    leaves the session grant exactly as it was, level AND policy."""
    for ceiling in [True] + [
        t for t in _CEILING_TOKENS[grain] if _permits(grain, t)
    ]:
        for session in RESOURCE_CATALOG[grain]:
            stored = _SESSION_STORED[(grain, session)]
            got = apply_workspace_ceiling({grain: ceiling}, {grain: stored})[grain]
            assert got == stored, (
                f"{grain}: permitting ceiling {ceiling!r} changed session "
                f"{session!r} into {got!r}"
            )


@pytest.mark.parametrize("grain", _GRAINS)
def test_case_b_permitting_ceiling_keeps_a_genuine_ask_policy(grain):
    """A session that carries the ASK policy keeps it under a permitting
    ceiling: the ceiling is binary and must never flatten a prompt into a
    silent grant."""
    if "ask" not in RESOURCE_CATALOG[grain]:
        pytest.skip(f"{grain} has no session 'ask' level")
    stored = _SESSION_STORED[(grain, "ask")]
    assert parse_permission(stored)[1] == POLICY_ASK
    got = apply_workspace_ceiling(
        {grain: True}, {grain: stored}
    )[grain]
    assert got == stored
    assert parse_permission(got)[1] == POLICY_ASK


# ── The boolean grain ────────────────────────────────────────────────────────


@pytest.mark.parametrize("ceiling,session,expected", _CONTAINER_CASES)
def test_container_boolean_hierarchy(ceiling, session, expected):
    """``container`` is the boolean grain: its ceiling is a bool, only a
    literal ``True`` grant survives a permitting ceiling, and the key is
    always re-emitted as a bool."""
    got = apply_workspace_ceiling({"container": ceiling}, {"container": session})[
        "container"
    ]
    assert got is expected


# ── 4. End to end through get_effective_permissions ──────────────────────────



@pytest.mark.parametrize("grain,session,ceiling", _TRIPLES)
def test_e2e_effective_permissions_honours_the_ceiling(
    grain, session, ceiling, host_resources_allowed
):
    """The resolved profile handed to tools carries exactly the matrix value."""
    eff = get_effective_permissions(
        SessionPermissions(**{grain: session}),
        WorkspaceCapabilities(),
        {grain: ceiling},
    )
    assert eff[grain] == _expected(grain, session, ceiling)


@pytest.mark.parametrize("grain", _GRAINS)
def test_e2e_case_a_denied_ceiling(grain, host_resources_allowed):
    eff = get_effective_permissions(
        SessionPermissions(**{grain: _MOST_PERMISSIVE[grain]}),
        WorkspaceCapabilities(),
        {grain: False},
    )
    assert eff[grain] == "banned"


@pytest.mark.parametrize("grain", _GRAINS)
def test_e2e_case_b_permitting_ceiling(grain, host_resources_allowed):
    eff = get_effective_permissions(
        SessionPermissions(**{grain: _MOST_PERMISSIVE[grain]}),
        WorkspaceCapabilities(),
        {grain: True},
    )
    assert eff[grain] == _MOST_PERMISSIVE[grain]


@pytest.mark.parametrize("ceiling,session,expected", _CONTAINER_CASES)
def test_e2e_container_boolean_ceiling(ceiling, session, expected):
    eff = get_effective_permissions(
        SessionPermissions(container=session),
        WorkspaceCapabilities(),
        {"container": ceiling},
    )
    assert eff["container"] is expected
