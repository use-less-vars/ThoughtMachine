"""test_restriction_rules_table.py — the restriction table pinned as DATA.

Operator decision 2026-12-01: a summary has nothing to do with HALTING. Every
halt reason ('timeout', 'pause', 'turn', 'stop') restricts the turn to
``Respond`` ONLY and spends its one grace respond. Compaction belongs to the
TOKEN ceiling alone, which is therefore the only reason that grants
``SummarizeTool`` and the write-only escape set.

These tests read the table directly (``RESTRICTION_RULES`` through
``restriction_rule()`` / ``allowed_tools_for_rule()``) instead of going through
``AgentState``: the table IS the decision, so it is pinned where it is declared.

Run with::

    pytest tests/test_restriction_rules_table.py -v
"""

from __future__ import annotations

from agent.core.state import (
    RESTRICTION_RULES,
    UNKNOWN_RESTRICTION_RULE,
    WRITE_ESCAPE_TOOLS,
    allowed_tools_for_rule,
    restriction_rule,
)


def _allowed(reason: str) -> list[str]:
    """The exact allow-list the table declares for ``reason``."""
    return allowed_tools_for_rule(restriction_rule(reason))


def test_token_grants_respond_summarize_and_the_write_escape_set():
    """'token' is the ONE escaping reason: compaction plus the write hatch."""
    assert _allowed('token') == ['Respond', 'SummarizeTool'] + list(WRITE_ESCAPE_TOOLS)


def test_timeout_grants_respond_only():
    """A timeout is a HALT: no summarise (it is an offer to continue), no hatch."""
    assert _allowed('timeout') == ['Respond']


def test_pause_grants_respond_only():
    """'pause' is a halt like every other halt reason."""
    assert _allowed('pause') == ['Respond']


def test_turn_grants_respond_only():
    """The turn-limit halt grants nothing beyond the grace Respond."""
    assert _allowed('turn') == ['Respond']


def test_stop_grants_respond_only_and_is_a_declared_row():
    """'stop' is a halt with a row of its own, not the fail-safe fall-through."""
    assert _allowed('stop') == ['Respond']
    assert restriction_rule('stop') is not UNKNOWN_RESTRICTION_RULE, (
        "'stop' must be a DECLARED row, never the fail-safe fall-through"
    )
    assert 'stop' in RESTRICTION_RULES
    assert restriction_rule('stop') is RESTRICTION_RULES['stop']
    # Severity is what arbitration orders by, so stop's must be its own number
    # (highest known: a stop is the most final of the halt reasons) and must
    # stay below the fail-safe.
    severities = {r: rule.severity for r, rule in RESTRICTION_RULES.items()}
    assert severities['stop'] == 50
    assert severities['stop'] not in [s for r, s in severities.items() if r != 'stop'], severities
    assert severities['stop'] < UNKNOWN_RESTRICTION_RULE.severity, severities


def test_unknown_reason_fails_safe_to_respond_only():
    """An undeclared reason never inherits a neighbour's row."""
    assert _allowed('nope') == ['Respond']
    assert _allowed('') == ['Respond']
    assert restriction_rule('nope') is UNKNOWN_RESTRICTION_RULE
