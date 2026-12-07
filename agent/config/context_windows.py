"""The ONE source of truth for model context windows (and the thresholds derived from them).

Why this module exists
----------------------
The context window of a model was previously asserted in two independent
places -- ``WorkerThread.max_context_tokens`` (a dict plus ``return 128000``)
and ``TokenCounter.get_model_context_window`` (another dict, a different
ordering, and its own ``default: 128000``).  The two disagreed for real
models (``gpt-4o`` landed on 8192 in one and 128000 in the other) and, for a
model nobody had taught them about, both silently *invented* a number.  A
fabricated capability fact is worse than an acknowledged gap: everything
downstream (threshold ladders, summarisation pressure, UI gauges) is computed
from it and nothing anywhere says it was a guess.

So: one table, one resolver, and a hard rule that anything not in the table
is reported as an ASSUMPTION -- labelled (``source == "assumed"``) and
announced once per model name.

An assumed window is a GUESS
----------------------------
``CONTEXT_WINDOW_ASSUMED`` is not a capability fact about any model.  It is a
deliberately small, conservative floor so that budgeting errs towards
summarising too early rather than overflowing a real window.  Callers that
need to distinguish fact from guess must use :func:`resolve_context_window`
(or ``WorkerThread.context_window_source``) -- the bare token count tells you
nothing about which it is.

Silencing the warning
---------------------
Add the model to :data:`MODEL_CONTEXT_WINDOWS` below.  That is the only
supported way: there is no way to "just make it quiet" without telling this
module what the model's window actually is, which is the point.

Environment override
--------------------
``THOUGHTMACHINE_CONTEXT_WINDOW_ASSUMED`` overrides the assumed floor
(useful when pointing the agent at a local model whose window you know but
whose name this table has never seen).  It is parsed defensively: anything
that is not a positive integer is ignored (and noted at DEBUG level), because
a typo in an environment variable must never take the agent down.
"""

from __future__ import annotations

import logging
import os
from typing import Dict, Optional, Set, Tuple

logger = logging.getLogger(__name__)

#: Model name (fragment) -> context window in tokens.
#:
#: This is the union of the two tables that used to live in
#: ``tools/workspace/worker_thread.py`` and ``agent/core/token_counter.py``;
#: every real model entry from both is preserved.  The one thing deliberately
#: NOT carried over is ``token_counter``'s ``'default': 128000`` row -- an
#: entry whose *key* was the word "default" is exactly the fabrication this
#: slice removes (it also matched any model name containing "default").
#:
#: Matching is by substring, most specific (longest) key first, so
#: ``gpt-4o`` resolves to 128000 rather than being swallowed by ``gpt-4``.
MODEL_CONTEXT_WINDOWS: Dict[str, int] = {
    # --- OpenAI -----------------------------------------------------------
    "gpt-4o": 128_000,
    "gpt-4-turbo": 128_000,
    "gpt-4-32k": 32_768,
    "gpt-4": 8_192,
    "gpt-3.5-turbo-instruct": 4_096,
    "gpt-3.5-turbo-16k": 16_385,
    "gpt-3.5-turbo": 16_385,
    "gpt-3.5": 16_385,
    # --- DeepSeek ---------------------------------------------------------
    "deepseek-reasoner": 128_000,
    "deepseek-chat": 128_000,
    "deepseek-coder": 128_000,
    "deepseek": 128_000,
    # --- Anthropic --------------------------------------------------------
    "claude-3-opus": 200_000,
    "claude-3-sonnet": 200_000,
    "claude-3-haiku": 200_000,
    "claude": 200_000,
    # --- StepFun ----------------------------------------------------------
    "step-3.5": 128_000,
}

#: The window used for a model this table does not know.  A GUESS, not a fact.
CONTEXT_WINDOW_ASSUMED: int = 32_000

#: Environment variable that overrides :data:`CONTEXT_WINDOW_ASSUMED`.
CONTEXT_WINDOW_ASSUMED_ENV: str = "THOUGHTMACHINE_CONTEXT_WINDOW_ASSUMED"

#: Fraction of the resolved context window at which token state turns WARNING.
WARNING_RATIO: float = 0.60

#: Fraction of the resolved context window at which token state turns CRITICAL.
CRITICAL_RATIO: float = 0.80

#: Model names already announced as assumed-window (one WARNING per name).
_assumed_warned: Set[str] = set()

#: Resolver source values.
SOURCE_TABLE = "table"
SOURCE_ASSUMED = "assumed"

# Longest fragment first: "gpt-4-turbo" must win over "gpt-4".
_MATCH_ORDER: Tuple[str, ...] = tuple(
    sorted(MODEL_CONTEXT_WINDOWS, key=len, reverse=True)
)


def reset_assumed_warnings() -> None:
    """Forget which models have already been warned about (test hook)."""
    _assumed_warned.clear()


def assumed_context_window() -> int:
    """Return the assumed window, honouring ``THOUGHTMACHINE_CONTEXT_WINDOW_ASSUMED``.

    A malformed override (non-integer, zero, negative) is ignored rather than
    raised: the environment is not a trusted input channel.
    """
    raw = os.environ.get(CONTEXT_WINDOW_ASSUMED_ENV)
    if raw is None:
        return CONTEXT_WINDOW_ASSUMED
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        logger.debug(
            "Ignoring non-integer %s=%r; using the assumed context window %d",
            CONTEXT_WINDOW_ASSUMED_ENV, raw, CONTEXT_WINDOW_ASSUMED,
        )
        return CONTEXT_WINDOW_ASSUMED
    if value <= 0:
        logger.debug(
            "Ignoring non-positive %s=%r; using the assumed context window %d",
            CONTEXT_WINDOW_ASSUMED_ENV, raw, CONTEXT_WINDOW_ASSUMED,
        )
        return CONTEXT_WINDOW_ASSUMED
    return value


def _warn_assumed_once(model_name: str, window: int) -> None:
    """Emit exactly one WARNING per model name for an assumed window."""
    if model_name in _assumed_warned:
        return
    _assumed_warned.add(model_name)
    logger.warning(
        "No context window is known for model %r; assuming %d tokens. "
        "This is a GUESS, not a property of the model -- token thresholds and "
        "context budgets derived from it are approximate. Add the model to "
        "MODEL_CONTEXT_WINDOWS in agent/config/context_windows.py to silence "
        "this warning (or set %s to override the assumed floor).",
        model_name, window, CONTEXT_WINDOW_ASSUMED_ENV,
    )


def resolve_context_window(model: Optional[str]) -> Tuple[int, str]:
    """Resolve ``model`` to ``(tokens, source)``.

    Args:
        model: The model name as configured (any casing, possibly decorated,
            e.g. ``"gpt-4o-2024-08-06"``).

    Returns:
        ``(tokens, source)`` where ``source`` is :data:`SOURCE_TABLE` when the
        window came from :data:`MODEL_CONTEXT_WINDOWS`, or
        :data:`SOURCE_ASSUMED` when it did not.  ``source == "assumed"`` means
        the number is a GUESS; callers that surface the value to a user or
        compute budgets from it should label it as such.

    Notes:
        An empty/None model name resolves to the assumed window *without* a
        warning: there is no model to name, and "no model configured yet" is
        not the same signal as "a model nobody taught us about".
    """
    name = "" if model is None else str(model).strip().lower()

    if name:
        exact = MODEL_CONTEXT_WINDOWS.get(name)
        if exact is not None:
            return exact, SOURCE_TABLE
        for fragment in _MATCH_ORDER:
            if fragment in name:
                return MODEL_CONTEXT_WINDOWS[fragment], SOURCE_TABLE

    window = assumed_context_window()
    if name:
        _warn_assumed_once(name, window)
    return window, SOURCE_ASSUMED


def thresholds_for(window: int) -> Tuple[int, int]:
    """Return ``(warning, critical)`` token thresholds for ``window``.

    ``warning`` is :data:`WARNING_RATIO` of the window, ``critical`` is
    :data:`CRITICAL_RATIO`, both truncated to concrete ints -- never floats,
    never ``None``.  The token-state ladder compares token counts against
    these with plain integer comparisons, so ``None`` reaching it would be a
    ``TypeError`` in the middle of a turn; derivation happens here, once, at
    config-construction time instead.
    """
    try:
        tokens = int(window)
    except (TypeError, ValueError):
        tokens = 0
    if tokens <= 0:
        # Nothing sensible to derive from; fall back to the assumed floor
        # rather than emitting a degenerate (0, 0) ladder.
        tokens = assumed_context_window()
    return int(tokens * WARNING_RATIO), int(tokens * CRITICAL_RATIO)
