# tests/test_paused_eof_is_not_runtime_lost.py
"""A paused runtime's EOF is NOT ``WorkerRuntimeLost`` (D4b).

The bug this file pins
----------------------
Pausing a session stops the worker runtime, so the runtime's stream ends and
``ProcessWorkerRuntime._on_eof`` resolves every still-pending query.  It
resolved them all with ``_terminal_reply(query_id, 'runtime_lost')`` -- one
answer for two completely different situations:

* the runtime DIED (crash, SIGKILL, broken socket) -- ``runtime_lost`` is the
  truth, and the caller's answer to it is to respawn or kill the worker;
* the runtime was PAUSED -- it did exactly what it was told.  Reporting
  ``runtime_lost`` there is a verdict about a death that did not happen, and
  it discards the pause: the caller is told to treat a healthy, deliberately
  parked worker as lost.

The fix does not invent a new verdict.  It builds a reply whose ``status`` is
one of :data:`PAUSE_REPLY_STATUSES`, which ``_result_or_verdict``'s pause row
ranks ABOVE ``ok`` and turns into the same INTERMEDIATE report a pause frame
produces (``status='paused'``, ``intermediate=True``) -- so a paused EOF and a
paused reply are reported identically, and neither is a verdict.

What is NOT weakened (and is pinned here as well): with no pause requested and
no pause frame observed for the query, EOF still resolves with the terminal
``runtime_lost`` frame, byte for byte, and ``dispatch_query`` still raises
``WorkerRuntimeLost``.  A dead runtime is not softened into a pause.

In-process only: the runtime is never started; ``_route`` is driven with frames
built by ``Reply.to_frame`` (exactly what a decoded frame is) and ``_on_eof`` is
called directly, which is what the reader thread does when the stream ends.

Run:  python3 -m pytest tests/test_paused_eof_is_not_runtime_lost.py -q
"""

from __future__ import annotations

import json
from concurrent import futures
from typing import Any

import pytest

from tools.workspace.worker_runtime_process import ProcessWorkerRuntime
from tools.workspace.worker_runtime_process import WorkerRuntimeLost
from tools.workspace.worker_runtime_protocol import Reply

WORKER = "alpha"
INSTANCE = 1
EPOCH = 7

QUERY_ID = "job-paused-eof"

#: Long enough that nothing below can be the budget running out.
BUDGET = 30.0


def _runtime() -> ProcessWorkerRuntime:
    """A REAL runtime that is never started: no child, no socket, no spawn."""

    return ProcessWorkerRuntime({"worker": WORKER, "instance": INSTANCE, "epoch": EPOCH})


def _frame(message: Any, seq: int = 1) -> dict:
    """The envelope a decoder hands ``_route`` for *message* (§4.2)."""

    return message.to_frame(seq=seq, worker=WORKER, instance=INSTANCE, epoch=EPOCH)


def _pause_reply(query_id: str, envelope: Any = None, ok: bool = True) -> Reply:
    return Reply(
        query_id=query_id,
        ok=ok,
        envelope=dict({"status": "paused", "content": "half a turn"} if envelope is None else envelope),
        elapsed_seconds=0.0,
    )


class _EofOnDispatchOutbox:
    """An outbox that ends the stream while the dispatch is in flight.

    Stands in for the child process AND its reader thread on the one seam that
    matters: the query is sent, and before any reply can arrive the stream ends
    -- which is what a paused runtime looks like from this side.
    """

    def __init__(self, runtime: ProcessWorkerRuntime, *, request_pause: bool = True) -> None:
        self._runtime = runtime
        self._request_pause = request_pause
        self.sent: "list[Any]" = []

    def put(self, message: Any) -> None:
        self.sent.append(message)
        if self._request_pause:
            # The latch the waiter reads, set directly: the PUBLIC verb
            # (``request_pause``) is itself a control frame over this very
            # outbox, so calling it from ``put`` would re-enter this method.
            self._runtime._pause_requested.set()
        self._runtime._on_eof()


# ---------------------------------------------------------------------------
# (a) the reply an EOF resolves a PAUSED query with
# ---------------------------------------------------------------------------


def test_a_requested_pause_turns_the_eof_reply_into_a_pause() -> None:
    """The whole bug in one frame: a paused EOF must not say ``runtime_lost``."""

    runtime = _runtime()
    runtime._pending[QUERY_ID] = future = futures.Future()
    runtime._pause_requested.set()

    runtime._on_eof()

    assert future.done(), "EOF still resolves the wait -- it just stops lying"
    reply = future.result()
    assert reply.envelope["status"] in ("pause", "paused"), (
        "a paused stream must resolve with a pause status, got "
        f"{reply.envelope['status']!r}"
    )
    assert reply.envelope["status"] != "runtime_lost"
    assert reply.ok is False, "no answer was produced, so this is not an ok reply"


def test_an_observed_pause_frame_is_quoted_by_the_eof_reply() -> None:
    """When the child already spelled the pause, EOF keeps the child's word."""

    runtime = _runtime()
    runtime._pending[QUERY_ID] = futures.Future()
    runtime._route(_frame(_pause_reply(QUERY_ID)))
    assert runtime._pause_observations.get(QUERY_ID) == "paused"
    runtime._pending[QUERY_ID] = future = futures.Future()

    runtime._on_eof()

    assert future.result().envelope["status"] == "paused"


def test_the_eof_reply_is_the_only_thing_the_pause_row_sees() -> None:
    """``_result_or_verdict`` ranks it as a PAUSE, never as a lost runtime."""

    runtime = _runtime()
    runtime._pending[QUERY_ID] = future = futures.Future()
    runtime._pause_requested.set()
    runtime._on_eof()

    report = runtime._result_or_verdict(QUERY_ID, future.result(), BUDGET)

    payload = json.loads(report)
    assert payload["status"] == "paused"
    assert payload["intermediate"] is True
    assert payload["query_id"] == QUERY_ID
    assert payload["response"] == "", "there was no text to carry, and none is invented"


# ---------------------------------------------------------------------------
# (b) end to end over §4.8: the caller gets the intermediate report
# ---------------------------------------------------------------------------


def test_a_dispatch_interrupted_by_a_paused_eof_returns_the_paused_report() -> None:
    """Not a ``WorkerRuntimeLost`` raise: a paused query RETURNS, marked."""

    runtime = _runtime()
    runtime._outbox = _EofOnDispatchOutbox(runtime)

    report = runtime.dispatch_query("write half an answer", BUDGET)

    payload = json.loads(report)
    assert payload["status"] == "paused"
    assert payload["intermediate"] is True
    assert payload["pause_status"] in ("pause", "paused")
    assert payload["query_id"] == runtime._outbox.sent[0].query_id
    assert runtime._pending == {}, "nothing may stay waiting on a dead stream"


def test_the_paused_eof_still_marks_the_runtime_lost_for_later_dispatches() -> None:
    """The stream really is gone: only the REPORT of the in-flight query changes."""

    runtime = _runtime()
    runtime._outbox = _EofOnDispatchOutbox(runtime)

    runtime.dispatch_query("write half an answer", BUDGET)

    assert runtime._lost is True
    with pytest.raises(WorkerRuntimeLost):
        runtime.dispatch_query("one more", BUDGET)


# ---------------------------------------------------------------------------
# (c) the regression that must NOT move: a genuine death
# ---------------------------------------------------------------------------


def test_an_unpaused_eof_is_still_a_terminal_runtime_lost_reply() -> None:
    """Byte for byte the old frame: no pause requested, no pause observed."""

    runtime = _runtime()
    runtime._pending[QUERY_ID] = future = futures.Future()

    runtime._on_eof()

    reply = future.result()
    assert reply.query_id == QUERY_ID
    assert reply.ok is False
    assert reply.envelope == {"status": "runtime_lost", "response": None}
    assert reply.elapsed_seconds == 0.0


def test_a_dispatch_interrupted_by_an_unpaused_eof_raises_runtime_lost() -> None:
    """A dead runtime must keep failing its query TERMINALLY."""

    runtime = _runtime()
    runtime._outbox = _EofOnDispatchOutbox(runtime, request_pause=False)

    with pytest.raises(WorkerRuntimeLost) as raised:
        runtime.dispatch_query("write an answer", BUDGET)

    assert raised.value.reply is not None
    assert raised.value.reply.envelope["status"] == "runtime_lost"


def test_clearing_the_pause_restores_the_terminal_reply() -> None:
    """The test above is about the pause, not about the runtime: clear it and
    the very next dead stream reports ``runtime_lost`` again."""

    runtime = _runtime()
    runtime._pause_requested.set()
    runtime.clear_pause()
    runtime._pending[QUERY_ID] = future = futures.Future()

    runtime._on_eof()

    assert future.result().envelope["status"] == "runtime_lost"
