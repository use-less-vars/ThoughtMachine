"""A JSON-OBJECT string ``context`` must not be read as a second task.

Measured (Infra 69): a caller whose dict-valued ``context`` arrived as TEXT
passed ``context='{"briefing": ...}'`` together with ``worker_query``, and got

    Ambiguous task: worker_query='...' but context['query']='{"briefing": ...}'.

``coerce_context`` wrapped ANY string as ``{"query": <the whole JSON text>}``,
so ``_fold_query_into_context`` saw two different tasks and refused -- naming a
competing task that never existed -- and the briefing was then dropped, leaving
the worker built from an incomplete spec.  The refusal is right in spirit
(refuse rather than silently dispatch one of two tasks) and wrong in diagnosis.

The two properties under test:

1. a string that PARSES as a JSON object IS that context, so a JSON-encoded
   briefing reaches the worker and the task stays ``worker_query``;
2. the genuine ambiguity refusal is UNTOUCHED: two DIFFERENT tasks -- a real
   ``worker_query`` and a context that parses to an object with a different
   ``query`` -- are still refused, naming both.
"""

import json

import pytest

from tools.workspace.worker import Worker


def _spawn(**kwargs):
    return Worker(action="spawn", worker_name="test-worker-spellings", **kwargs)


def test_json_object_string_context_is_parsed_and_the_briefing_reaches_the_task():
    """The briefing reaches the task instead of being refused as a rival task."""
    encoded = json.dumps({"briefing": "the vault holds the plan", "style": "precise"})
    thread = _spawn(worker_query="do the thing", context=encoded)

    assert thread.context.get("query") is None, (
        "a JSON-object context was still wrapped as a task: "
        f"context={thread.context!r} -- the briefing is being read as a query"
    )
    assert thread.context.get("briefing") == "the vault holds the plan", (
        f"the briefing did not survive normalisation: context={thread.context!r}"
    )

    # The spawn's normalisation step must not refuse, and must keep the briefing.
    thread._fold_query_into_context()
    assert thread.context.get("query") == "do the thing", (
        f"the task was not taken from worker_query: context={thread.context!r}"
    )
    assert thread.context.get("briefing") == "the vault holds the plan", (
        f"folding the task dropped the briefing: context={thread.context!r}"
    )


def test_two_different_tasks_are_still_refused_and_both_are_named():
    """CONTROL: a context that PARSES to a different task is still ambiguous.

    This is the control that must not become a different control: parsing must
    not be allowed to win over the other task and dispatch one of the two.
    """
    encoded = json.dumps({"query": "a DIFFERENT task"})
    thread = _spawn(worker_query="the requested task", context=encoded)

    with pytest.raises(ValueError) as excinfo:
        thread._fold_query_into_context()

    message = str(excinfo.value)
    assert "Ambiguous task" in message, (
        f"two different tasks were not refused as ambiguous: {message}"
    )
    assert "the requested task" in message, (
        f"the refusal does not name the worker_query: {message}"
    )
    assert "a DIFFERENT task" in message, (
        f"the refusal does not name the task the context carried: {message}"
    )


def test_a_non_json_string_context_is_still_raw_text():
    """CONTROL: a plain string is the documented 'this string is the task'.

    Refusing it (instead of parsing only what parses) would break a spelling
    the tool description promises, so it must keep working byte-for-byte.
    """
    thread = _spawn(context="Review src/")

    assert thread.context == {"query": "Review src/"}, (
        f"a non-JSON string context was reinterpreted: context={thread.context!r}"
    )
    assert thread._raw_context == "Review src/", (
        "the pre-coercion string was lost: a follow-up would stop seeing raw "
        f"briefing text (_raw_context={thread._raw_context!r})"
    )


def test_a_json_object_string_context_is_a_context_on_a_followup_too():
    """The same string on 'query'/'submit_query' must not become the task."""
    thread = Worker(
        action="query",
        worker_name="test-worker-spellings",
        worker_query="status?",
        context=json.dumps({"briefing": "plan v2"}),
    )

    composed, note = thread._compose_followup_query()

    assert composed.endswith("status?"), (
        f"worker_query stopped being the query being sent: {composed!r}"
    )
    assert "plan v2" in composed, (
        f"the JSON-encoded briefing did not reach the follow-up block: {composed!r}"
    )
    assert note is None, f"the context was reported as dropped: note={note!r}"
