"""``pause`` tool truth tests: the operator intent is latched on the record.

``_action_pause`` must record the manual-only marker on the WORKER RECORD even
when the worker's thread is not alive at that instant: the tool returns
``{"status": "paused", "manual_only": True, ...}``, so a success envelope with
no latched marker would be a tool that reports success while doing nothing.
Only the cooperative ``pause()`` call (and the ``workers_paused`` entry) stay
liveness-gated -- a dead loop cannot be signalled.

These tests use lightweight doubles registered in the production
``_worker_registry`` (the existing tray tests spawn real threads; a thread that
is genuinely not alive cannot be spawned deterministically), and they mirror
that module's registry hygiene: every key added here is popped again so nothing
leaks into another test's registry view.
"""

from tools.workspace import worker as worker_module
from tools.workspace.worker import Worker

#: The exact envelope keys the live-thread case returns; the dead-thread case
#: must return the SAME set (no key may be conditional on liveness).
_EXPECTED_RESULT_KEYS = [
    "main_agent_paused",
    "manual_only",
    "note",
    "scope",
    "session_id",
    "status",
    "workers_paused",
]


class _DeadWorkerDouble:
    """Worker double whose loop is NOT running.

    ``pause()`` mirrors the real ``WorkerThread.pause`` contract: the operator
    intent rides ON the call (``manual_only=True``) and it is the real
    ``pause()`` body that latches the marker.  The double therefore latches it
    only when told to -- a plain call leaves the marker untouched, exactly as
    the real worker does.
    """

    def __init__(self, name):
        self.name = name
        self._manual_only_pause = False
        self.pause_calls = 0
        self.pause_manual_only_args = []
        self.status = "ready"

    def is_alive(self):
        return False

    def pause(self, *args, manual_only=False, **kwargs):
        self.pause_calls += 1
        self.pause_manual_only_args.append(manual_only)
        if manual_only:
            self._manual_only_pause = True


class _LiveWorkerDouble(_DeadWorkerDouble):
    """Worker double whose loop IS running."""

    def is_alive(self):
        return True


def _register(session_id, name, thread):
    """Register ``thread`` under the production registry key shape."""
    key = (session_id, name, 1)
    with worker_module._registry_lock:
        worker_module._worker_registry[key] = thread
    return key


def _unregister(key):
    with worker_module._registry_lock:
        worker_module._worker_registry.pop(key, None)


def test_manual_only_pause_records_marker_even_when_thread_not_alive():
    """The regression: a dead loop must not swallow the operator's latch."""
    session_id = "sess-pause-dead"
    name = "w-dead"
    thread = _DeadWorkerDouble(name)
    key = _register(session_id, name, thread)
    try:
        tool = Worker(
            action="pause",
            worker_name=name,
            worker_query="manual_only",
            session_id=session_id,
        )
        result = tool._action_pause([])

        # THE regression assertion: intent recorded despite is_alive() False.
        assert thread._manual_only_pause is True
        assert result["manual_only"] is True
        assert result["status"] == "paused"
        # A dead loop is never signalled and never reported as paused.
        assert thread.pause_calls == 0
        assert result["workers_paused"] == []
        # The envelope shape is identical to the live-thread case.
        assert sorted(result) == _EXPECTED_RESULT_KEYS
    finally:
        _unregister(key)


def test_manual_only_pause_still_pauses_live_thread():
    """The live path is unchanged: marker + one pause() + workers_paused."""
    session_id = "sess-pause-live"
    name = "w-live"
    thread = _LiveWorkerDouble(name)
    key = _register(session_id, name, thread)
    try:
        tool = Worker(
            action="pause",
            worker_name=name,
            worker_query="manual_only",
            session_id=session_id,
        )
        result = tool._action_pause([])

        # Intent rides on the call; the real pause() latches it (no pre-set
        # stamp by the tool, which would open the release-path window).
        assert thread.pause_manual_only_args == [True]
        assert thread._manual_only_pause is True
        assert thread.pause_calls == 1
        assert result["workers_paused"] == [
            {"worker_name": name, "instance_id": 1}
        ]
        assert result["manual_only"] is True
        assert sorted(result) == _EXPECTED_RESULT_KEYS
    finally:
        _unregister(key)


def test_none_scope_pause_sweeps_no_session(monkeypatch):
    """BREACH guard: an ABSENT session scope must pause NOTHING.

    ``key_matches`` reads a ``None`` session filter as "do not narrow", so a
    None scope would pause every session's workers -- the F4 breach the old
    bare ``key[0] != session_key`` comparison could not commit, because None
    matched no key at all.  ``_NO_SESSION_KEY`` is patched to None to produce
    exactly that scope (the production default is a real string).
    """
    from tools.workspace import worker_thread as worker_thread_module

    name = "w-pause-none"
    worker_a = _LiveWorkerDouble(name)
    worker_b = _LiveWorkerDouble(name)
    key_a = _register("sess-none-a", name, worker_a)
    key_b = _register("sess-none-b", name, worker_b)
    try:
        monkeypatch.setattr(worker_thread_module, "_NO_SESSION_KEY", None)
        result = Worker(action="pause", worker_query="all")._action_pause([])

        assert worker_a.pause_calls == 0 and worker_b.pause_calls == 0, (
            "BREACH: a None session scope swept other sessions' workers "
            f"(pause calls a={worker_a.pause_calls}, b={worker_b.pause_calls})"
        )
        assert result["workers_paused"] == [], (
            f"BREACH: a None scope reported paused workers {result['workers_paused']}"
        )

        # CONTROL: a real scope still pauses its own session and only that one,
        # so "nothing paused" above cannot be a sweep that never works.
        monkeypatch.undo()
        Worker(
            action="pause", worker_query="all", session_id="sess-none-a"
        )._action_pause([])
        assert worker_a.pause_calls == 1
        assert worker_b.pause_calls == 0
    finally:
        _unregister(key_a)
        _unregister(key_b)


def test_live_worker_count_with_none_scope_is_zero():
    """A None scope counts NOTHING; a real scope counts only its own workers."""
    name = "w-count-none"
    worker_a = _LiveWorkerDouble(name)
    worker_b = _LiveWorkerDouble(name)
    key_a = _register("sess-count-a", name, worker_a)
    key_b = _register("sess-count-b", name, worker_b)
    try:
        tool = Worker(action="list")

        assert tool._live_workers_in_session(None) == 0, (
            "BREACH: a None session scope counted other sessions' workers"
        )
        # CONTROL: the same call with a real scope sees exactly that session.
        assert tool._live_workers_in_session("sess-count-a") == 1
        assert tool._live_workers_in_session("sess-count-b") == 1
    finally:
        _unregister(key_a)
        _unregister(key_b)


def test_plain_pause_does_not_latch_marker_on_dead_thread():
    """A plain ``all`` pause never latches the operator-owned marker."""
    session_id = "sess-plain-dead"
    name = "w-plain"
    thread = _DeadWorkerDouble(name)
    key = _register(session_id, name, thread)
    try:
        tool = Worker(
            action="pause",
            worker_name=name,
            worker_query="all",
            session_id=session_id,
        )
        result = tool._action_pause([])

        assert thread._manual_only_pause is False
        assert result["manual_only"] is False
        assert result["workers_paused"] == []
    finally:
        _unregister(key)
