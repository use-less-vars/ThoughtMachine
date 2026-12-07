# tests/test_paused_reply_delivered.py
"""A pause the child REPLIED to is DELIVERED, and delivered as INTERMEDIATE (D4).

The bug this file pins
----------------------
When a worker is paused while a query is in flight, the child unwinds the tool
it has in hand and REPLIES -- carrying the text it had written when it parked.
That reply used to be recorded as an "observation" and dropped: the waiter kept
waiting out its whole budget for a final answer that could never arrive (the
body is parked until an operator resumes it), and when the budget ran out it
reported a pause over a report that already existed.

Two things must both be true after the fix, and each has its own half:

* DELIVERED. The frame resolves the waiting future like any other reply, so the
  caller is handed the paused child's text at once instead of after a budget.
  A delivered reply also outranks the ``PAUSE_ABANDON`` verdict: the policy
  decides what to do about a wait, and this wait has already ended.
* NEVER A FINAL ANSWER. The text is a half-written turn, so it travels wrapped
  -- ``status='paused'``, ``intermediate=True``, and an ``instruction`` telling
  the caller to report it as an intermediate result and stop. On the parent
  side of the seam (``worker_thread``) that wrapper is built by
  ``_paused_reply_result``, from either transport's spelling of the payload.

What is NOT weakened: a pause the child did not answer is still observed, still
raises ``WorkerQueryPaused`` under ``PAUSE_ABANDON``, and is still reported as a
pause (never a TIMEOUT) at the deadline -- those stay pinned by
``tests/test_pause_in_flight_policy.py``. A pause frame nobody is waiting for is
still dropped, because correlating on ``query_id`` is what keeps a late frame
from being read as the next query's answer (§4.8).

In-process only: ``_route`` is driven with frames built by ``Reply.to_frame``,
i.e. exactly the dict a decoded frame is, and the runtime is never started.

Run:  python3 -m pytest tests/test_paused_reply_delivered.py -q
"""

from __future__ import annotations

import json
from concurrent import futures
from typing import Any

import pytest

from tools.workspace import worker_runtime_process
from tools.workspace.worker_runtime_process import PAUSE_ABANDON
from tools.workspace.worker_runtime_process import PAUSE_HOLD
from tools.workspace.worker_runtime_process import ProcessWorkerRuntime
from tools.workspace.worker_runtime_protocol import Reply
from tools.workspace.worker_thread import PAUSED_REPLY_INSTRUCTION
from tools.workspace.worker_thread import _paused_reply_payload
from tools.workspace.worker_thread import _paused_reply_result
from tools.workspace.worker_thread import _WorkerRegistry

WORKER = "alpha"
INSTANCE = 1
EPOCH = 7

QUERY_ID = "job-paused-reply"

#: Long enough that nothing below can be the budget running out.
BUDGET = 30.0

#: The frame the child puts on the wire when it parks mid-answer: ``content``
#: is how its own pause envelope spells the text, and ``ok`` is TRUE because the
#: child builds ``ok`` from the status being ``'error'``.
PAUSE_ENVELOPE = {"status": "paused", "content": "half a turn"}

#: What the seam hands the caller when it *recognises* a pause: the same text in
#: the key a reply envelope uses, beside the markers that say what it is.
THREAD_PAUSE_PAYLOAD = {"status": "paused", "response": "half a turn"}


def _runtime() -> ProcessWorkerRuntime:
    """A REAL runtime that is never started: no child, no socket, no spawn."""

    return ProcessWorkerRuntime({"worker": WORKER, "instance": INSTANCE, "epoch": EPOCH})


def _frame(message: Any, seq: int = 1) -> dict:
    """The envelope a decoder hands ``_route`` for *message* (§4.2)."""

    return message.to_frame(seq=seq, worker=WORKER, instance=INSTANCE, epoch=EPOCH)


def _pause_reply(
    query_id: str, envelope: Any = None, ok: bool = True
) -> Reply:
    return Reply(
        query_id=query_id,
        ok=ok,
        envelope=dict(PAUSE_ENVELOPE if envelope is None else envelope),
        elapsed_seconds=0.0,
    )


# ---------------------------------------------------------------------------
# (a) the frame reaches the waiter: _route DELIVERS it
# ---------------------------------------------------------------------------


def test_a_pause_frame_resolves_the_waiting_future() -> None:
    """The old drop left the future unresolved; now the frame answers it."""

    runtime = _runtime()
    runtime._pending[QUERY_ID] = future = futures.Future()

    runtime._route(_frame(_pause_reply(QUERY_ID)))

    assert future.done(), "a paused child's reply must reach the caller"
    delivered = future.result()
    assert delivered.envelope["status"] == "paused"
    assert delivered.envelope["content"] == "half a turn"
    assert QUERY_ID not in runtime._pending, "the correlation slot is consumed"


def test_the_delivered_frame_is_still_recorded_as_an_observation() -> None:
    """Delivery must not cost the wait its knowledge that it saw a pause.

    The waiter that races this frame reports a PAUSE rather than a bare timeout
    of a perfectly healthy worker, and that reading comes from this record.
    """

    runtime = _runtime()
    runtime._pending[QUERY_ID] = futures.Future()

    runtime._route(_frame(_pause_reply(QUERY_ID)))

    assert runtime._pause_observations.get(QUERY_ID) == "paused"


class _PauseOnceOutbox:
    """An outbox whose child answers its dispatch with a pause frame.

    Stands in for the child process (and its reader thread) on the one seam
    that matters here: the frame is routed while the dispatch is still in
    flight, exactly as ``_read_loop`` would route it.
    """

    def __init__(self, runtime: ProcessWorkerRuntime, envelope: Any = None) -> None:
        self._runtime = runtime
        self._envelope = envelope
        self.sent: "list[Any]" = []

    def put(self, message: Any) -> None:
        self.sent.append(message)
        self._runtime._route(
            _frame(
                _pause_reply(
                    message.query_id,
                    envelope=self._envelope,
                )
            )
        )


def test_a_dispatched_query_hands_back_the_intermediate_report() -> None:
    """End to end over §4.8: a paused query returns, at once, marked."""

    runtime = _runtime()
    runtime._outbox = _PauseOnceOutbox(runtime)

    report = runtime.dispatch_query("write half an answer", BUDGET)

    payload = json.loads(report)
    assert payload["status"] == "paused"
    assert payload["intermediate"] is True
    assert payload["response"] == "half a turn"
    assert payload["query_id"] == runtime._outbox.sent[0].query_id
    assert runtime._pending == {}, "nothing may stay waiting on a paused query"
    assert runtime._pause_observations == {}, "the wait releases its bookkeeping"


# ---------------------------------------------------------------------------
# (b)+(c) the wait ends on the delivered reply, whatever the policy says
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("policy", [PAUSE_ABANDON, PAUSE_HOLD])
def test_a_delivered_pause_reply_outranks_the_wait_verdict(
    monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    """Even ABANDON, even with the pause latched: a resolved wait has ended.

    The policy decides what to do about a wait that is still running. Here the
    reply landed first, so raising ``WorkerQueryPaused`` would throw away a
    report that exists and cannot be re-obtained.
    """

    monkeypatch.setattr(
        worker_runtime_process, "PAUSE_WHILE_IN_FLIGHT_QUERY", policy
    )
    runtime = _runtime()
    runtime._pause_requested.set()
    runtime._pause_observations[QUERY_ID] = "paused"
    future: "futures.Future[Reply]" = futures.Future()
    future.set_result(_pause_reply(QUERY_ID))

    reply = runtime._await_reply_or_pause(future, QUERY_ID, BUDGET)

    assert reply.envelope["status"] == "paused"
    assert reply.envelope["content"] == "half a turn"
    assert runtime._pause_observations == {}, "the wait releases its bookkeeping"
    assert runtime._lost is False, "a pause is not a dead runtime"


def test_the_async_half_delivers_the_same_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both halves share one waiter, so both must end the same way."""

    monkeypatch.setattr(
        worker_runtime_process, "PAUSE_WHILE_IN_FLIGHT_QUERY", PAUSE_ABANDON
    )
    runtime = _runtime()
    runtime._pause_requested.set()
    runtime._pause_observations[QUERY_ID] = "paused"
    future: "futures.Future[Reply]" = futures.Future()
    future.set_result(_pause_reply(QUERY_ID))
    runtime._pending[QUERY_ID] = future
    results: "list[Any]" = []

    runtime._await_async_reply(
        QUERY_ID, future, BUDGET, lambda *args: results.append(args)
    )

    assert len(results) == 1, f"on_result must fire exactly once: {results!r}"
    query_id, reply, error = results[0]
    assert query_id == QUERY_ID
    assert error is None, (
        "a pause the child ANSWERED is not a verdict: the caller gets the "
        f"reply, got error {error!r}"
    )
    assert reply is not None
    assert reply.envelope["status"] == "paused"


# ---------------------------------------------------------------------------
# (d) the drop that must stay: a frame nobody is waiting for
# ---------------------------------------------------------------------------


def test_a_pause_frame_nobody_is_waiting_for_is_still_dropped(capsys) -> None:
    """§4.8: correlating on ``query_id`` is what a late frame must not survive.

    Delivering an unknown id would hand a parked child's stale text to whatever
    dispatch happens to be waiting next.
    """

    runtime = _runtime()

    runtime._route(_frame(_pause_reply(QUERY_ID)))

    assert runtime._pending == {}
    assert QUERY_ID not in runtime._pause_observations, (
        "a query nobody is waiting for has no wait to inform"
    )
    assert "dropping a reply nobody is waiting for" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# (b) the ranking returns a report, never raises -- for BOTH spellings
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ok, envelope, expected_text",
    [
        (True, {"status": "paused", "content": "half a turn"}, "half a turn"),
        (False, {"status": "pause", "response": "half a turn"}, "half a turn"),
        (False, {"status": "pause"}, ""),
    ],
    ids=["ok-true-paused", "ok-false-pause", "no-text"],
)
def test_a_pause_row_returns_an_intermediate_report_and_never_raises(
    ok: bool, envelope: dict, expected_text: str
) -> None:
    """Both spellings, both ``ok`` values: one reading, returned not raised."""

    runtime = _runtime()

    report = runtime._result_or_verdict(
        QUERY_ID, _pause_reply(QUERY_ID, envelope=envelope, ok=ok), BUDGET
    )

    payload = json.loads(report)
    assert payload == {
        "status": "paused",
        "pause_status": envelope["status"],
        "intermediate": True,
        "query_id": QUERY_ID,
        "response": expected_text,
    }


# ---------------------------------------------------------------------------
# (e) the parent side of the seam: the INTERMEDIATE envelope it builds
# ---------------------------------------------------------------------------


class _ThreadDouble:
    """Enough of a ``WorkerThread`` for the evidence block, and nothing more.

    ``_tool_call_count`` is real evidence and must survive; no worker dir means
    no journalled tool (the block is built inside ``except`` handlers, so it
    reports the absence instead of raising).
    """

    _tool_call_count = 3


@pytest.mark.parametrize(
    "payload, expected_text",
    [
        (dict(THREAD_PAUSE_PAYLOAD), "half a turn"),
        ({"status": "pause", "content": "half a turn"}, "half a turn"),
        ({"status": "paused"}, ""),
    ],
    ids=["process-mode-response", "thread-mode-content", "no-text"],
)
def test_the_paused_envelope_names_itself_intermediate(
    payload: dict, expected_text: str
) -> None:
    """The caller can branch on a boolean, and is told what to DO with it."""

    result = _paused_reply_result(
        payload,
        _ThreadDouble(),
        worker_name=WORKER,
        instance_id=INSTANCE,
        job_id=QUERY_ID,
        elapsed=2.04,
    )

    assert result["status"] == "paused"
    assert result["intermediate"] is True
    assert result["response"] == expected_text
    assert result["instruction"] == PAUSED_REPLY_INSTRUCTION
    assert "not a final answer" in result["instruction"]
    assert result["job_id"] == QUERY_ID
    assert result["worker_name"] == WORKER
    assert result["instance_id"] == INSTANCE
    assert result["instance_label"] == _WorkerRegistry.instance_label(
        WORKER, INSTANCE
    )
    assert result["partial"]["tool_calls"] == 3
    assert result["elapsed_seconds"] == 2.0


@pytest.mark.parametrize(
    "response",
    [
        json.dumps(THREAD_PAUSE_PAYLOAD),
        json.dumps({"status": "pause", "content": "half a turn"}),
    ],
    ids=["process-mode", "thread-mode"],
)
def test_both_transports_pause_spellings_are_recognised(response: str) -> None:
    """A pause must not read two ways depending on which transport it took."""

    payload = _paused_reply_payload(response)

    assert payload is not None
    assert payload["status"] in ("pause", "paused")


@pytest.mark.parametrize(
    "response",
    [
        "a plain answer",
        json.dumps({"status": "ok", "response": "a plain answer"}),
        json.dumps({"status": "interrupted", "interrupted": True}),
        json.dumps(["not", "an", "object"]),
        None,
    ],
    ids=["raw-string", "ok-envelope", "interrupted", "list", "none"],
)
def test_normal_replies_are_untouched(response: Any) -> None:
    """Only a pause is wrapped: every other reply takes the path it always did."""

    assert _paused_reply_payload(response) is None
