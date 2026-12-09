# tests/test_inner_signalling_three_signals.py
"""ITEM 3: ``WorkerThread`` carries THREE inner control signals, not one.

Each signal has exactly one owner and exactly one polarity, and each says in
its comment what SET means:

  * USER PAUSE  -- ``_pause_event``   SET == the USER paused this worker.
                    Owner: ``pause()`` / ``resume()`` (+ the command
                    channel's 'pause'/'resume' branches and the implicit
                    unpause in ``send_query``).
  * PARK        -- ``_park_event``    SET == an INTERNAL park (detach/stop) is
                    in force: the worker must stop pulling work and release
                    its slot, but it has NOT been paused by the user.
                    Owner: ``detach()`` / ``stop()`` (+ the channel 'stop'
                    branch); released only by ``resume()``.
  * INTERRUPT   -- ``_turn_cancel``   SET == abandon the tool call currently in
                    flight.  Owner: ``detach()`` / ``kill()`` / channel
                    'stop'; cleared at the start of every query.

Before ITEM 3 the pause level and the park level were ONE event: ``pause()``
and ``detach()`` both set ``_park_event``, so a user-paused worker and a
detached worker were indistinguishable to every reader, and ``pause()`` was
documented as owning a flag named after a DIFFERENT signal.  These tests pin
the split and the fact that a user pause still interrupts an in-flight tool.
"""

_WS = "ws-test"

import json
import threading
import time

from tools.sleep_tool import Sleep, bind_pause_event, bind_turn_cancel, unbind


def _unstarted_worker(tmp_path):
    """A REAL ``WorkerThread`` that is never ``start()``ed (house pattern)."""
    from tools.workspace.worker_thread import WorkerThread

    return WorkerThread(workspace_id=_WS, 
        name="test-worker-three-signals",
        definition={"name": "test-worker-three-signals",
                    "system_prompt": "You are a test worker."},
        agent_config={},
        workspace_dir=tmp_path,
        session_id="sess-three-signals",
        container_manager=None,
        max_container_count=4,
        max_token_usage=None,
        max_runtime_s=None,
    )


def test_the_three_signals_are_three_distinct_objects(tmp_path):
    thread = _unstarted_worker(tmp_path)
    ids = {id(thread._pause_event), id(thread._park_event), id(thread._turn_cancel)}
    assert len(ids) == 3, (
        "the pause, park and interrupt signals must be three DISTINCT events; "
        "sharing one made 'paused' and 'detached' indistinguishable"
    )
    assert thread._pause_event.is_set() is False
    assert thread._park_event.is_set() is False
    assert thread._turn_cancel.is_set() is False


def test_user_pause_sets_only_the_user_pause_signal(tmp_path):
    """``pause()`` owns the PAUSE signal and nothing else."""
    thread = _unstarted_worker(tmp_path)

    assert thread.pause() is True

    assert thread._pause_event.is_set() is True, (
        "pause() must SET the USER PAUSE signal (_pause_event)"
    )
    assert thread._park_event.is_set() is False, (
        "pause() must NOT set the PARK signal: a user pause is not a park, and "
        "a reader must be able to tell the two states apart"
    )
    assert thread._turn_cancel.is_set() is False, (
        "a pause is COOPERATIVE: it must not interrupt the tool call in flight"
    )

    assert thread.resume() is True
    assert thread._pause_event.is_set() is False
    assert thread._park_event.is_set() is False


def test_detach_sets_the_park_and_interrupt_signals_but_not_the_pause_signal(tmp_path):
    """``detach()`` owns PARK (and INTERRUPT); it must not read as a pause."""
    thread = _unstarted_worker(tmp_path)

    thread.detach()

    assert thread._park_event.is_set() is True, (
        "detach() must SET the PARK signal (_park_event)"
    )
    assert thread._turn_cancel.is_set() is True, (
        "detach() is the 'stop now' signal: it must interrupt the turn in flight"
    )
    assert thread._stop_event.is_set() is False, "detach() is not termination"
    assert thread._pause_event.is_set() is False, (
        "detach() must NOT set the USER PAUSE signal: a park is not a pause "
        "(this is what made a detached worker report as user-paused)"
    )

    assert thread.resume() is True
    assert thread._park_event.is_set() is False
    assert thread._pause_event.is_set() is False


def test_a_user_pause_still_interrupts_an_in_flight_sleep(tmp_path):
    """NO-REGRESSION PIN: pause() must wake a sleeping tool with reason 'paused'.

    The tool thread sees the PAUSE signal -- the same object
    ``_run_tool_loop`` binds with ``bind_pause_event`` -- and must return a
    'paused' envelope instead of sleeping out its full duration.
    """
    thread = _unstarted_worker(tmp_path)
    holder = {}

    def _sleeper():
        bind_turn_cancel(thread._turn_cancel)
        bind_pause_event(thread._pause_event)
        try:
            started = time.monotonic()
            holder["out"] = json.loads(Sleep(seconds=5.0).execute())
            holder["wall"] = time.monotonic() - started
        finally:
            unbind()

    sleeper = threading.Thread(target=_sleeper)
    sleeper.start()
    time.sleep(0.2)
    assert thread.pause() is True
    sleeper.join(5.0)

    assert not sleeper.is_alive(), "the sleeping tool never noticed the pause"
    assert holder["out"]["interrupted"] is True, holder["out"]
    assert holder["out"]["reason"] == "paused", holder["out"]
    assert holder["wall"] < 2.0, (
        f"pause took {holder['wall']:.2f}s to reach the sleeping tool -- the "
        "tool thread is not bound to the worker's PAUSE signal"
    )
