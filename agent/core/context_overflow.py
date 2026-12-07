"""Detect provider context-length errors and shrink the history for one retry.

Two deliberately small, total functions:

``is_context_length_error(exc)``
    Answer "did the provider reject this request because it was too long?".
    Providers word this differently and wrap it differently (typed error
    classes, ``error_type``/``code`` fields, HTTP 400 bodies, plain strings),
    so the predicate scans every string it can reach on the exception for the
    published markers and returns ``False`` for anything it does not
    recognise.  It never raises and never guesses: an unknown error must keep
    its existing handling (a context overflow is the ONLY error that may
    prune history).

``prune_oldest(messages, fraction=0.10)``
    Build the shrunken message list used for the ONE retry after such an
    error: drop the oldest slice of the conversation, never a system
    message, never the newest message, and never half of a tool-call/result
    pair.

This module holds no policy about WHEN to prune (that lives in
``agent/core/agent.py``) and no knowledge of any model's real context window
-- the limit is whatever the user declared as ``token_limit``.
"""
from typing import Any, List, Sequence, Tuple

#: Every marker a provider is known to use when it rejects a request for
#: length.  Matched case-insensitively as a substring of any reachable string.
CONTEXT_LENGTH_MARKERS: Tuple[str, ...] = (
    # OpenAI / OpenAI-compatible
    "context_length_exceeded",
    "maximum context length",
    "reduce the length of the messages",
    # Anthropic
    "prompt is too long",
    "exceed context limit",  # "input length and `max_tokens` exceed context limit"
)

#: Attributes scanned on the exception (and on nested objects it carries).
#: These are where the provider clients keep the reason: ``error_type`` is
#: our own LLMError tag, ``code``/``body``/``response`` are the transport's.
_SCAN_ATTRS: Tuple[str, ...] = (
    "error_type",
    "code",
    "type",
    "message",
    "body",
    "detail",
    "error",
    "response",
)

_MAX_DEPTH = 3

#: Roles that are never dropped: the system prompt carries the instructions.
_PROTECTED_ROLES = ("system",)
_TOOL_ROLE = "tool"


def _stringify(value: Any) -> str:
    """``str(value)`` that cannot raise."""
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        try:
            return value.decode("utf-8", "replace")
        except Exception:  # pragma: no cover - decode(..., 'replace') is total
            return ""
    try:
        return str(value)
    except Exception:  # pragma: no cover - a hostile __str__ only
        return ""


def _safe_getattr(obj: Any, name: str) -> Any:
    try:
        return getattr(obj, name, None)
    except Exception:  # pragma: no cover - a raising property only
        return None


def _collect_texts(value: Any, out: List[str], depth: int = 0) -> None:
    """Append every string reachable from *value* to *out* (bounded depth)."""
    if value is None or depth > _MAX_DEPTH:
        return
    if isinstance(value, str):
        out.append(value)
        return
    if isinstance(value, (bytes, bytearray)):
        out.append(_stringify(value))
        return
    if isinstance(value, BaseException):
        out.append(_stringify(value))
        _collect_texts(_safe_getattr(value, "args"), out, depth + 1)
        for attr in _SCAN_ATTRS:
            _collect_texts(_safe_getattr(value, attr), out, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            out.append(_stringify(key))
            _collect_texts(item, out, depth + 1)
        return
    if isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            _collect_texts(item, out, depth + 1)
        return
    if isinstance(value, (int, float, bool)):
        out.append(_stringify(value))
        return
    # Arbitrary object (a typed provider error): scan the same attributes.
    out.append(_stringify(value))
    for attr in _SCAN_ATTRS:
        _collect_texts(_safe_getattr(value, attr), out, depth + 1)


def is_context_length_error(exc: Any) -> bool:
    """True when *exc* is a provider complaint about the request's LENGTH.

    Defensive by construction: anything unreadable, empty or unrecognised is
    ``False``, and this never raises.  A false POSITIVE is dangerous (it
    would prune history for an unrelated failure), so the marker list is
    limited to the phrasings providers actually publish.
    """
    if exc is None:
        return False
    texts: List[str] = []
    try:
        _collect_texts(exc, texts)
    except Exception:  # pragma: no cover - _collect_texts is already total
        return False
    if not texts:
        return False
    haystack = " ".join(texts).lower()
    return any(marker in haystack for marker in CONTEXT_LENGTH_MARKERS)


def _role(msg: Any) -> str:
    """Message role, '' when the message is not readable."""
    try:
        if hasattr(msg, "get"):
            return _stringify(msg.get("role"))
        return ""
    except Exception:  # pragma: no cover - defensive
        return ""


def _has_tool_calls(msg: Any) -> bool:
    try:
        if hasattr(msg, "get"):
            return bool(msg.get("tool_calls"))
        return False
    except Exception:  # pragma: no cover - defensive
        return False


def _group_blocks(messages: Sequence[Any]) -> List[List[int]]:
    """Split *messages* into atomic index blocks.

    A block is the smallest unit that can be dropped without corrupting the
    request: an assistant message carrying ``tool_calls`` binds the ``tool``
    results that answer it, and an unexpected (orphaned) ``tool`` message
    binds to whatever precedes it so it can never become the first message of
    a block on its own.
    """
    blocks: List[List[int]] = []
    index = 0
    total = len(messages)
    while index < total:
        msg = messages[index]
        if _has_tool_calls(msg):
            end = index + 1
            while end < total and _role(messages[end]) == _TOOL_ROLE:
                end += 1
            blocks.append(list(range(index, end)))
            index = end
            continue
        if _role(msg) == _TOOL_ROLE and blocks:
            blocks[-1].append(index)
        else:
            blocks.append([index])
        index += 1
    return blocks


def _coerce_fraction(fraction: Any) -> float:
    """A usable fraction in (0, 1]; garbage falls back to the 10% default."""
    try:
        value = float(fraction)
    except (TypeError, ValueError):
        return 0.10
    if value != value or value <= 0:  # NaN or non-positive
        return 0.10
    return min(value, 1.0)


def prune_oldest(messages: Sequence[Any], fraction: float = 0.10) -> Tuple[List[Any], int]:
    """Drop the oldest ``fraction`` of *messages*.

    Returns ``(kept, dropped_count)`` where ``kept`` is a NEW list (the input
    is never mutated) and ``dropped_count`` counts the messages removed.

    Guarantees, in order of precedence:

    * a ``system`` message is never dropped;
    * the newest message is never dropped;
    * an assistant ``tool_calls`` message and its ``tool`` results are kept
      or dropped together;
    * at least one non-system message survives while one exists;
    * nothing is dropped when there is nothing droppable (``dropped_count``
      is 0 and ``kept`` is a copy of the input).
    """
    original = list(messages)
    if not original:
        return [], 0
    target = max(1, int(round(len(original) * _coerce_fraction(fraction))))

    blocks = _group_blocks(original)
    protected = set(blocks[-1])  # the newest message and its group
    protected.update(
        index for index, msg in enumerate(original)
        if _role(msg) in _PROTECTED_ROLES
    )

    kept_non_system = sum(
        1 for msg in original if _role(msg) not in _PROTECTED_ROLES
    )

    dropped: set = set()
    dropped_count = 0
    for block in blocks:
        if dropped_count >= target:
            break
        if any(index in protected for index in block):
            continue
        removable = [
            index for index in block
            if _role(original[index]) not in _PROTECTED_ROLES
        ]
        if not removable:
            continue
        if kept_non_system - len(removable) < 1:
            break  # never empty the conversation of real exchanges
        dropped.update(block)
        dropped_count += len(removable)
        kept_non_system -= len(removable)

    if not dropped_count:
        return original, 0
    kept = [msg for index, msg in enumerate(original) if index not in dropped]
    return kept, dropped_count
