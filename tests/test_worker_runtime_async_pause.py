# tests/test_worker_runtime_async_pause.py
"""An ASYNC dispatch abandoned by a pause must not wait out its budget.

The defect, measured on this branch
-----------------------------------
``ProcessWorkerRuntime`` has two dispatch halves and, until this file existed,
only ONE of them knew what a pause is:

* the synchronous half waits through ``_await_reply_or_pause``
  (worker_runtime_process.py:1042), which slices the wait at
  ``DISPATCH_PAUSE_POLL_SECONDS`` (0.1s) and raises ``WorkerQueryPaused`` the
  moment ``_pause_requested`` is set (worker_runtime_process.py:1070-1074);
* the asynchronous half -- the transport every submission route uses -- did a
  bare ``reply = future.result(timeout=timeout)``
  (worker_runtime_process.py:1155, before this branch) and never looked at
  ``_pause_requested`` at all.

So a pause that landed while an ASYNC query was in flight was invisible to the
waiter: it sat out the whole budget and then reported ``WorkerQueryTimeout``,
which is the verdict the caller answers by KILLING the worker -- the one thing
a pause must never cause -- and it did so minutes after the operator asked the
worker to stop *working*.

What is pinned here is the verdict AND its shape at the ``on_result`` seam, the
only channel an async dispatch has (worker_runtime_process.py:1099-1107):
``on_result(query_id, None, WorkerQueryPaused)``, the query forgotten so a late
reply cannot be handed to the next dispatch (§4.8), and nothing that ends the
worker -- no ``stop``, ``kill``, ``detach`` or ``close`` -- ever called.

The runtime is REAL and never started: ``__init__`` only builds state (it
deliberately does not spawn, §7), so the wait under test runs against the real
sliced waiter with no child process, no socket and no threads of the runtime's
own. Only a plain ``futures.Future`` that is never resolved is handed to it,
which is what makes the assertion "the pause ended the wait" and not "the
budget did".

Run:  python3 -m pytest tests/test_worker_runtime_async_pause.py -q
"""

from __future__ import annotations

import threading
import time
from concurrent import futures

import pytest

from tools.workspace import worker_runtime_process
from tools.workspace.worker_runtime_process import DISPATCH_PAUSE_POLL_SECONDS
from tools.workspace.worker_runtime_process import PAUSE_ABANDON
from tools.workspace.worker_runtime_process import ProcessWorkerRuntime
from tools.workspace.worker_runtime_process import WorkerQueryPaused
from tools.workspace.worker_runtime_protocol import Reply

#: Deliberately far longer than any assertion window below, so "the pause
#: reached the waiter" can never be satisfied by the query's own budget running
#: out. Before the fix this file sat here for this long.
QUERY_BUDGET = 60.0

#: The window the pause must land inside. Generous against scheduler noise
#: (the waiter polls every 0.1s) and still an order of magnitude below the
#: budget, which is the whole point.
PAUSE_WINDOW = 5.0

QUERY_ID = "job-async-pause"


def _runtime() -> ProcessWorkerRuntime:
    """A REAL runtime that is never started: no child, no socket, no spawn."""

    return ProcessWorkerRuntime({"worker": "alpha", "instance": 1, "epoch": 7})


def _record_terminating_verbs(runtime: ProcessWorkerRuntime) -> "list[str]":
    """Record every verb that could END the worker; return the recording list.

    A pause must report itself and change nothing about whether the worker
    exists, so the assertion is that this list is EMPTY.  Written as instance
    attributes so the real methods are shadowed for this instance only (and the
    runtime under test never calls them, which is exactly what is proven).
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


def _run_waiter(runtime, future, results: "list[tuple]") -> threading.Thread:
    """Drive the runtime's REAL async waiter on a daemon thread."""

    def _on_result(query_id, reply, error) -> None:
        results.append((query_id, reply, error))

    waiter = threading.Thread(
        target=runtime._await_async_reply,
        args=(QUERY_ID, future, QUERY_BUDGET, _on_result),
        name="async-waiter",
        daemon=True,
    )
    waiter.start()
    return waiter


def _enter_the_wait(waiter: threading.Thread) -> None:
    """Give the waiter time to be INSIDE its wait before the pause is requested.

    A couple of poll slices, so the pause cannot be observed by a waiter that
    has not started waiting yet -- that state would prove nothing about the
    defect, which is about a query already in flight.
    """

    time.sleep(DISPATCH_PAUSE_POLL_SECONDS * 2)
    assert waiter.is_alive(), "the waiter returned before any pause was requested"


def test_a_pause_abandons_an_in_flight_async_query_before_its_budget(
    monkeypatch,
) -> None:
    """The pause ends the async wait, and reports a PAUSE -- never a timeout."""

    # Pinned to PAUSE_ABANDON on purpose: the file asserts the ABANDON verdict
    # and nothing else, while the production default is now PAUSE_HOLD -- under
    # which this very waiter is SUPPOSED to keep waiting. Both policies are
    # covered in tests/test_pause_in_flight_policy.py.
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

    waiter = _run_waiter(runtime, future, results)
    _enter_the_wait(waiter)

    started_at = time.monotonic()
    # THE REAL VERB, the same one ``WorkerThread.pause`` reaches through the
    # handle. On a runtime that was never started it answers ``False`` -- the
    # control frame cannot be sent -- and that is fine: the LOCAL latch is the
    # half under test, and it is raised BEFORE any frame
    # (worker_runtime_process.py:1221).
    assert runtime.request_pause() is False
    waiter.join(timeout=PAUSE_WINDOW)
    elapsed = time.monotonic() - started_at

    assert not waiter.is_alive(), (
        "the async waiter never returned after the pause: it is still parked in "
        f"a {QUERY_BUDGET}s budget, which is the defect this file exists for"
    )
    assert elapsed < PAUSE_WINDOW, (
        f"the pause reached the async waiter after {elapsed:.1f}s of a "
        f"{QUERY_BUDGET}s budget -- that is the budget expiring, not a pause"
    )

    assert len(results) == 1, f"on_result must fire exactly once: {results!r}"
    query_id, reply, error = results[0]
    assert query_id == QUERY_ID
    assert reply is None, (
        "no reply may be handed back as if the query had succeeded"
    )
    assert isinstance(error, WorkerQueryPaused), (
        f"a pause-abandoned async query must report a PAUSE verdict, got {error!r}"
    )
    # Not a timeout: the caller's answer to a timeout is to KILL the worker.
    assert not isinstance(error, TimeoutError)
    assert error.reply.envelope.get("status") == "pause"

    # Forgotten, so a reply the body still produces cannot be handed to the
    # next dispatch under the same id (§4.8).
    assert QUERY_ID not in runtime._pending
    # ... and nothing that ends the worker was touched: the worker is paused.
    assert terminated == []
    assert runtime._lost is False


def test_a_reply_that_does_arrive_is_still_handed_over_unchanged() -> None:
    """The sliced wait must still RETURN a reply -- it may only add the pause.

    Same waiter, same slicing; the only difference is that the future resolves.
    Without this, a slice loop that swallowed the result and fell through to a
    timeout would leave every async query of every worker unanswered, and the
    defect above would look fixed.
    """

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

    waiter = _run_waiter(runtime, future, results)
    _enter_the_wait(waiter)
    future.set_result(reply)
    waiter.join(timeout=PAUSE_WINDOW)

    assert not waiter.is_alive(), "the waiter never returned for a resolved reply"
    assert len(results) == 1, f"on_result must fire exactly once: {results!r}"
    query_id, reported, error = results[0]
    assert (query_id, reported, error) == (QUERY_ID, reply, None)
    assert terminated == []


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
