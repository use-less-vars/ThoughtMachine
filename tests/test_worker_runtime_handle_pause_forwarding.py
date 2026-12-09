"""``WorkerThread`` forwards a pause by NAME -- the real handle never had it.

Measured defect on ``dev``: ``WorkerThread.pause``
(tools/workspace/worker_thread.py:3562-3571) hands the pause to the runtime
handle under a guard that asks for a *name*:

    handle = runtime_dispatch_handle(self)
    if handle is not None:
        request_pause = getattr(handle, "request_pause", None)
        if callable(request_pause):
            request_pause()

and ``WorkerRuntimeHandle`` defined no ``request_pause`` -- nor ``clear_pause``
for the symmetric resume half at worker_thread.py:3701, nor a ``__getattr__``
that could invent one (class dump of worker_runtime.py 894..2057: ``stop``,
``pause``, ``resume``, ``kill``, ``detach``, ``cancel``, ``ping``, ``close``,
and nothing else).  ``getattr`` therefore answered ``None``, ``callable`` was
``False`` and the forward was dead code: every pause fell through to the
command file, which a worker body blocked inside a dispatched tool call never
reads.  ``WorkerThread.pause``'s own comment claims the opposite ("Ask the
runtime to raise the waiter latch FIRST, so a body parked in a tool call is
abandoned even if it never reads the command file"), which is how the gap
survived review.

The suite stayed green because the existing double supplied what the real
object lacked: ``tests/test_worker_pause_propagates_to_blocked_worker.py``'s
``_Handle`` implements ``request_pause`` and ``clear_pause`` itself and records
``["pause"]``/``["resume"]``.  A fake that is more capable than the thing it
stands in for tests the fake.  Every test below therefore drives a handle built
by the real ``WorkerRuntimeHandle`` constructor.

The contract pinned here:

* the real class answers both names the forwards ask for;
* ``request_pause``/``clear_pause`` delegate to the live control plane -- the
  only place the waiter latch ``_pause_requested`` can be raised and lifted
  (worker_runtime_process.py:1199-1239) -- and return that plane's verdict,
  ``True`` and ``False`` alike, rather than an assumption;
* the two are DISTINCT verbs: a handle must not route both to one delegate;
* thread mode, which has no control plane beside the query stream, answers
  ``False`` instead of pretending it paused something.

Deterministic by construction: no threads, no child processes, no sleeps.  The
control plane is a plain recorder assigned to ``_process_runtime``, so
``_ensure_process_runtime`` returns it instead of spawning a child.
"""

_WS = "ws-test"

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from tools.workspace.worker_runtime import MODE_PROCESS, MODE_THREAD
from tools.workspace.worker_runtime import WorkerRuntimeHandle
from tools.workspace.worker_thread import WorkerThread
from tools.workspace.worker_thread import runtime_dispatch_handle


class _FakeWorker:
    """A worker double with no name and no epoch.

    Both absences are load-bearing.  No name (``worker_name`` and ``name`` both
    missing) makes the handle's parent-side event-bus registration bail out at
    its ``if not self._worker_name`` guard, so building a REAL handle here never
    touches the process-global ``WorkerRegistry`` and one test cannot leak a
    registration into the next.  No ``_generation`` leaves the incarnation fence
    with no evidence, which is never a fence ("absence of evidence is never a
    fence"), so the verbs under test are reachable.

    ``pause``/``resume`` record whether the in-process body was driven at all:
    the control-plane verbs must NOT fall back to them.
    """

    def __init__(self) -> None:
        self.paused: list[bool] = []
        self.resumed: list[bool] = []

    def pause(self):
        self.paused.append(True)
        return True

    def resume(self):
        self.resumed.append(True)
        return True


class _RuntimeRecorder:
    """The live control plane a process-mode handle delegates these verbs to.

    ``alive`` is ``True`` because process-mode fencing reads it as the evidence
    that the supervised body still exists (worker_runtime.py:1334-1344): a
    recorder that looked dead would be fenced out instead of exercised.
    """

    alive = True

    def __init__(self, *, verdict: bool = True) -> None:
        self.calls: list[str] = []
        self.verdict = verdict

    def request_pause(self) -> bool:
        self.calls.append("request_pause")
        return self.verdict

    def clear_pause(self) -> bool:
        self.calls.append("clear_pause")
        return self.verdict


def _process_handle(*, verdict: bool = True):
    """A real process-mode handle whose runtime is a recorder, not a child."""

    handle = WorkerRuntimeHandle(_FakeWorker(), mode=MODE_PROCESS)
    runtime = _RuntimeRecorder(verdict=verdict)
    handle._process_runtime = runtime
    return handle, runtime


def test_handle_defines_the_names_worker_thread_forwards() -> None:
    """The defect itself: the forwards ask for names the real class must have.

    Not a style assertion.  ``WorkerThread.pause``/``resume`` reach the handle
    only through ``getattr(handle, "<name>", None)`` + ``callable``, so a
    missing attribute is not an error anywhere -- it is a silent no-op, and the
    pause silently degrades to the command file that a body parked in a tool
    call never reads.  That is precisely the state this branch found.
    """

    assert callable(getattr(WorkerRuntimeHandle, "request_pause", None))
    assert callable(getattr(WorkerRuntimeHandle, "clear_pause", None))


@pytest.mark.parametrize("verdict", [True, False])
def test_request_pause_forwards_to_the_live_control_plane(verdict: bool) -> None:
    """The pause verb reaches the runtime and returns ITS verdict, verbatim.

    ``False`` matters as much as ``True``: the control plane answers ``False``
    when the child is lost or does not ack (worker_runtime_process.py:1224-1225),
    and a handle that swallowed that and answered ``True`` would tell the
    operator a pause landed on a worker that never paused.  The lookup mirrors
    worker_thread.py:3564 exactly.
    """

    handle, runtime = _process_handle(verdict=verdict)

    forward = getattr(handle, "request_pause", None)
    assert callable(forward)
    assert forward() is verdict
    assert runtime.calls == ["request_pause"]


@pytest.mark.parametrize("verdict", [True, False])
def test_clear_pause_forwards_to_the_live_control_plane(verdict: bool) -> None:
    """The symmetric resume forward (worker_thread.py:3701) is alive too.

    ``clear_pause`` -- not ``resume`` -- is the name that half asks for, because
    the waiter latch has to be lifted BEFORE the child is told.  The lookup
    mirrors worker_thread.py:3701.
    """

    handle, runtime = _process_handle(verdict=verdict)

    forward = getattr(handle, "clear_pause", None)
    assert callable(forward)
    assert forward() is verdict
    assert runtime.calls == ["clear_pause"]


def test_the_two_forwards_are_distinct_verbs() -> None:
    """A handle must not wire both forwards to one delegate.

    They are not interchangeable: ``request_pause`` raises the waiter latch and
    then acks a pause frame, ``clear_pause`` lifts the latch and then acks a
    resume.  Routing both to either one would leave a child parked forever (or
    abandon the next query), so the recorded order has to show two verbs.
    """

    handle, runtime = _process_handle()

    assert handle.request_pause() is True
    assert handle.clear_pause() is True
    assert runtime.calls == ["request_pause", "clear_pause"]


def test_thread_mode_answers_false_instead_of_pretending() -> None:
    """Thread mode has no control plane beside the query stream: nothing to say.

    The caller's own ``_pause_event`` IS the pause in thread mode and there is
    no parked waiter in this process to abandon, so the honest answer is
    ``False`` -- not ``True``, and not a silent fallback into the worker's own
    ``pause()``, which the caller already drove itself.
    """

    worker = _FakeWorker()
    handle = WorkerRuntimeHandle(worker, mode=MODE_THREAD)

    assert handle.request_pause() is False
    assert handle.clear_pause() is False
    assert handle._process_runtime is None
    assert worker.paused == []
    assert worker.resumed == []


# ---------------------------------------------------------------------------
# The seam: REAL WorkerThread -> REAL handle -> the control plane
# ---------------------------------------------------------------------------


def _real_worker(tmp_path):
    """A real ``WorkerThread`` (never started), stamped for a process body.

    The idiom is ``tests/test_worker_pause_propagates_to_blocked_worker.py``'s
    ``_worker``: the only other place in the suite that drives the REAL
    ``pause``/``resume`` methods rather than doubles of them.  Never started,
    because a process-mode supervisor thread is deliberately never started
    either (``WorkerThread.start`` returns early for a child-hosted body).
    """

    worker = WorkerThread(workspace_id=_WS, 
        name="alpha",
        definition={},
        agent_config={"provider": "openai", "model": "gpt-4"},
        workspace_dir=tmp_path,
        session_permissions={},
        instance_id=1,
    )
    worker.session_id = "sess-pause"
    worker._runtime_mode = MODE_PROCESS
    return worker


def test_worker_thread_pause_reaches_the_real_handle(tmp_path) -> None:
    """The whole seam, with no double anywhere in the forwarding path.

    Every test above calls the handle's verbs DIRECTLY, so each of them pins
    the handle half and says nothing about whether ``WorkerThread`` still asks
    for those names.  The suite's other end-to-end pause test supplies its OWN
    handle, so it pins the caller half and says nothing about whether the real
    class can answer.  Between the two there was a seam nobody stood on: a
    rename on EITHER side would keep both files green while every real pause
    silently degraded to the command file again -- which is exactly how the
    original defect survived review.

    This test stands on it: a real ``WorkerThread``, the real
    ``WorkerRuntimeHandle``, the real ``pause``/``resume``, the real
    ``runtime_dispatch_handle`` lookup.  The only stand-in is the control plane
    at the far end, which is where the recording belongs anyway -- it is the
    one object here that would otherwise be a child process.
    """

    worker = _real_worker(tmp_path)
    handle = WorkerRuntimeHandle(worker, mode=MODE_PROCESS)
    runtime = _RuntimeRecorder()
    handle._process_runtime = runtime
    worker._runtime_handle = handle

    # The lookup ``WorkerThread.pause``/``resume`` perform themselves must
    # resolve to this handle, otherwise the two assertions below would be
    # proving something about a handle neither method can see.
    assert runtime_dispatch_handle(worker) is handle

    assert worker.pause(manual_only=True) is True
    assert runtime.calls == ["request_pause"], (
        "the real WorkerThread.pause did not reach the real handle's "
        f"request_pause: {runtime.calls!r}"
    )

    assert worker.resume() is True
    assert runtime.calls == ["request_pause", "clear_pause"], (
        "the real WorkerThread.resume did not reach the real handle's "
        "clear_pause, so a worker paused inside a tool call would stay "
        f"parked forever: {runtime.calls!r}"
    )
