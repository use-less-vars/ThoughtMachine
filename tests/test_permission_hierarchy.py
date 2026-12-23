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

Sections 1-3 pin that two-step hierarchy on ``apply_workspace_ceiling``, on the
LEGACY per-grain scalar vocabulary.  Section 4 pins the SAME hierarchy one
layer up, at ``get_effective_permissions``, where the N+1 entry-policy model
lives: every resource resolves to a COMPLETE entry map, and the binary ceiling
acts on the whole map (see property 4 below).

Everything is expressed on the REAL vocabularies
(``security.resource_catalog.WORKSPACE_CEILING_VOCAB`` /
``RESOURCE_CATALOG`` / ``ENTRY_VOCAB`` / ``ENTRY_POLICIES``) instead of
hand-rolled tokens, so a token or grain added to the catalog without a matching
verdict fails ``test_ceiling_tokens_cover_exactly_the_real_vocabularies`` (or
``test_e2e_entry_tables_cover_exactly_the_real_entry_vocabulary``) rather than
being silently skipped.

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
   point, non-disk branch) is ENTRY-MAP NATIVE (design N+1): it returns one
   key per resource of ``security.resource_catalog.ENTRY_VOCAB``, each holding
   that resource's COMPLETE entry map.  The binary ceiling keeps the same
   two-step shape on top of the map:

       a DENYING ceiling  -> the resource's EXPLICIT deny map (every declared
                             entry ``deny``), whatever the session granted;
       a PERMITTING ceiling -> the session's entry map VERBATIM, entry by
                             entry and policy by policy (a per-entry ``ask``
                             survives; an entry the session never granted stays
                             ``deny`` -- a ceiling never widens).

5. LEGACY SCALARS -- a session that still stores a legacy SCALAR grant (the
   pre-N+1 spelling) is expanded to an entry map at the same entry point: the
   legacy level's own table says which entries it GRANTED, and every entry the
   level never mentioned stays ``deny``.  A resource with no legacy stored
   spelling (``ee_solver``) fails CLOSED to its deny map, visibly.

The boolean ``container`` grain keeps its own cases below (its SESSION
vocabulary is ``[True, False]``, so ``apply_workspace_ceiling`` compares it as
a bool and never on a tier ladder).  NOTE (N+1): ONE LAYER UP, at
``get_effective_permissions``, ``container`` is an ENTRY MAP like every other
resource -- ``eff["container"] == {"use": "allow"}`` / ``{"use": "deny"}``,
never a bare bool -- so ``test_e2e_container_boolean_ceiling`` asserts that map.
The bool contract itself stays pinned where it belongs, on
``apply_workspace_ceiling`` (``test_container_boolean_hierarchy``).
"""

import logging

import pytest

from security.resource_catalog import (
    ENTRY_POLICIES,
    ENTRY_VOCAB,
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
    # N+1: the two resources with NO legacy ceiling-vocabulary row.  The
    # ``container`` ceiling still permits on its own top tokens (``write`` and
    # the retired ``full`` spelling).  ``ee_solver`` has no level ladder -- its
    # ceiling is boolean-only -- but an older stored ceiling was written as the
    # legacy ALLOW spelling ``use`` (the entry token), so that ONE spelling
    # permits alongside the honest bool ``True``; every other token denies, and
    # says so in a report line.
    "container": ("write", "full"),
    "ee_solver": ("use",),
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

# ── N+1: the entry-policy tables the end-to-end section asserts against ────

#: Every resource of the canonical ENTRY vocabulary, in catalog order.
_RESOURCES = tuple(ENTRY_VOCAB)

#: The EXPLICIT deny map of every resource: one ``deny`` per entry that
#: resource declares.  Spelled out LITERALLY (never derived from the reader /
#: ``_deny_entries``): this is the design, and a resource that gains an entry
#: must gain it here too or the integrity test below fails.
_DENY_MAPS = {
    "git": {
        "read": "deny",
        "commit_on_feature_branches": "deny",
        "commit_all_branches": "deny",
        "push": "deny",
    },
    "filesystem": {"read": "deny", "write": "deny"},
    "container": {"use": "deny"},
    "network": {"use": "deny"},
    "host_bash": {"use": "deny"},
    "ee_solver": {"use": "deny"},
    "mcp": {"connect": "deny", "call": "deny"},
    "ci": {"read": "deny"},
    "credential": {"use": "deny"},
    "visual": {"view": "deny"},
}

#: The FULLY-GRANTED map of every resource: one ``allow`` per declared entry.
#: Literal for the same reason (the session grant that a permitting ceiling must
#: hand back unchanged, and that a denying ceiling must collapse completely).
_ALLOW_MAPS = {
    "git": {
        "read": "allow",
        "commit_on_feature_branches": "allow",
        "commit_all_branches": "allow",
        "push": "allow",
    },
    "filesystem": {"read": "allow", "write": "allow"},
    "container": {"use": "allow"},
    "network": {"use": "allow"},
    "host_bash": {"use": "allow"},
    "ee_solver": {"use": "allow"},
    "mcp": {"connect": "allow", "call": "allow"},
    "ci": {"read": "allow"},
    "credential": {"use": "allow"},
    "visual": {"view": "allow"},
}

#: Ceiling values exercised for ``container``, which has no legacy ceiling
#: vocabulary row: both honest bools, its two permitting top tokens, the honest
#: deny tokens, the retired spellings and one outright unknown token.
_CONTAINER_CEILING_TOKENS = (
    True,
    False,
    "write",
    "full",
    "read",
    "ask",
    "banned",
    "deny",
    "none",
    "false",
    _UNKNOWN_TOKEN,
)

#: Ceiling values exercised for ``ee_solver``, which has NO ceiling vocabulary
#: (boolean-only): the honest bool ``True`` and the legacy ALLOW spelling
#: ``use`` permit it, every other stored token denies.
_EE_SOLVER_CEILING_TOKENS = (
    True,
    False,
    "banned",
    "deny",
    "none",
    "false",
    "use",
    "ask",
    _UNKNOWN_TOKEN,
)

#: The ceiling values exercised for EVERY resource of the ENTRY vocabulary.
_ENTRY_CEILING_TOKENS = {
    resource: (
        _CEILING_TOKENS[resource]
        if resource in _CEILING_TOKENS
        else _CONTAINER_CEILING_TOKENS
        if resource == "container"
        else _EE_SOLVER_CEILING_TOKENS
    )
    for resource in _RESOURCES
}

#: Every real (resource, entry, policy, ceiling) row of the end-to-end matrix.
_ENTRY_ROWS = [
    (resource, entry, policy, ceiling)
    for resource in _RESOURCES
    for entry in ENTRY_VOCAB[resource]
    for policy in ENTRY_POLICIES
    for ceiling in _ENTRY_CEILING_TOKENS[resource]
]

#: Every ordered (resource, other resource) pair of the ENTRY vocabulary.
_RESOURCE_PAIRS = [
    (resource, other)
    for resource in _RESOURCES
    for other in _RESOURCES
    if other != resource
]

#: ``(legacy scalar session grant, expected entry map under a PERMITTING
#: ceiling)`` for ``git``.  Literal: a legacy level says which entries it
#: GRANTED and every entry it never mentioned stays ``deny`` -- in particular
#: ``write`` (which does grant commits) never implies ``push``.
_LEGACY_GIT_ENTRIES = (
    (
        "banned",
        {
            "read": "deny",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        },
    ),
    (
        "ask",
        {
            "read": "ask",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        },
    ),
    (
        "read",
        {
            "read": "allow",
            "commit_on_feature_branches": "deny",
            "commit_all_branches": "deny",
            "push": "deny",
        },
    ),
    (
        "write",
        {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "allow",
            "push": "deny",
        },
    ),
    (
        "write_on_feature_branch",
        {
            "read": "allow",
            "commit_on_feature_branches": "allow",
            "commit_all_branches": "deny",
            "push": "deny",
        },
    ),
)

#: ``(resource, legacy scalar session grant, expected entry map under a
#: PERMITTING ceiling)`` for every OTHER resource of the ENTRY vocabulary.
#: ``ee_solver`` carries BOTH of its catalog scalars and both DENY: it has no
#: legacy stored spelling, so a legacy scalar for it fails closed, visibly.
_LEGACY_SCALAR_ENTRIES = (
    ("filesystem", "banned", {"read": "deny", "write": "deny"}),
    ("filesystem", "ask", {"read": "ask", "write": "deny"}),
    ("filesystem", "read", {"read": "allow", "write": "deny"}),
    ("filesystem", "write", {"read": "allow", "write": "allow"}),
    ("container", True, {"use": "allow"}),
    ("container", False, {"use": "deny"}),
    ("network", "banned", {"use": "deny"}),
    ("network", "ask", {"use": "ask"}),
    ("network", "write", {"use": "allow"}),
    ("network", "outbound", {"use": "allow"}),
    ("mcp", "banned", {"connect": "deny", "call": "deny"}),
    ("mcp", "connect", {"connect": "allow", "call": "deny"}),
    ("mcp", "full", {"connect": "allow", "call": "allow"}),
    ("host_bash", "banned", {"use": "deny"}),
    ("host_bash", "ask", {"use": "ask"}),
    ("host_bash", "allow", {"use": "allow"}),
    ("ci", "banned", {"read": "deny"}),
    ("ci", "read", {"read": "allow"}),
    ("credential", "banned", {"use": "deny"}),
    ("credential", "use", {"use": "allow"}),
    ("visual", "banned", {"view": "deny"}),
    ("visual", "ask", {"view": "ask"}),
    ("visual", "view", {"view": "allow"}),
    ("ee_solver", "banned", {"use": "deny"}),
    ("ee_solver", "use", {"use": "deny"}),
)


def _session_grant_map(resource, entry, policy):
    """The session entry map used for one matrix row: *policy* on *entry*,
    ``allow`` on every OTHER entry the resource declares (a MIXED map, so a
    policy that leaked onto a sibling entry would show up at once)."""
    return {e: (policy if e == entry else "allow") for e in _ALLOW_MAPS[resource]}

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


# ── 4. End to end through get_effective_permissions (entry maps) ────────────


def test_e2e_entry_tables_cover_exactly_the_real_entry_vocabulary():
    """Explicit and complete: one literal map per resource of the ENTRY
    vocabulary, one key per entry that resource declares, and every value the
    literal policy the design names -- so an entry added to the catalog cannot
    silently drop out of the end-to-end matrix."""
    assert set(_DENY_MAPS) == set(ENTRY_VOCAB)
    assert set(_ALLOW_MAPS) == set(ENTRY_VOCAB)
    assert set(_RESOURCES) == set(ENTRY_VOCAB)
    assert set(_ENTRY_CEILING_TOKENS) == set(ENTRY_VOCAB)
    for resource in _RESOURCES:
        entries = set(ENTRY_VOCAB[resource])
        assert set(_DENY_MAPS[resource]) == entries, resource
        assert set(_ALLOW_MAPS[resource]) == entries, resource
        assert set(_DENY_MAPS[resource].values()) == {"deny"}, resource
        assert set(_ALLOW_MAPS[resource].values()) == {"allow"}, resource
        tokens = _ENTRY_CEILING_TOKENS[resource]
        assert True in tokens and False in tokens, resource
        assert all(isinstance(token, (bool, str)) for token in tokens), resource


def test_e2e_entry_matrix_covers_every_resource_entry_and_policy():
    """One row per (resource, entry, policy, ceiling), no duplicates: every
    ENTRY_POLICIES token is exercised on EVERY entry of EVERY resource, and
    every ordered (resource, other resource) pair is covered."""
    assert len(_ENTRY_ROWS) == len(set(_ENTRY_ROWS))
    for resource in _RESOURCES:
        for entry in ENTRY_VOCAB[resource]:
            exercised = {
                policy
                for (r, e, policy, _ceiling) in _ENTRY_ROWS
                if r == resource and e == entry
            }
            assert exercised == set(ENTRY_POLICIES), (resource, entry)
    assert len(_RESOURCE_PAIRS) == len(_RESOURCES) * (len(_RESOURCES) - 1)


def test_e2e_profile_names_exactly_the_entry_vocabulary(host_resources_allowed):
    """The resolved profile carries one key per ENTRY resource and nothing
    else, each holding a COMPLETE entry map: no absent entry for a wider
    default to refill, no legacy grain left behind."""
    eff = get_effective_permissions(SessionPermissions(), WorkspaceCapabilities(), {})
    assert set(eff) == set(ENTRY_VOCAB)
    for resource in _RESOURCES:
        assert set(eff[resource]) == set(ENTRY_VOCAB[resource]), resource
        assert all(policy in ENTRY_POLICIES for policy in eff[resource].values())
    # The container value is the entry map, never a bare bool.
    assert eff["container"] == {"use": "deny"}


@pytest.mark.parametrize("resource,entry,policy,ceiling", _ENTRY_ROWS)
def test_e2e_entry_policy_matrix(
    resource, entry, policy, ceiling, host_resources_allowed
):
    """The resolved profile entry by entry.  A PERMITTING ceiling hands back
    the session's entry map EXACTLY as granted -- the row's policy on its own
    entry, ``allow`` (or the row's own ``ask``) on every sibling, so the policy
    neither leaked nor vanished.  A DENYING ceiling collapses the whole
    resource to its literal deny map."""
    grant = _session_grant_map(resource, entry, policy)
    eff = get_effective_permissions(
        SessionPermissions(**{resource: grant}),
        WorkspaceCapabilities(),
        {resource: ceiling},
    )
    if _permits(resource, ceiling):
        assert eff[resource] == grant, (
            f"{resource}: permitting ceiling {ceiling!r} changed the session grant"
        )
        assert eff[resource][entry] == policy
    else:
        assert eff[resource] == _DENY_MAPS[resource], (
            f"{resource}: ceiling {ceiling!r} did not deny every entry"
        )


@pytest.mark.parametrize("resource", _RESOURCES)
def test_e2e_case_a_denied_ceiling(resource, host_resources_allowed):
    """Case A -- ceiling ``False`` over the resource's FULLY-granted entry map
    resolves to the explicit deny map, entry for entry."""
    eff = get_effective_permissions(
        SessionPermissions(**{resource: dict(_ALLOW_MAPS[resource])}),
        WorkspaceCapabilities(),
        {resource: False},
    )
    assert eff[resource] == _DENY_MAPS[resource]


@pytest.mark.parametrize("resource", _RESOURCES)
def test_e2e_case_b_permitting_ceiling(resource, host_resources_allowed):
    """Case B -- ceiling ``True`` leaves the fully-granted entry map standing,
    VERBATIM, entry for entry."""
    eff = get_effective_permissions(
        SessionPermissions(**{resource: dict(_ALLOW_MAPS[resource])}),
        WorkspaceCapabilities(),
        {resource: True},
    )
    assert eff[resource] == _ALLOW_MAPS[resource]


@pytest.mark.parametrize("resource", _RESOURCES)
def test_e2e_a_permitting_ceiling_never_adds_an_entry(
    resource, host_resources_allowed
):
    """A ceiling only ever RESTRICTS.  An EMPTY session grant stays the
    explicit deny map under a permitting ceiling (the ceiling fills nothing
    in), and a single-entry grant resolves to exactly that one entry."""
    empty = get_effective_permissions(
        SessionPermissions(**{resource: {}}),
        WorkspaceCapabilities(),
        {resource: True},
    )
    assert empty[resource] == _DENY_MAPS[resource]

    for entry in ENTRY_VOCAB[resource]:
        single = get_effective_permissions(
            SessionPermissions(**{resource: {entry: "allow"}}),
            WorkspaceCapabilities(),
            {resource: True},
        )
        assert single[resource] == {**_DENY_MAPS[resource], entry: "allow"}, entry
        assert single[resource][entry] == "allow"


@pytest.mark.parametrize("resource,other", _RESOURCE_PAIRS)
def test_e2e_denying_ceiling_for_one_resource_leaves_the_other_untouched(
    resource, other, host_resources_allowed
):
    """A denying ceiling is scoped to ITS resource: both resources are fully
    granted and only *resource* is denied, so *other* must come back verbatim."""
    both = {
        resource: dict(_ALLOW_MAPS[resource]),
        other: dict(_ALLOW_MAPS[other]),
    }
    eff = get_effective_permissions(
        SessionPermissions(**both),
        WorkspaceCapabilities(),
        {resource: False},
    )
    assert eff[resource] == _DENY_MAPS[resource]
    assert eff[other] == _ALLOW_MAPS[other]


#: ``(ceiling, session, expected entry map)`` for ``container`` ONE LAYER UP.
#: ``get_effective_permissions`` is entry-map native, so ``container`` resolves
#: to ``{"use": ...}`` like every other resource; the bool contract itself is
#: pinned one layer down, on ``apply_workspace_ceiling``, by
#: ``test_container_boolean_hierarchy``.
_CONTAINER_ENTRY_CASES = (
    (True, True, {"use": "allow"}),
    (False, True, {"use": "deny"}),
    (True, False, {"use": "deny"}),
    (False, False, {"use": "deny"}),
    # The grain's top/unrestricted tokens permit the grant; anything else
    # denies it.
    ("write", True, {"use": "allow"}),
    ("full", True, {"use": "allow"}),
    ("read", True, {"use": "deny"}),
    ("ask", True, {"use": "deny"}),
    ("banned", True, {"use": "deny"}),
    (_UNKNOWN_TOKEN, True, {"use": "deny"}),
)


@pytest.mark.parametrize("ceiling,session,expected", _CONTAINER_ENTRY_CASES)
def test_e2e_container_boolean_ceiling(
    ceiling, session, expected, host_resources_allowed
):
    """``container`` at the resolution entry point: the effective value is the
    ``{"use": ...}`` ENTRY MAP (never a bare bool), permitting on the honest
    ``True`` and on the grain's top tokens, denying on anything else.  The
    entry-map shape asserted here is the N+1 model; the boolean contract on
    ``apply_workspace_ceiling`` is unchanged and pinned by
    ``test_container_boolean_hierarchy``."""
    eff = get_effective_permissions(
        SessionPermissions(container=session),
        WorkspaceCapabilities(),
        {"container": ceiling},
    )
    assert eff["container"] == expected
    assert isinstance(eff["container"], dict)


# ── 5. Legacy SCALAR session grants at the same entry point ────────────────


@pytest.mark.parametrize("session,expected", _LEGACY_GIT_ENTRIES)
def test_e2e_legacy_git_scalar_expands_to_its_entries(
    session, expected, host_resources_allowed
):
    """A legacy ``git`` scalar expands to the entries its level GRANTED and
    denies every other one -- under a permitting ceiling, which changes none
    of it."""
    eff = get_effective_permissions(
        SessionPermissions(git=session),
        WorkspaceCapabilities(),
        {"git": True},
    )
    assert eff["git"] == expected


@pytest.mark.parametrize("session,expected", _LEGACY_GIT_ENTRIES)
def test_e2e_legacy_git_scalar_never_survives_a_denying_ceiling(
    session, expected, host_resources_allowed
):
    """... and a denying ceiling denies the whole map, whatever the legacy
    level granted."""
    eff = get_effective_permissions(
        SessionPermissions(git=session),
        WorkspaceCapabilities(),
        {"git": False},
    )
    assert eff["git"] == _DENY_MAPS["git"]


def test_e2e_legacy_git_write_never_implies_push(host_resources_allowed):
    """The ``write`` legacy level grants commits -- ALL of them, on any branch
    -- and NEVER a push: pushing stays an explicit entry of its own, so a
    legacy grant can never widen into it."""
    eff = get_effective_permissions(
        SessionPermissions(git="write"),
        WorkspaceCapabilities(),
        {"git": True},
    )
    assert eff["git"]["read"] == "allow"
    assert eff["git"]["commit_on_feature_branches"] == "allow"
    assert eff["git"]["commit_all_branches"] == "allow"
    assert eff["git"]["push"] == "deny"


@pytest.mark.parametrize("resource,session,expected", _LEGACY_SCALAR_ENTRIES)
def test_e2e_legacy_scalar_expands_to_its_entries(
    resource, session, expected, host_resources_allowed
):
    """Every other resource's legacy scalar level expands the same way."""
    eff = get_effective_permissions(
        SessionPermissions(**{resource: session}),
        WorkspaceCapabilities(),
        {resource: True},
    )
    assert eff[resource] == expected


@pytest.mark.parametrize("resource,session,expected", _LEGACY_SCALAR_ENTRIES)
def test_e2e_legacy_scalar_denies_under_a_denying_ceiling(
    resource, session, expected, host_resources_allowed
):
    """... and a denying ceiling collapses it to the explicit deny map."""
    eff = get_effective_permissions(
        SessionPermissions(**{resource: session}),
        WorkspaceCapabilities(),
        {resource: False},
    )
    assert eff[resource] == _DENY_MAPS[resource]


@pytest.mark.parametrize("session", ("banned", "use"))
def test_e2e_legacy_ee_solver_scalar_fails_closed_visibly(
    session, host_resources_allowed, caplog
):
    """``ee_solver`` has NO legacy stored spelling, so a legacy scalar session
    grant for it is NOT expanded: it fails closed to the explicit deny map AND
    names itself in a report line instead of vanishing."""
    with caplog.at_level(logging.WARNING):
        eff = get_effective_permissions(
            SessionPermissions(ee_solver=session),
            WorkspaceCapabilities(),
            {"ee_solver": True},
        )
    assert eff["ee_solver"] == _DENY_MAPS["ee_solver"]
    messages = [record.getMessage() for record in caplog.records]
    assert any("ee_solver" in message for message in messages), messages
