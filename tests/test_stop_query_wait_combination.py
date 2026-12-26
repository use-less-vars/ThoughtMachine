# tests/test_stop_query_wait_combination.py
"""The COMBINATION: a main-side query wait blocked while the STOP is set.

The two halves are pinned separately elsewhere:

* ``tests/test_worker_send_query_interrupt.py`` pins ``send_query`` returning the
  ``interrupted`` JSON envelope when the CALLING thread's stop fires;
* ``tests/test_worker_stop_propagation.py`` pins the SESSION STOP -> worker edge
  (``request_worker_cooperative_stop``: status ``stopping`` -> ``stopped``).

What no file pins is the COMBINATION: a main-side wait parked in the query wait
(``strict_wait_for_reply`` -> ``send_query``) with the caller-thread stop event
bound through ``tools.cancellation.bind_stop_event``, and then the stop is set.
Two things must be true in the SAME run:

  1. the wait returns the interrupted shape within ONE wait slice -- outer
     ``status`` ``interrupted``, ``interrupted`` True, ``reason`` ``stop`` (the
     outer envelope, not only the JSON payload inside ``response``);
  2. the worker is wound down by ``request_worker_cooperative_stop(worker)``:
     its status goes ``stopping`` -> ``stopped``.

The harness is the existing one (``make_thread`` / ``_Record`` /
``_StopAwareFakeAgent`` / ``wait_for_status`` from the propagation suite, the
``unbound_stop_binding`` fixture from the WLM query-wait suite) -- no new
infrastructure.

Run:  python -m pytest tests/test_stop_query_wait_combination.py -q
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tests.test_worker_stop_propagation import (  # noqa: E402
    _FakeEventBus,
    _Record,
    _StopAwareFakeAgent,
    make_thread,
    wait_for_status,
)
from tests.test_wlm_query_wait_observes_stop import (  # noqa: E402
    LONG_BUDGET,
    STOP_DELAY,
    STOP_GRACE,
    unbound_stop_binding,  # noqa: F401  (fixture, imported by name)
)
from thoughtmachine.container_record import LIFECYCLE_EPHEMERAL  # noqa: E402
from tools import cancellation  # noqa: E402
from tools.cancellation import bind_stop_event  # noqa: E402
from tools.workspace.worker_query import strict_wait_for_reply  # noqa: E402
from tools.workspace.worker_thread import (  # noqa: E402
    request_worker_cooperative_stop,
)
import tools.workspace.worker_container as worker_container  # noqa: E402

# Long enough that the worker is still mid-turn when the session STOP is
# requested, short enough to keep the file fast.
TOOL_SLEEP = 1.0


@pytest.fixture
def headless_worker_run():
    """The propagation suite's run-safety patches, applied for one test."""
    patchers = [
        mock.patch("tools.workspace.worker.EventBus", new=_FakeEventBus),
        mock.patch("tools.workspace.worker.register_worker_event_bus",
                   new=lambda *a, **k: None),
        mock.patch("tools.workspace.worker.unregister_worker_event_bus",
                   new=lambda *a, **k: None),
        mock.patch("tools.workspace.worker.global_event_bus", new=None),
        mock.patch.object(
            worker_container,
            "find_by_docker_label",
            new=lambda record_id, vault_root=None: SimpleNamespace(
                lifecycle_class=LIFECYCLE_EPHEMERAL,
            ),
        ),
    ]
    for p in patchers:
        p.start()
    try:
        yield
    finally:
        for p in reversed(patchers):
            p.stop()


def test_stop_ends_the_query_wait_and_winds_the_worker_down(
    headless_worker_run, unbound_stop_binding, tmp_path
):
    """Blocked query wait + bound STOP: interrupted within a slice, worker stopped."""
    record = _Record()
    worker = make_thread(tmp_path, name="w-stop-combo")
    # Skip StateBridge/EventProcessor lazy-init -> fully headless.
    worker._state_bridge = SimpleNamespace(context_length=0)
    worker._agent = _StopAwareFakeAgent(
        record, lambda: worker._stop_event.is_set(), TOOL_SLEEP
    )
    worker._input_queue.put("query-1")
    worker.start()
    try:
        assert record.wait_for("tool1_started", 5), "worker never reached tool 1"

        # The caller-thread STOP kill switch: the same binding the bridge uses
        # (`tools.cancellation.bind_stop_event`), read by `send_query`.
        stop = threading.Event()
        bind_stop_event(stop)
        assert cancellation.active_stop_event() is stop
        timer = threading.Timer(STOP_DELAY, stop.set)
        timer.daemon = True
        timer.start()

        started = time.monotonic()
        try:
            envelope = strict_wait_for_reply(
                worker,
                "a query",
                timeout_seconds=LONG_BUDGET,
                fallback=LONG_BUDGET,
            )
        finally:
            timer.cancel()
        elapsed = time.monotonic() - started

        assert elapsed >= STOP_DELAY, (
            f"the stop was set at {STOP_DELAY}s but the wait ended at "
            f"{elapsed:.2f}s -- the test proved nothing"
        )
        assert elapsed < STOP_GRACE, (
            f"the stop must end the wait within one slice, not the "
            f"{LONG_BUDGET}s budget; it took {elapsed:.2f}s"
        )
        # 1. The INTERRUPTION is stated at the wait's own layer, not only
        #    inside the JSON string the worker returned.
        assert envelope["status"] == "interrupted"
        assert envelope["interrupted"] is True
        assert envelope["reason"] == "stop"
        assert envelope["worker_name"] == worker.worker_name
        payload = json.loads(envelope["response"])
        assert payload["status"] == "interrupted"
        assert payload["interrupted"] is True
        assert payload["reason"] == "stop"

        # 2. The same STOP winds the worker down: stopping -> stopped.
        assert request_worker_cooperative_stop(worker) is True
        assert wait_for_status(worker, "stopping", 5), (
            "'stopping' status was never observed; "
            f"final thread.status = {worker.status!r}"
        )
        worker.join(5)
        assert not worker.is_alive()
        assert worker.status == "stopped", (
            f"expected terminal status 'stopped', got {worker.status!r}"
        )
    finally:
        worker.kill()
        worker.join(5)


class _PlainReplyThread:
    """Duck-typed worker whose reply is a plain (non-interrupted) string."""

    worker_name = "w-plain"
    instance_label = None

    def send_query(self, query, timeout=None):
        return "plain reply"


def test_a_plain_reply_still_reads_ok(unbound_stop_binding):
    """Control: the interrupted shape is NOT stamped on an ordinary reply."""
    envelope = strict_wait_for_reply(
        _PlainReplyThread(), "a query", timeout_seconds=5.0
    )

    assert envelope["status"] == "ok"
    assert "interrupted" not in envelope
    assert "reason" not in envelope
    assert envelope["response"] == "plain reply"
