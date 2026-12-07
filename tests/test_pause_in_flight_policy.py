# tests/test_pause_in_flight_policy.py
"""A pause seen while waiting on an in-flight query is ONE policy, not a branch.

The contract
------------
When a pause lands while this side is parked waiting for a dispatched query,
there are exactly two honest answers, and which one applies is DATA -- a
module constant -- rather than a branch a reader has to find:

* ``PAUSE_ABANDON`` -- the waiter gives up at the next
  ``DISPATCH_PAUSE_POLL_SECONDS`` slice and reports ``WorkerQueryPaused``
  immediately. The query is abandoned there and then: nothing will answer it,
  and its reply, if the body produces one later, must not be read as an answer.
* ``PAUSE_HOLD`` -- the waiter keeps waiting, bounded by the query's own
  deadline. The child has already been told to pause, so it unwinds the tool
  it has in flight and answers when it is done; that reply is handed to the
  caller unchanged. A held query whose child never answers still closes at the
  deadline as a PAUSE and never as a TIMEOUT -- a timeout's answer is to KILL
  the worker, which is the one thing a pause must never cause.

``PAUSE_HOLD`` is the default (operator decision, 2026-11-25): the caller
keeps waiting for the answer the paused child produced instead of being handed
a verdict about its own wait. Both values live in
``tools/workspace/worker_runtime_process.py`` as
``PAUSE_WHILE_IN_FLIGHT_QUERY``, read at exactly one site, because the
requirement that makes the seam worth having is that switching between them
stays a ONE-LINE change rather than a patching campaign
(``test_the_policy_is_read_at_exactly_one_site`` is that contract).

The HOLD tests below pin NOTHING: they run the production default and rely on
the read site resolving the module global at call time, so flipping the policy
is a loud red rather than a silent change of meaning. The ABANDON test pins its
policy explicitly. Both behaviours are pinned here, and neither the policy nor
its default can be flipped -- or silently broken -- without a test going red.

The runtime is REAL and never started: ``__init__`` only builds state (no
child, no socket, no spawn), so the wait under test is the real sliced waiter.
Only a plain ``futures.Future`` is handed to it -- never resolved except where
a test says so -- which is what makes "the pause ended the wait" a statement
about the pause and not about the budget.

Run:  python3 -m pytest tests/test_pause_in_flight_policy.py -q
"""

from __future__ import annotations

import ast
import json
import threading
import time
from concurrent import futures
from pathlib import Path

import pytest

from tools.workspace import worker_runtime_process
from tools.workspace.worker_runtime_process import DISPATCH_PAUSE_POLL_SECONDS
from tools.workspace.worker_runtime_process import PAUSE_ABANDON
from tools.workspace.worker_runtime_process import PAUSE_HOLD
from tools.workspace.worker_runtime_process import ProcessWorkerRuntime
from tools.workspace.worker_runtime_process import WorkerQueryPaused
from tools.workspace.worker_runtime_process import WorkerQueryTimeout
from tools.workspace.worker_runtime_process import WorkerRuntimeLost
from tools.workspace.worker_runtime_protocol import Reply

#: Far longer than any assertion window below, so nothing that happens inside
#: one can be the query's own budget running out.
QUERY_BUDGET = 60.0

#: The window a policy verdict must land inside: generous against scheduler
#: noise (the waiter polls every 0.1s) and an order of magnitude below the
#: budget.
PAUSE_WINDOW = 5.0

#: A budget short enough to expire inside a test, long enough that the pause is
#: observed with several slices to spare before the deadline.
SHORT_BUDGET = DISPATCH_PAUSE_POLL_SECONDS * 6

QUERY_ID = "job-policy"

#: Marker for a table row whose "answer" is the INTERMEDIATE REPORT a pause
#: produces: it is RETURNED (never raised), but it is not the child's answer, so
#: the row cannot compare it as one. The reporting test unpacks it instead.
_PAUSED = object()


def _runtime() -> ProcessWorkerRuntime:
    """A REAL runtime that is never started: no child, no socket, no spawn."""

    return ProcessWorkerRuntime({"worker": "alpha", "instance": 1, "epoch": 7})


def _record_terminating_verbs(runtime: ProcessWorkerRuntime) -> "list[str]":
    """Record every verb that could END the worker; return the recording list.

    A pause must report itself and change nothing about whether the worker
    exists, so the assertion is that this list is EMPTY. Written as instance
    attributes so the real methods are shadowed for this instance only (and the
    runtime under test never reaches them, which is exactly what is proven).
    """

    calls: "list[str]" = []

    def _recorder(name: str):
        def _record(*_args, **_kwargs):
            calls.append(name)
            return True

        return _record

    for name in ("stop", "kill", "close", "detach"):
        setattr(runtime, name, _recorder(name))
    return calls


def _run_waiter(runtime, future, results: "list[tuple]", budget: float):
    """Drive the runtime's REAL async waiter on a daemon thread."""

    def _on_result(query_id, reply, error) -> None:
        results.append((query_id, reply, error))

    waiter = threading.Thread(
        target=runtime._await_async_reply,
        args=(QUERY_ID, future, budget, _on_result),
        name="async-waiter",
        daemon=True,
    )
    waiter.start()
    return waiter


def _enter_the_wait(waiter: threading.Thread) -> None:
    """Give the waiter time to be INSIDE its wait before the pause is requested.

    Two poll slices, so the pause cannot be observed by a waiter that has not
    started waiting yet -- that state would prove nothing about a query already
    in flight.
    """

    time.sleep(DISPATCH_PAUSE_POLL_SECONDS * 2)
    assert waiter.is_alive(), (
        "the waiter returned before any pause was requested"
    )


def test_abandon_policy_reports_the_pause_at_once(monkeypatch) -> None:
    """PAUSE_ABANDON: the next slice ends the wait, and reports a PAUSE."""

    monkeypatch.setattr(
        worker_runtime_process, "PAUSE_WHILE_IN_FLIGHT_QUERY", PAUSE_ABANDON
    )
    runtime = _runtime()
    terminated = _record_terminating_verbs(runtime)
    results: "list[tuple]" = []

    # NEVER resolved: only the pause can end the wait below, so the elapsed
    # time is evidence about the pause and about nothing else.
    future: "futures.Future[Reply]" = futures.Future()
    runtime._pending[QUERY_ID] = future

    waiter = _run_waiter(runtime, future, results, QUERY_BUDGET)
    _enter_the_wait(waiter)

    started_at = time.monotonic()
    # THE REAL VERB, the one an operator's button reaches. On a runtime that
    # was never started it answers ``False`` -- the control frame cannot be
    # sent -- and that is fine: the LOCAL latch is the half under test, and it
    # is raised before any frame goes out.
    assert runtime.request_pause() is False
    waiter.join(timeout=PAUSE_WINDOW)
    elapsed = time.monotonic() - started_at

    assert not waiter.is_alive(), (
        "the abandon waiter did not return after the pause: it is still parked "
        f"in a {QUERY_BUDGET}s budget"
    )
    assert elapsed < PAUSE_WINDOW, (
        f"the pause reached the waiter after {elapsed:.1f}s of a "
        f"{QUERY_BUDGET}s budget -- that is the budget expiring, not the policy"
    )

    assert len(results) == 1, f"on_result must fire exactly once: {results!r}"
    query_id, reply, error = results[0]
    assert query_id == QUERY_ID
    assert reply is None, "no reply may be handed back as if the query had run"
    assert isinstance(error, WorkerQueryPaused), (
        f"a pause-abandoned query must report a PAUSE verdict, got {error!r}"
    )
    # Not a timeout: the caller's answer to a timeout is to KILL the worker.
    assert not isinstance(error, TimeoutError)
    assert error.reply.envelope.get("status") == "pause"

    # Forgotten, so a reply the body still produces cannot be handed to the
    # next dispatch under the same id.
    assert QUERY_ID not in runtime._pending
    # ... and nothing that ends the worker was touched.
    assert terminated == []
    assert runtime._lost is False


def test_hold_policy_keeps_waiting_and_hands_over_the_childs_reply() -> None:
    """The DEFAULT policy: the pause does NOT end the wait; the reply does.

    This test pins NOTHING: it runs whatever ``PAUSE_WHILE_IN_FLIGHT_QUERY``
    the module ships with, and says so first, so the default cannot change
    meaning in silence. The pause is requested against a future that stays
    open, and the ONLY thing that may end the wait afterwards is the child
    answering: a verdict handed over here would mean the caller lost the
    answer the paused child had already produced.
    """

    assert worker_runtime_process.PAUSE_WHILE_IN_FLIGHT_QUERY == PAUSE_HOLD, (
        "the operator's default (2026-11-25) is PAUSE_HOLD: the caller keeps "
        "waiting for the paused child's reply. Flipping the policy is one "
        "line, but it must turn this test red on purpose, not silently."
    )
    runtime = _runtime()
    terminated = _record_terminating_verbs(runtime)
    results: "list[tuple]" = []

    reply = Reply(
        query_id=QUERY_ID,
        ok=True,
        envelope={"status": "ok", "response": "child-answer"},
        elapsed_seconds=0.0,
    )
    future: "futures.Future[Reply]" = futures.Future()
    runtime._pending[QUERY_ID] = future

    waiter = _run_waiter(runtime, future, results, QUERY_BUDGET)
    _enter_the_wait(waiter)

    assert runtime.request_pause() is False

    # The whole point of HOLD: still waiting, several slices AFTER the pause,
    # with the deadline nowhere near and nothing reported yet.
    time.sleep(DISPATCH_PAUSE_POLL_SECONDS * 3)
    assert waiter.is_alive(), (
        "the waiter returned on the pause under PAUSE_HOLD: it handed back a "
        "verdict about the wait instead of the child's answer"
    )
    assert results == [], (
        f"nothing may be reported before the reply: {results!r}"
    )

    future.set_result(reply)
    waiter.join(timeout=PAUSE_WINDOW)

    assert not waiter.is_alive(), (
        "the waiter never returned for a resolved reply"
    )
    assert len(results) == 1, f"on_result must fire exactly once: {results!r}"
    query_id, reported, error = results[0]
    assert query_id == QUERY_ID
    assert reported is reply, "the child's frame must be handed over unchanged"
    assert error is None, (
        f"a held query that WAS answered must report no error, got {error!r}"
    )
    assert terminated == []
    assert runtime._lost is False


def test_hold_policy_never_turns_a_pause_into_a_timeout() -> None:
    """The DEFAULT policy at its deadline: a PAUSE, never a TIMEOUT.

    Pins nothing: this is what the shipped default does when a held wait runs
    out of budget. A timeout's answer is to KILL the worker, so a pause must
    never degrade into one -- not even at the deadline of a held wait whose
    child never answers. The verdict is a pause, carrying the terminal
    ``status='pause'`` frame, and the worker is left alone.
    """

    runtime = _runtime()
    terminated = _record_terminating_verbs(runtime)
    results: "list[tuple]" = []

    # NEVER resolved: only the deadline can end this wait, and what it must
    # report is the pause it observed on the way there.
    future: "futures.Future[Reply]" = futures.Future()
    runtime._pending[QUERY_ID] = future

    waiter = _run_waiter(runtime, future, results, SHORT_BUDGET)
    _enter_the_wait(waiter)
    assert runtime.request_pause() is False

    waiter.join(timeout=PAUSE_WINDOW)

    assert not waiter.is_alive(), "the held wait outlived its own deadline"
    assert len(results) == 1, f"on_result must fire exactly once: {results!r}"
    query_id, reply, error = results[0]
    assert query_id == QUERY_ID
    assert reply is None
    assert isinstance(error, WorkerQueryPaused), (
        "a pause that was observed must be reported as a PAUSE even at the "
        f"deadline, got {error!r}"
    )
    assert not isinstance(error, TimeoutError), (
        "a pause must never degrade into a timeout: that verdict is answered "
        "by killing the worker"
    )
    assert error.reply.envelope.get("status") == "pause"
    assert QUERY_ID not in runtime._pending
    assert terminated == []
    assert runtime._lost is False


#: The verdict table: one row per frame a child can put on the wire, and the
#: verdict this side owes its caller for it. ``expected_error`` is ``None`` on
#: the rows that RETURN, and then ``expected_answer`` is what comes back for
#: them -- the child's answer verbatim, or ``_PAUSED`` for the pause rows, whose
#: return value is an intermediate report rather than an answer (D4). Each label
#: names its own row, so a red diagnoses itself.
VERDICT_TABLE = [
    pytest.param(
        "ok=True  status='paused' -- the spelling the child emits today; "
        "used to be RETURNED as a plain answer, and is now returned as an "
        "INTERMEDIATE report",
        True,
        {"status": "paused", "content": "half a turn"},
        None,
        _PAUSED,
        id="paused-ok-true",
    ),
    pytest.param(
        "ok=False status='pause' -- the same event, spelled the way "
        "_terminal_reply spells it; used to be a LOST RUNTIME",
        False,
        {"status": "pause"},
        None,
        _PAUSED,
        id="pause-ok-false",
    ),
    pytest.param(
        "ok=True  status='ok' carrying a string -- a real answer, returned "
        "unchanged",
        True,
        {"status": "ok", "response": "child-answer"},
        None,
        "child-answer",
        id="answered-str",
    ),
    pytest.param(
        "ok=True  status='ok' carrying a dict -- no string to return, so the "
        "envelope itself is the answer, unchanged",
        True,
        {"status": "ok", "response": {"a": 1}},
        None,
        '{"status": "ok", "response": {"a": 1}}',
        id="answered-non-str",
    ),
    pytest.param(
        "ok=True  envelope=None -- a malformed frame must NOT crash the "
        "ranking: the unchanged tail dumps the empty envelope",
        True,
        None,
        None,
        "{}",
        id="envelope-none",
    ),
    pytest.param(
        "ok=False status='timeout' -- the child's own expiry frame",
        False,
        {"status": "timeout", "response": None},
        WorkerQueryTimeout,
        None,
        id="timeout",
    ),
    pytest.param(
        "ok=False status='error' -- a real fault in the child",
        False,
        {"status": "error", "response": "boom"},
        WorkerRuntimeLost,
        None,
        id="error",
    ),
]


@pytest.mark.parametrize(
    "label, ok, envelope, expected_error, expected_answer", VERDICT_TABLE
)
def test_a_paused_reply_is_an_intermediate_report_not_a_final_answer(
    label, ok, envelope, expected_error, expected_answer
) -> None:
    """The reply ranking: one row per frame, one verdict per row.

    WHY A PAUSE IS REPORTED, NOT ANSWERED. The caller of ``dispatch_query`` is a
    supervisor, and a pause the child REPLIED to is the one frame it may neither
    raise on nor pass off as the answer (D4):

    * raised as ``WorkerRuntimeLost`` it would be answered by respawning or
      killing the worker, which is the one thing a pause must never cause. The
      operator asked the worker to stop WORKING; the process is healthy and it
      answered;
    * returned as a PLAIN answer, a paused frame is the quietest lie -- the
      caller acts on a half-written turn as though the worker had finished the
      query, and nothing ever says the query did not complete. So the text is
      returned, but wrapped: ``status='paused'`` and ``intermediate=True``
      travel WITH it, and ``instruction`` tells the caller to report it as an
      intermediate result and stop;
    * nothing more is coming (the child is parked until an operator resumes
      it), so waiting for a final answer is dead air -- which is why the wait
      ends on the delivered reply, and why the frame is delivered to the waiter
      at all (``_route``) instead of being filed away as an observation.

    The pause rows come first because the child builds ``ok`` from the status
    being ``'error'`` (``worker_runtime_main.pump_query``): a paused frame
    arrives ``ok=True``, so an ``ok``-first ranking can never see it.

    ``_result_or_verdict`` is pure -- no socket, no locks, no instance state --
    so the whole table runs on a runtime that was never started. ``timeout`` is
    only quoted by the timeout row and is given the same generous budget the
    rest of this file uses.
    """

    runtime = _runtime()
    reply = Reply(
        query_id=QUERY_ID, ok=ok, envelope=envelope, elapsed_seconds=0.0
    )

    if expected_answer is _PAUSED:
        report = runtime._result_or_verdict(QUERY_ID, reply, QUERY_BUDGET)
        assert isinstance(report, str), (
            f"{label}: a paused reply must come back as text a caller can "
            f"read, got {report!r}"
        )
        payload = json.loads(report)
        assert payload["status"] == "paused", (
            f"{label}: the report must SAY the worker was paused, got {payload!r}"
        )
        assert payload["intermediate"] is True, (
            f"{label}: the report must be marked INTERMEDIATE -- it is not a "
            f"final answer, got {payload!r}"
        )
        assert payload["query_id"] == QUERY_ID
        assert payload["response"] == (
            (envelope or {}).get("response") or (envelope or {}).get("content") or ""
        ), f"{label}: the child's text must survive, got {payload!r}"
        return

    if expected_error is None:
        answer = runtime._result_or_verdict(QUERY_ID, reply, QUERY_BUDGET)
        assert answer == expected_answer, (
            f"{label}: this row is an ANSWER and must be returned unchanged, "
            f"got {answer!r}"
        )
        return

    with pytest.raises(expected_error):
        runtime._result_or_verdict(QUERY_ID, reply, QUERY_BUDGET)


def test_the_policy_is_read_at_exactly_one_site() -> None:
    """The switchability contract: the policy is read ONCE, and is one of two.

    Counting ``ast.Name`` nodes in ``Load`` context -- not raw substrings -- so
    prose, docstrings and comments naming the policy cannot inflate the count.
    """

    source = Path(worker_runtime_process.__file__).read_text(encoding="utf-8")
    reads = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Name)
        and node.id == "PAUSE_WHILE_IN_FLIGHT_QUERY"
        and isinstance(node.ctx, ast.Load)
    ]

    assert len(reads) == 1, (
        f"PAUSE_WHILE_IN_FLIGHT_QUERY is read at {len(reads)} sites "
        f"(lines {sorted(node.lineno for node in reads)}); a second read site "
        "turns flipping the pause policy from a one-line change into a "
        "patching campaign"
    )

    policy = worker_runtime_process.PAUSE_WHILE_IN_FLIGHT_QUERY
    assert policy in (PAUSE_ABANDON, PAUSE_HOLD), (
        f"PAUSE_WHILE_IN_FLIGHT_QUERY must be one of "
        f"{(PAUSE_ABANDON, PAUSE_HOLD)!r}, got {policy!r}"
    )


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
