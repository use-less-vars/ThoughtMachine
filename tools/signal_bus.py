# tools/signal_bus.py
"""In-process signal bus: ONE named wake for every waiter in this process.

Design: ``docs/signal-wait-design-2026-12-18.md`` sections 4-5.

Every wait in this tree is the same three-step shape -- block until a NAMED
source moves or a deadline passes, then RE-READ the source and decide.  What
was missing was the name: each source was reached through a different private
handle (a thread-bound ``threading.Event``, the registry's condition variable,
a ``Popen`` handle), so a caller waiting on two of them had to write its own
loop.  This module is that name and nothing else.

What the bus deliberately is NOT:

* **not a queue**: a channel keeps a monotonic ``seq`` and the LAST payload
  only.  History is the registry's job (``tools/workspace/job_registry.py``);
  a channel that grew a log would be a second store to keep honest (D-b2).
* **not a delivery guarantee**: the signal says SOMETHING HAPPENED, never the
  result.  A waiter wakes and RE-READS its source; the predicate is the
  verdict, never the wake (invariant I1, ``tests/test_host_solver_waiter.py``).
  A waiter holds its own cursor -- a position, not a copy of state (I5) -- so
  two waiters at the same cursor both see the same advance and a wait never
  consumes a signal (D-a3).
* **not cross-process**: ONE lock and ONE condition variable for the whole
  bus.  A waiter may await several channels at once, and a per-channel
  condition variable would make that a lock-ordering problem; this is the
  registry's own shape (``tools/workspace/job_registry.py:471``).  A publisher
  and a waiter in different OS processes cannot be ordered by this lock, so
  that case is refused at the door, naming the layer (D-b3).
* **not an authority check**: :func:`channel_scope_refusal` is the guardrail a
  tool calls BEFORE it publishes or waits, so the bus stays a mechanism and
  the scope rule stays one readable function.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

#: Longest channel name the bus accepts.  A name is a scope, not a message.
MAX_CHANNEL_LEN = 128

#: Session channels the CONTROLLER owns: a tool may await them, never publish
#: them.  A pause, a stop or a user action is raised by the controller, not by
#: the caller that would pause or stop itself.
RESERVED_SESSION_CHANNELS = ("pause", "stop", "user")

#: The one shape a session channel's own <name> may take (lower-case, so a
#: channel name can never become a path, an argument or a second separator).
_SESSION_CHANNEL_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")


class SignalBus:
    """Channels with a monotonic ``seq`` and a last payload; waiters with a cursor."""

    def __init__(self) -> None:
        # ONE lock for the whole bus, carried by ONE condition variable.
        self._cond = threading.Condition(threading.Lock())
        #: channel name -> (seq, last payload).  A channel comes into existence
        #: when something is first published on it; until then it reads as seq 0.
        self._channels: Dict[str, Tuple[int, Any]] = {}

    def publish(self, channel: str, payload: Any = None) -> int:
        """Advance *channel* by one, store *payload* as its last, return the new seq.

        The first publish on a channel is ``seq`` 1.  Waiters are notified under
        the same condition variable the wait blocks on, so an advance is never
        lost by a waiter that already read its cursor.
        """
        _validate_channel_name(channel)
        with self._cond:
            state = self._channels.get(channel)
            seq = (state[0] if state is not None else 0) + 1
            self._channels[channel] = (seq, payload)
            self._cond.notify_all()
            return seq

    def cursor(self, channel: str) -> int:
        """The current ``seq`` of *channel*; 0 for a channel nothing published on.

        An un-published channel is a REAL state -- nothing has happened yet --
        not a typo to be guessed at (D-b4).  Read the cursor BEFORE the first
        source read, so an advance between the read and the block is not lost.
        """
        with self._cond:
            state = self._channels.get(channel)
            return state[0] if state is not None else 0

    def wait(
        self,
        channels: Any,
        cursors: Optional[Mapping[str, int]],
        timeout: Optional[float] = None,
        *,
        pause_event: Optional[threading.Event] = None,
        stop_event: Optional[threading.Event] = None,
        slice_seconds: float = 0.1,
    ) -> Dict[str, Any]:
        """Block until ANY of *channels* advances past its cursor, or *timeout*.

        Every return is the same five keys::

            {"channel": str|None, "seq": int|None, "payload": Any,
             "timed_out": bool, "interrupted": "stop"|"paused"|None}

        ``channel``/``seq``/``payload`` are the FIRST channel, in *channels*
        order, that has advanced strictly past its own cursor -- a wait never
        consumes the advance, so a second waiter at the same cursor sees it too
        (D-a3).  A missing *cursors* key reads as 0: a new waiter starts at the
        beginning.

        A pause or a stop ENDS the wait and returns ``interrupted`` rather than
        a channel: the wait is abandoned, and the caller decides what that
        means (pause never kills, stop kills -- ``tools/cancellation.py``).
        STOP is checked BEFORE PAUSE, so when both are set the stop wins, which
        is the one opinion on the order the tree already has
        (``thoughtmachine/host_port.py:1131``).

        A wait with no channels AND no timeout can only block forever and is
        refused (D-b4); a wait with no channels and a timeout IS a deadline and
        is allowed.
        """
        names = _validated_channels(channels)
        if not names and timeout is None:
            raise ValueError(
                "signal_bus: a wait with no channels and no timeout can only "
                "block forever"
            )
        wanted = cursors or {}
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        slice_len = float(slice_seconds)
        with self._cond:
            while True:
                for name in names:
                    state = self._channels.get(name)
                    if state is not None and state[0] > int(wanted.get(name, 0) or 0):
                        return {
                            "channel": name,
                            "seq": state[0],
                            "payload": state[1],
                            "timed_out": False,
                            "interrupted": None,
                        }
                if stop_event is not None and stop_event.is_set():
                    return _interrupted("stop")
                if pause_event is not None and pause_event.is_set():
                    return _interrupted("paused")
                block = slice_len
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return {
                            "channel": None,
                            "seq": None,
                            "payload": None,
                            "timed_out": True,
                            "interrupted": None,
                        }
                    block = min(block, remaining)
                self._cond.wait(block)

    def _reset(self) -> None:
        """Forget every channel (``reset_for_tests`` -- not a production verb)."""
        with self._cond:
            self._channels.clear()


def _validate_channel_name(channel: Any) -> None:
    if not isinstance(channel, str) or not channel:
        raise ValueError("signal_bus: a channel name must be a non-empty string")
    if len(channel) > MAX_CHANNEL_LEN:
        raise ValueError(
            f"signal_bus: channel name is {len(channel)} characters, over the "
            f"{MAX_CHANNEL_LEN} limit"
        )


def _validated_channels(channels: Any) -> Tuple[str, ...]:
    """The channel list as a de-duplicated tuple, in the caller's order.

    A bare string is REFUSED rather than iterated: a string is a sequence of
    characters, and silently waiting on ``"session:x:pause"`` as 15 one-letter
    channels is a bug that would look like a timeout.
    """
    if isinstance(channels, (str, bytes)) or not isinstance(channels, (list, tuple)):
        raise ValueError(
            "signal_bus: wait() takes a sequence of channel names, not "
            f"{type(channels).__name__}"
        )
    names: List[str] = []
    for name in channels:
        _validate_channel_name(name)
        if name not in names:
            names.append(name)
    return tuple(names)


def _interrupted(reason: str) -> Dict[str, Any]:
    return {
        "channel": None,
        "seq": None,
        "payload": None,
        "timed_out": False,
        "interrupted": reason,
    }


#: The ONE in-process bus.  At the same boundary as ``WorkerJobRegistry``: no
#: files, no sockets, no durability, no cross-process delivery.
SIGNAL_BUS = SignalBus()


def publish(channel: str, payload: Any = None) -> int:
    """Publish *payload* on *channel* through the process bus; return the new seq."""
    return SIGNAL_BUS.publish(channel, payload)


def cursor(channel: str) -> int:
    """The process bus's current seq for *channel* (0 when nothing published)."""
    return SIGNAL_BUS.cursor(channel)


def wait(
    channels: Any,
    cursors: Optional[Mapping[str, int]],
    timeout: Optional[float] = None,
    *,
    pause_event: Optional[threading.Event] = None,
    stop_event: Optional[threading.Event] = None,
    slice_seconds: float = 0.1,
) -> Dict[str, Any]:
    """Wait on *channels* through the process bus (see :meth:`SignalBus.wait`)."""
    return SIGNAL_BUS.wait(
        channels,
        cursors,
        timeout,
        pause_event=pause_event,
        stop_event=stop_event,
        slice_seconds=slice_seconds,
    )


def reset_for_tests() -> None:
    """Drop every channel from the process bus so one test cannot wake another."""
    SIGNAL_BUS._reset()


def channel_scope_refusal(
    channel: Any,
    *,
    session_id: Optional[str],
    publish: bool = False,
    owns_job: Optional[Callable[[str], bool]] = None,
    owns_worker: Optional[Callable[[str], bool]] = None,
) -> Optional[str]:
    """The layer *channel* is refused at, or ``None`` when the caller may use it.

    The in-process bus orders two shapes and refuses everything else BY NAME:

    * ``session:<sid>:<name>`` -- one session's OWN channel.  A tool may await
      its own session's channels and publish to them, EXCEPT the
      controller-owned ones (:data:`RESERVED_SESSION_CHANNELS`).
    * ``job:<id>:done`` -- a resource job's wake.  Published by that job's
      watcher thread, never by a tool; awaited only by a caller that can show
      it owns the job (``owns_job(id)``).
    * ``worker:<name>:done`` -- a worker's terminal state, the channel a
      ``join``/``wait_for_job`` waits on.  Published by that worker's own
      terminal state, never by a tool; awaited only by a caller that can show
      it owns work on the worker (``owns_worker(name)``).

    Anything else -- a bare name, a ``timer`` channel, any other
    ``:`` shape, a cross-session scope -- is refused naming the layer rather
    than opened: this bus cannot order two sessions' or two processes' signals
    (D-b3), and a channel a caller invented is not a scope.  A refusal names
    its layer (R6) and the caller reports it; it is never silently allowed.
    """
    if not isinstance(channel, str) or not channel:
        return "signal_bus: a channel must be a non-empty string (layer: channel name)"
    if len(channel) > MAX_CHANNEL_LEN:
        return (
            f"signal_bus: channel name is {len(channel)} characters, over the "
            f"{MAX_CHANNEL_LEN} limit (layer: channel name)"
        )
    parts = channel.split(":")
    if len(parts) == 3 and parts[0] == "session":
        _, sid, name = parts
        if not sid:
            return (
                f"signal_bus: channel {channel!r} names no session "
                "(layer: session scope)"
            )
        if sid != session_id:
            return (
                f"signal_bus: channel {channel!r} belongs to session {sid!r}, "
                f"not to this session {session_id!r} (layer: session scope)"
            )
        if not _SESSION_CHANNEL_NAME.match(name):
            return (
                f"signal_bus: channel {channel!r} has a name outside "
                "[a-z0-9][a-z0-9_.-]* (layer: channel name)"
            )
        if publish and name in RESERVED_SESSION_CHANNELS:
            return (
                f"signal_bus: channel {channel!r} is controller-owned; a tool "
                "may not publish it (layer: publish authority)"
            )
        return None
    if len(parts) == 3 and parts[0] == "job" and parts[2] == "done":
        job_id = parts[1]
        if publish:
            return (
                f"signal_bus: channel {channel!r} is published by the job's "
                "watcher, not by a tool (layer: publish authority)"
            )
        if not job_id:
            return f"signal_bus: channel {channel!r} names no job (layer: job scope)"
        try:
            owned = bool(owns_job(job_id)) if callable(owns_job) else False
        except Exception:  # noqa: BLE001 - an ownership probe that raises is not an owner
            owned = False
        if not owned:
            return (
                f"signal_bus: session {session_id!r} may not await channel "
                f"{channel!r}: it does not own job {job_id!r} "
                "(layer: job ownership)"
            )
        return None
    if len(parts) == 3 and parts[0] == "worker" and parts[2] == "done":
        worker_name = parts[1]
        if publish:
            return (
                f"signal_bus: channel {channel!r} is published by the worker's "
                "own terminal state, not by a tool (layer: publish authority)"
            )
        if not worker_name:
            return (
                f"signal_bus: channel {channel!r} names no worker "
                "(layer: worker scope)"
            )
        try:
            owned = bool(owns_worker(worker_name)) if callable(owns_worker) else False
        except Exception:  # noqa: BLE001 - an ownership probe that raises is not an owner
            owned = False
        if not owned:
            return (
                f"signal_bus: session {session_id!r} may not await channel "
                f"{channel!r}: it holds no work on worker {worker_name!r} "
                "(layer: worker ownership)"
            )
        return None
    return (
        f"signal_bus: channel {channel!r} is not a session:<sid>:<name>, "
        "job:<id>:done or worker:<name>:done channel; the in-process bus does "
        "not open a cross-session or cross-process scope (layer: channel scope)"
    )
